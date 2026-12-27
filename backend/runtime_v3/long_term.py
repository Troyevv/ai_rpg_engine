"""Bounded interval planning over canonical Runtime v3 causes.

A plan is a disposable projection, not a second world/knowledge store. Only
accepted resolver results and deterministic process/age transitions are committed.
"""

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Literal
from itertools import pairwise
from math import ceil, log2
from pydantic import Field
from backend.runtime_v3.models import (
    StrictModel,
    WorldHistoryV3,
    assert_world_state_v3_invariants,
    identity,
)
from backend.runtime_v3.commitments import temporal_boundaries, clock_barrier
from backend.runtime_v3.calendar import (
    current_time, date_parts,
    age_on,
    profile_of,
)
from backend.runtime_v3.long_term_calendar import target_minute, annual_occurrences
from backend.runtime_v3.long_term_agency import AgencyBoundary, Autonomy, Domain, continuation_id, decision_context
from backend.runtime_v3.scope import RelevanceResolver


def _scene_text(value):
    """DeepSeek can wrap either authored text in a JSON object with metadata."""
    return value.get("text") if isinstance(value, dict) else value


def validate_event_causes(raw, selected_ids):
    """All independent missing causes, addressed to the provider's source rows.

    Compiled information Events inherit only their own semantic source's causes.
    Participants, prose and the size of the selected group never confer a cause.
    """
    from backend.services.world_delta_errors import StructuralDeltaError
    errors = []
    selected = set(selected_ids)
    for i, event in enumerate(raw.records['events']):
        if not isinstance(event, dict):
            continue
        links = event.get('advance_candidate_ids', [])
        if (not isinstance(links, list) or not links or
                any(not isinstance(link, str) for link in links) or set(links) - selected):
            source = raw.event_sources.get(i, dict(section='events', index=i, local_id=event.get('id')))
            errors.append(StructuralDeltaError(
                'Укажите только явно связанные выбранные причины в исходном событии; не угадывайте связь. '
                'Связь с причиной сама по себе не означает её разрешение.',
                'long_term_cause_invalid', repairable=True, **source,
                field='advance_candidate_ids', allowed_candidate_ids=sorted(selected),
                source_ids=[event['id']] if isinstance(event.get('id'), str) else []))
    if errors:
        raise StructuralDeltaError.combine(errors)


MAX_ADVANCE_CALLS = 64


class AdvanceRequest(StrictModel):
    thinking: Literal["off", "low", "high"] | None = None
    autonomy: Autonomy = "player_controlled"
    wish_mode: Literal["desired", "authored"] = "desired"
    wishes: str = Field(default="", max_length=1000)
    limits: str = Field(default="", max_length=1000)
    forbidden: list[Domain] = Field(default_factory=list, max_length=7)
    amount: int = Field(ge=1, le=200, strict=True)
    unit: Literal["weeks", "months", "years"]
    max_llm_calls: int | None = Field(default=None, ge=0, le=MAX_ADVANCE_CALLS, strict=True)
    event_mode: Literal["predictable", "balanced", "unpredictable", "fateful"] = "balanced"
    resume_id: str | None = Field(default=None, min_length=1, max_length=128)
    reason: str = Field(default="", max_length=1000)


@dataclass(frozen=True)
class Candidate:
    id: str
    kind: str
    source_id: str
    actor_ids: tuple[str, ...]
    minute: int
    score: float
    signals: tuple[str, ...]
    context: str = ""
    requires_player: bool = False
    domains: tuple[str, ...] = ()


@dataclass
class AdvancePlan:
    start: int
    requested_target: int
    actual_target: int
    candidates: list[Candidate]
    relevance: dict[str, str]
    calendar: list[dict]
    interruption: dict | None = None
    policy: dict = field(default_factory=dict)


def relevance(snapshot, scope):
    """Reuse ContextScope; explicit ties/causes can reactivate stored identities.

    One linear projection per request, never a per-NPC simulation. Dormancy does
    not close relations, delete history or prohibit later name-based retrieval.
    """
    s = snapshot["world_state"]
    core = scope.present_actor_ids | scope.remote_actor_ids | scope.active_actor_ids
    tied = set(scope.referenced_actor_ids)
    for relation in s["objective_relations"].values():
        pair = {relation["source_id"], relation["target_id"]}
        if relation["status"] == "active" and pair & core:
            tied.update(pair)
    for relation in s["relationships"].values():
        pair = {relation["source_id"], relation["target_id"]}
        if pair & core and any(abs(v) >= 50 for v in relation["dimensions"].values()):
            tied.update(pair)
    for section in ("threads", "scheduled_events"):
        for row in s[section].values():
            if row["status"] in ("active", "developing", "pending"):
                tied.update(row["character_ids"])
    for process in s["pregnancies"].values():
        if process["status"] != "born":
            tied.update(process["parent_ids"])
    return {
        cid: (
            "active"
            if cid in core
            else "background"
            if cid in tied
            else "archived"
            if actor["life_status"] == "dead"
            else "dormant"
        )
        for cid, actor in sorted(s["characters"].items())
    }


def player_interruption(boundaries, controlled, start, version):
    event = min((e for e in boundaries if clock_barrier(e, version) and controlled in e["character_ids"]),
                key=lambda e: (e["due_minute"], e["id"]),
                default=None)
    if event is None:
        return None
    return dict(kind=event["boundary_kind"],
                minute=max(start, event["due_minute"]), source_id=event["id"])


def destination(snapshot, request, *, calendar_weeks=False):
    state = snapshot["world_state"]
    if not request.resume_id:
        return target_minute(state, request.amount, request.unit, calendar_weeks=calendar_weeks)
    prior = snapshot.get("last_long_term_advance") or {}
    original = AdvanceRequest.model_validate(prior["request"]) if prior.get("request") else None
    if (not original or continuation_id(snapshot, prior) != request.resume_id
            or any(getattr(original, k) != getattr(request, k) for k in
                   ("amount", "unit", "event_mode", "reason", "autonomy", "wishes", "wish_mode", "limits", "forbidden"))):
        raise ValueError("Этот переход уже завершён или исходный мир изменился.")
    return prior["requested_target"]


def new_contract(snapshot, request, extraction_version):
    if extraction_version < 10:
        return 1
    previous = snapshot.get("last_long_term_advance") or {}
    if request.resume_id and "branch_root" not in previous.get("delegation", {}):
        return 2
    if request.resume_id and not previous.get("chapter_contract"):
        return 3
    return 4


def track_wishes(snapshot, request, contract):
    prior = snapshot.get('last_long_term_advance') or {}
    return contract == 4 and bool(request.wishes.strip()) and (not request.resume_id or 'wish_threads' in prior)


def automatic_call_limit(estimate, *, interval, start, target):
    # The forecast guides planning. Only new interval jobs receive the advertised
    # headroom for later commitments and extraction repairs. Replays use their saved cap.
    return MAX_ADVANCE_CALLS if interval and start < target else estimate


def interval_count(start, target, span, boundaries):
    """Count split windows without stepping through individual minutes or days."""
    cuts = sorted({minute for minute in boundaries if start < minute < target})
    return sum(ceil((end - begin) / span) for begin, end in pairwise([start, *cuts, target]))


def interval_cuts(state, config):
    """Keep the original cuts for legacy timers and for objective processes.

    An authored appointment has its own calendar semantics. Its opening time
    is not the end of the period that should also cover its consequences.
    """
    for boundary in temporal_boundaries(state):
        if (config.get('_lta_interval') and config.get('_extraction_contract', 1) >= 11
                and boundary['boundary_kind'] == 'commitment' and boundary.get('temporal')):
            continue
        yield boundary['due_minute']


def period_budget(snapshot, start, target, config):
    """Logarithmic horizons. Large casts add shared periods, never calls per actor."""
    if start == target:
        pending = (snapshot.get('last_long_term_advance') or {}).get('pending_stages', [])
        return 0, len(pending) + int(bool(config.get('_lta_interval') and 'arrival' in pending and not snapshot['last_long_term_advance'].get('arrival_draft')))
    state = snapshot['world_state']
    profile = profile_of(state)
    dates = [current_time(state, minute)['date'] for minute in (start, target)]
    if all(dates):
        (y1,m1,_), (y2,m2,_) = [date_parts(date, profile) for date in dates]
        year_months = len(profile['month_lengths']) if profile.get('system') == 'custom' else 12
        months = max(1, (y2-y1)*year_months + m2-m1)
    else:
        months = max(1, (target-start)/(30*1440))
    cast = sum(actor["life_status"] != "dead" for actor in state["characters"].values())
    causes = sum(1 for minute in interval_cuts(state, config) if minute <= target)
    periods = 1 + ceil(log2(months)) + min(3, cast // 16) + min(3, causes)
    # Smaller model contexts cover fewer actors per scene.
    if config.get("context_length", 32768) < 16384 and cast > 4:
        periods += 1
    periods = min(24, periods)
    settings = config.get('long_term_advance') or {}
    repairs = 0
    if config.get('_lta_recovery') and settings.get('wishes'):
        from backend.runtime_v3.advance_wishes import threads
        lines = len(threads(snapshot, settings['wishes']))
        periods = max(periods, min(24, lines))
        repairs = min(6, lines)
    phone = state["meta"]["communication"]
    expected = periods
    if config.get('_lta_interval'):
        previous = snapshot.get('last_long_term_advance') or {}
        span = previous.get('period_span') if settings.get('resume_id') else None
        span = span or max(1, ceil((target - start) / periods))
        expected = interval_count(start, target, span, interval_cuts(state, config))
    return periods, 2 * expected + repairs + 1 + int(bool(config.get("_lta_interval"))) + int(bool(phone.get("social") and phone.get("presentation") == "phone"))


def plan(snapshot, request, history=None, *, version=None, until=None, visits=None, hero_periods=False, calendar_weeks=False, wish_threads=()):
    if version is None:
        from backend.runtime_v3.player_actions import EXTRACTION_VERSION
        version = EXTRACTION_VERSION
        if version >= 10 and visits is None:
            visits = (snapshot.get('last_long_term_advance') or {}).get('visits', {})
    request = AdvanceRequest.model_validate(request)
    s = snapshot["world_state"]
    start = s["meta"]["world_time"]
    target = destination(snapshot, request, calendar_weeks=calendar_weeks) if until is None else until
    # Disallow embedding retrieval here: candidate ordering is a pure projection.
    scope = RelevanceResolver().resolve(
        snapshot, '\n'.join([request.reason, *(w['text'] for w in wish_threads if not w['complete'])]), world_history=history, completed_narrative=""
    )
    levels = relevance(snapshot, scope)
    controlled = s["camera"]["controlled_actor_id"]
    if request.autonomy != "player_controlled" and not controlled:
        raise ValueError("Для делегирования выбери персонажа для управления.")
    due = [e for e in temporal_boundaries(s) if e["due_minute"] <= target]
    interruption = None
    if (s['meta'].get('clocks') or {}).get('stopped'):
        interruption = dict(kind='time_stopped', minute=start)
    elif s["meta"].get("protagonist_required"):
        interruption = dict(kind="protagonist_required", minute=start)
    else:
        from backend.runtime_v3.remote import active_call, call_incapacitation

        call = active_call(s, controlled)
        if call and call["status"] == "answered" and not call_incapacitation(s, call):
            interruption = dict(kind="remote_call", minute=start, source_id=call["id"])
    if interruption is None:
        interruption = player_interruption(due, controlled, start, version)
    actual = interruption["minute"] if interruption else target
    candidates = {}

    def add(kind, source, actors, minute, base, context="", domains=(), *, period_source=False, hero_boundary=False):
        actors = tuple(sorted(set(actors) & s["characters"].keys()))
        if not actors or minute > actual:
            return
        if visits is not None and all(s['characters'][cid]['life_status'] == 'dead' for cid in actors):
            return
        signals = [kind]
        score = base
        if controlled in actors:
            score += 100
            signals.append("controlled_actor")
        if any(levels[c] == "active" for c in actors):
            score += 30
            signals.append("current_scope")
        if any(levels[c] == "background" for c in actors):
            score += 15
            signals.append("canonical_ties")
        if all(levels[c] in ("dormant", "archived") for c in actors):
            score -= 30
            signals.append("dormant")
        cid = identity("advance", kind, source, *([start, actual] if period_source else []))
        hero_group = hero_periods and actors == (controlled,) and (hero_boundary or kind not in ('scheduled', 'birth'))
        needs_player = controlled in actors and not hero_group and (
            kind not in ('thread', 'communication') or actors == (controlled,))
        candidates[cid] = Candidate(
            cid,
            kind,
            source,
            actors,
            max(start, minute),
            score,
            tuple(signals),
            context[:600],
            needs_player,
            tuple(domains),
        )

    for item in wish_threads:
        if item['complete'] or item.get('blocked') == 'lta_explicit_limit':
            continue
        if request.wish_mode == 'authored' and any(w['id'] in item.get('follows', []) and
                not w['complete'] and not w.get('obstacle') and w.get('blocked') != 'lta_explicit_limit'
                for w in wish_threads):
            continue
        actors = item['actors'] or [controlled or s['camera']['pov_actor_id'] or next(iter(s['characters']), None)]
        living = [cid for cid in actors if cid in s['characters'] and s['characters'][cid]['life_status'] != 'dead']
        if living:
            focus = controlled if controlled in living else living[0]
            add('wish', item['id'], [focus], actual, 120)

    for event in due:
        actors = event["character_ids"]
        delegated = hero_periods and controlled in actors and request.autonomy != "player_controlled"
        if event["boundary_kind"] == "pregnancy_due":
            from backend.runtime_v3.kinship import knowledge_status
            process = s['pregnancies'][event['id']]
            # Delivery is a physical event, independent of whether the
            # character learned the process ID or a separate doctor's finding.
            # The author can narrate it without granting advance Knowledge.
            own_birth = (delegated and process['gestational_actor_id'] == controlled
                         and ((version >= 11 and request.autonomy == 'full')
                              or knowledge_status(s, controlled, process['fact_id']) == 'known'))
            # The process supplies its participants to Extraction. Its privately
            # recorded parentage is never itself a list of witnesses for Narrative.
            add("birth", event["id"], [controlled] if own_birth else actors, event["due_minute"], 90,
                hero_boundary=own_birth)
        else:
            from backend.runtime_v3.remote import commitment_visible
            own_plan = delegated and commitment_visible(s, event, controlled)
            add("scheduled", event["id"], [controlled] if own_plan else actors, event["due_minute"],
                80, event["description"], hero_boundary=own_plan)
    for t in s["threads"].values():
        if t["status"] in ("active", "developing"):
            add(
                "thread",
                t["id"],
                t["character_ids"],
                actual,
                40 * t["relevance"],
                t["description"],
            )
    # A proven read/answered communication can motivate a later response. Merely
    # delivered or private messages do not become common knowledge or daily chat.
    for message in sorted(
        s.get("remote_events", {}).values(), key=lambda m: (-m["world_time"], m["id"])
    ):
        recipients = (
            message["read_by"]
            if message["channel"] != "VOICE_CALL"
            else message["recipient_ids"]
            if message["status"] in ("answered", "ended")
            else []
        )
        recipients = [
            cid
            for cid in recipients
            if levels.get(cid) in ("active", "background") and cid != controlled
        ]
        if message["fact_ids"] and recipients:
            add(
                "communication",
                message["id"],
                recipients,
                actual,
                30,
                "Значимое прочитанное сообщение; использовать только сведения получателя.",
            )
    # Pacing remains the single owner of contextual emergence eligibility.
    from backend.runtime_v3.pacing import evaluate, development_sources

    eligible = sorted(
        (cid for cid, level in levels.items() if level in ("active", "background")),
        key=lambda cid: (levels[cid] != "active", -scope.actor_scores.get(cid, 0), cid),
    )[:16]
    focus = []
    if visits is not None:
        living = (cid for cid, actor in s["characters"].items()
                  if (hero_periods or cid != controlled) and actor["life_status"] != "dead")
        focus = sorted(living, key=lambda cid: (visits.get(cid, 0), hero_periods and cid != controlled, levels[cid] == "dormant",
                                                -scope.actor_scores.get(cid, 0), cid))[:4]
        eligible = list(dict.fromkeys([*focus, *eligible]))[:16]
    scope.active_actor_ids.update(set(eligible) - scope.present_actor_ids)
    scope.relevant_actor_ids.update(eligible)
    scope.role_ids = sorted(
        rid
        for rid, r in s["roles"].items()
        if r["actor_id"] in eligible and r["status"] == "active"
    )[:16]
    scope.residence_ids = sorted(
        rid
        for rid, r in s["residences"].items()
        if r["actor_id"] in eligible and r["status"] == "active"
    )[:16]
    milestone_query = (history or {}).get("_milestone_query")
    scope.development_sources = development_sources(s, scope, milestone_query, history)
    future = deepcopy(s)
    from backend.runtime_v3.space_time import advance
    advance(future, actual)
    policy = evaluate(future, scope, long_term=True, event_mode=request.event_mode if visits is not None else None, focus=focus, visits=visits)
    for c in policy["candidates"]:
        if c["selected"] and (c["family"] == "life_opportunity" or visits is not None and c["family"] == "external_disruption"):
            source = s.get(c["source_kind"], {}).get(c["source_id"], {})
            domains = (
                ("social_contact", "training", "employment")
                if c["source_kind"] == "roles"
                else ("social_contact", "relocation")
                if c["source_kind"] == "residences"
                else ("relationship", "relocation")
                if c["source_kind"] == "objective_relations"
                else ("training", "employment", "social_contact")
            )
            add(
                "opportunity",
                c["id"],
                c["actor_ids"],
                actual,
                35 * c["relevance"],
                source.get("title") or c["context"],
                domains, period_source=c["source_kind"] == "characters",
            )
    # Existing #67 evidence, never time alone, makes formation/evolution eligible.
    if milestone_query and eligible:
        # One bounded History-index query, not an archive scan for every actor.
        experiences = milestone_query(actor_ids=eligible, end_minute=start, limit=16)
        for row in sorted(experiences, key=lambda r: (r.get("minute", 0), r["id"])):
            actors = [
                cid
                for cid in row["actor_ids"]
                if cid in eligible
                and identity("development", cid, row["id"])
                not in (s["characters"][cid].get("personality") or {}).get(
                    "seen_sources", []
                )
            ]
            add("personality", row["id"], actors, actual, 35, row.get("summary", ""))
    for cid in sorted(scope.relevant_actor_ids)[:16]:
        profile = s["characters"][cid].get("personality") or {}
        evidence = profile.get("evidence", {})
        if evidence:
            add(
                "personality",
                identity("experience", cid, sorted(evidence)),
                [cid],
                actual,
                25,
            )
    dates = annual_occurrences(s, start, actual, scope.relevant_actor_ids)
    for row in dates[:12]:
        add(
            "calendar",
            row["id"],
            row.get("character_ids") or sorted(scope.present_actor_ids),
            row["minute"],
            5,
            row.get("name") or row["kind"],
        )
    opportunity_ids = [
        c.id for c in candidates.values() if c.kind in ("opportunity", "communication")
    ]
    receipt_query = (history or {}).get("_advance_receipts")
    if receipt_query:
        handled = receipt_query(opportunity_ids)
    else:
        handled = set()
        for change in (history or {}).get("state_changes", []):
            if change.get("kind") == "long_term_period":
                handled.update(change["accepted_candidate_ids"])
            elif change.get("kind") == "long_term_advance":
                for group in change["report"]["accepted"]:
                    handled.update(group["candidate_ids"])
    for cid in opportunity_ids:
        if cid in handled:
            candidates.pop(cid, None)
    if hero_periods and controlled and not any(
            c.actor_ids == (controlled,) and not c.requires_player and c.minute == actual
            for c in candidates.values()):
        add("hero_period", controlled, [controlled], actual, 20, period_source=True)
    ordered = sorted(candidates.values(), key=lambda c: (-c.score, c.minute, c.id))
    return AdvancePlan(
        start, target, actual, ordered, levels, dates[:24], interruption, policy
    )


def advance_clock(snapshot, minute, batch, *, age_portraits=False):
    """Certain transitions run even with zero remaining semantic budget."""
    s = snapshot["world_state"]
    previous = s["meta"]["world_time"]
    if minute < previous:
        raise ValueError("Длительный переход не может вернуть время назад.")
    from backend.runtime_v3.portraits import visual_age, advance_portrait_ages
    old_ages = {cid: visual_age(s, cid) for cid, actor in s["characters"].items()
                if age_portraits and actor.get("procedural_portrait") and actor["life_status"] != "dead"}
    from backend.runtime_v3.space_time import advance
    advance(s, minute)
    from backend.runtime_v3.reproduction import advance_due

    for p in advance_due(s):
        batch["state_changes"].append(
            dict(
                kind="process_due",
                entity=p["id"],
                before="active",
                after="due",
                minute=p["due_minute"],
                turn_id=s["meta"]["turn_id"],
                source_ids=[p["event_id"]],
            )
        )
    from backend.runtime_v3.calendar import update_developmental_stages
    update_developmental_stages(s, batch['state_changes'], portrait_periods=age_portraits)
    advance_portrait_ages(s, old_ages, batch['state_changes'])
    from backend.runtime_v3.remote import advance as advance_remote

    history = WorldHistoryV3()
    advance_remote(s, history)
    for section, rows in history.to_dict().items():
        batch[section].extend(rows)
    from backend.runtime_v3.protagonist import reconcile

    reconcile(s)
    return snapshot


def preserves_outcomes(before, accepted, revised):
    """A repair may add facts; it cannot silently retract an accepted independent result."""
    for section, rows in accepted.history.items():
        if section == 'turns':
            continue
        if section == 'events':
            # A restored step (e.g. arrival before a visit) renumbers all
            # following events. Compare their content and relative sequence.
            ids = {event['id'] for event in rows}

            def retained(events):
                ordered = sorted((e for e in events if e['id'] in ids), key=lambda e: e.get('order', 0))
                return [{k:v for k,v in e.items() if k != 'order'} for e in ordered]

            if retained(rows) != retained(revised.history[section]):
                return False
            continue
        for row in rows:
            # This derived patch aggregates all upserts for an episode. Adding a
            # valid home changes the patch even when every previously accepted
            # row survives. Compare the canonical rows below and keep checking
            # every independent movement and domain receipt verbatim.
            if section == 'state_changes' and 'upserts' in row:
                continue
            if row not in revised.history[section]:
                return False
    for section, rows in accepted.state.items():
        if section in ('meta','camera') or rows == before[section]:
            continue
        if not isinstance(rows, dict):
            if revised.state[section] != rows:
                return False
            continue
        for key in rows.keys() | before[section].keys():
            if rows.get(key) != before[section].get(key) and revised.state[section].get(key) != rows.get(key):
                return False
    return True


def _run_period(snapshot, request, *, generate=None, config=None, history=None, cancelled=None,
                recorded_groups=None, on_candidate=None, projection=None, period_id=None,
                selected_group=None, turn_id=None, authority=None, wishes=(), preceding=(), material=None, progress=lambda stage: None):
    """Narrative + Extraction, optionally one repair within the same total budget.

    Failed/unselected groups remain unresolved. Deterministic transitions are
    independent of the budget. The enclosing job owns atomic publication.
    """
    import json
    from dataclasses import asdict
    from backend.runtime_v3.context import build_context
    from backend.runtime_v3.camera import observe
    from backend.runtime_v3.resolver import StateResolver
    from backend.runtime_v3.raw import RawTurnResult, repair_feedback
    from backend.runtime_v3.simulation import optional_generate, BackgroundGenerationError
    from backend.services.world_delta_errors import StructuralDeltaError

    request = AdvanceRequest.model_validate(request)
    config = config or {}
    if generate:
        generate = optional_generate(generate)
    result = deepcopy(snapshot)
    result["world_state"] = assert_world_state_v3_invariants(result["world_state"])
    original = deepcopy(result["world_state"])
    turn = turn_id or original["meta"]["turn_id"] + 1
    result["world_state"]["meta"]["turn_id"] = turn
    # Repair legacy active calls only in the job's atomic working snapshot.
    # History keeps the original before state, including rollback to that save.
    from backend.runtime_v3.remote import reconcile_calls

    remote_batch = WorldHistoryV3()
    reconcile_calls(result["world_state"], remote_batch)
    batch = remote_batch.to_dict()
    version = config.get("_extraction_contract", 1)
    projection = projection or plan(result, request, history, version=version)
    protected = original["camera"]["controlled_actor_id"]
    report = dict(
        start=projection.start,
        requested_target=projection.requested_target,
        actual_target=projection.actual_target,
        interruption=projection.interruption,
        max_llm_calls=request.max_llm_calls,
        llm_calls=0,
        accepted=[],
        quiet=[],
        unresolved=[],
        decisions=[asdict(c) for c in projection.candidates if c.requires_player],
        calendar=projection.calendar,
        relevance=projection.relevance,
        diagnostics=[],
    )
    # Rank first, select under a hard constant cap, then execute in causal order.
    groups = {}
    for candidate in projection.candidates:
        if candidate.requires_player:
            report["unresolved"].append(dict(id=candidate.id, reason="player_decision"))
            continue
        # Selected groups never grow beyond three causes, even with huge registries.
        key = (candidate.minute, candidate.actor_ids)
        if key not in groups:
            groups[key] = []
        if selected_group is not None or len(groups[key]) < 3:
            groups[key].append(candidate)
        else:
            report["unresolved"].append(dict(id=candidate.id, reason="group_limit"))
    if selected_group is not None:
        chosen = [selected_group] if selected_group else []
    elif recorded_groups is not None and generate:
        # Regeneration owns the original paid Narrative contexts, including jobs
        # predating a selection-policy change. Never substitute a newly ranked cause.
        available = {c.id: c for c in projection.candidates if not c.requires_player}
        chosen = []
        seen = set()
        for ids in recorded_groups:
            if (not ids or len(ids) > 3 or any(cid not in available or cid in seen for cid in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError("Сохранённые группы длительного перехода не соответствуют исходному миру.")
            chosen.append([available[cid] for cid in ids])
            seen.update(ids)
    else:
        chosen = list(groups.values())[: request.max_llm_calls // 2] if generate else []
    chosen_ids = {c.id for group in chosen for c in group}
    report["unresolved"].extend(
        dict(id=c.id, reason="budget")
        for group in groups.values()
        for c in group
        if c.id not in chosen_ids
    )
    arrival = None
    chosen.sort(key=lambda group: (group[0].minute, group[0].id))
    for group_index, group in enumerate(chosen):
        if cancelled is not None and cancelled.is_set():
            return None
        if report['llm_calls'] + 2 > request.max_llm_calls:
            report['unresolved'].extend(dict(id=c.id, reason='budget') for c in group)
            continue
        minute = group[0].minute
        if minute > report["actual_target"]:
            report["unresolved"].extend(
                dict(id=c.id, reason="interrupted") for c in group
            )
            continue
        advance_clock(result, minute, batch, age_portraits=bool(period_id))
        actor = next(
            (
                cid
                for cid in group[0].actor_ids
                if (authority or cid != protected) and result["world_state"]["characters"][cid]["life_status"] != "dead"
            ),
            None,
        )
        if actor is None:
            report["unresolved"].extend(
                dict(id=c.id, reason="actor_unavailable") for c in group
            )
            continue
        camera = observe(result, actor, allow_protagonist=True)
        # Canonical locations remain true, but an off-camera resolution cannot
        # invent physical presence/communication by the protected actor.
        camera["world_state"]["camera"]["present_character_ids"] = [actor]
        camera["world_state"]["camera"]["remote_interactions"] = []
        camera["_background_actor_ids"] = sorted(
            {cid for c in group for cid in c.actor_ids if authority or cid != protected}
        )
        # Ephemeral scene descriptions date from the interval start, not from
        # this future NPC resolution. Retain them as dated context, never mutate
        # the canonical snapshot or present an old conversation as ongoing.
        resolution_state = deepcopy(camera["world_state"])
        previous_scene = dict(minute=projection.start,
            situation=camera["world_state"]["camera"]["situation"],
            actors={cid: c["situation"] for cid, c in camera["world_state"]["characters"].items()
                    if c.get("situation") and cid in camera["_background_actor_ids"]})
        if wishes:
            camera['_background_actor_ids'] = sorted(set(camera['_background_actor_ids']) |
                {cid for w in wishes for cid in w['actors'] if authority or cid != protected})
        camera["world_state"]["camera"]["situation"] = ""
        for c in camera["world_state"]["characters"].values():
            c["situation"] = ""
        agency_rules = authority.instructions(tracked=config.get('_wish_tracking', False)) + " " if authority else (
            "Это самостоятельная жизнь NPC, не следующий обмен репликами в прошлой сцене. "
            "EXTERNAL actor не участвует и не становится свидетелем фоновых событий; "
            "не обращайся к нему и не используй его прошлое присутствие как текущий контакт. "
            "Длительный переход. Разреши только перечисленные причины на заданный момент. "
            "Возможность и наступление срока не доказывают событие. Допустимо оставить исход неизвестным. "
            "Не придумывай действия, решения, речь или обязательства EXTERNAL actor: "
            + str(protected)
            + ". "
        )
        instruction = (
            "Прошлая сцена на начало интервала (не продолжается автоматически): "
            + json.dumps(previous_scene, ensure_ascii=False)
            + ". Текущий момент разрешения: " + str(minute) + ". "
            + agency_rules
            + "Не переноси знания между персонажами без наблюдения или подтверждённого канала. "
            "Не создавай случайных людей; используй существующую личность, если она подходит. "
            "Для действительно нового человека достаточно минимальных известных сведений. "
            "Не придумывай биографию. Не воспроизводи каждый день. elapsed_minutes=0. "
            "Изменения должны опираться на принятые события. У каждой исходной записи events и information_events укажи advance_candidate_ids: "
            "ID только тех выбранных причин, исход которых это событие действительно устанавливает. "
            "Если исход остался неизвестен, не указывай его ID. "
            # Source prose is world truth and may contain a private facet. The
            # ordinary Context Builder, not this instruction, discloses its slice.
            + json.dumps(
                [{k: v for k, v in asdict(c).items() if k != "context"} for c in group],
                ensure_ascii=False,
            )
        )
        authored = bool(wishes and request.wish_mode == 'authored' and config.get('_lta_recovery'))
        if period_id and not authored:
            instruction = instruction.replace("Для действительно нового человека достаточно минимальных известных сведений. ", "")
            instruction += (" Характер развития: " + projection.policy["period_direction"]
                + ". Рассмотри жизнь в сеттинге за этот период: работу, учёбу, семью, круг общения, "
                "организации, жильё и общественные события. Текущий характер, возраст, цели, "
                "связи и пережитый опыт могут привести к новому знакомству или возможности. "
                "Спокойный период допустим. Неожиданности бывают добрыми, обычными и трудными. "
                "Меняй черты, речь, ценности, интересы, привычки и внешний облик только через "
                "обоснованные изменения прежнего профиля. Для значимого нового NPC заполни "
                "общедоступные исходные поля карточки и известные атрибуты. Частные сведения оформляй через Facts/Knowledge. "
                "Укажи portrait_form=human для человеческого облика, neutral для иного. Уважай ограничения риска.")
        if wishes:
            from backend.runtime_v3 import advance_wishes
            instruction += advance_wishes.instructions(wishes, request.wish_mode, camera['world_state'], actor,
                                                       (history or {}).get('events', []))
        group_key = [c.id for c in group]
        namespace = identity("advance-group", *([period_id] if period_id else []), sorted(group_key))
        group_policy = deepcopy(projection.policy)
        sources = {c.source_id for c in group}
        group_policy["candidates"] = [
            c
            for c in group_policy["candidates"]
            if c["id"] in sources or c["source_id"] in sources
        ]
        group_policy["selected_ids"] = [
            c["id"] for c in group_policy["candidates"] if c["selected"]
        ]
        if config.get('_extraction_contract',1) >= 6:
            instruction=instruction.replace('events и information_events','scene_steps')
        with_arrival = config.get('_extraction_contract',1) >= 10 and not period_id and group_index == len(chosen)-1
        if authored:
            group_policy['outcome'] = dict(group_policy['outcome'], period_wishes=[
                dict(id=w['id'], actors=w['actors'], follows=w.get('follows', [])) for w in wishes],
                guarantee='authored_events_subject_to_canon_risk_agency')
            instruction += (' Принятые перемены предыдущих периодов, доступные этой точке зрения: ' +
                json.dumps(advance_wishes.known_progress(preceding, camera['world_state'], actor,
                           (history or {}).get('events', [])), ensure_ascii=False))
        narrative_instruction = instruction
        if authored:
            narrative_instruction += (' Верни JSON с полем scene (готовая художественная сцена) и wish_targets. '
                'Для проверяемого ключевого события зафиксируй целевое состояние, даже если сцена раскрывает '
                'только первый шаг. Формат wish_targets: [{wish_id,evidence:[{kind,actor,target,value,co_residents}]}]. '
                'kind: relation, residence, household или role. Для household укажи ID переезжающего, места и '
                'всех сожителей. Используй существующие ID. Для остальных целей оставь список пустым.')
        if with_arrival:
            from backend.runtime_v3.narrative_frame import EXPLICIT_FORMAT, CHOICE_CONTRACT
            destination = current_time(original, report['actual_target'])
            pov = original['camera'].get('pov_actor_id') or original['camera'].get('controlled_actor_id')
            narrative_instruction += (' Верни JSON: scene — закрытая сцена этой группы, '
                'arrival — короткая открытая сцена на конечную дату перехода для POV '
                + str(pov or 'наблюдателя') + ' (' + str(destination['date']) + ' ' + destination['time'] + '). '
                'Не разглашай частные события группы в arrival. ')
            if version >= 11:
                from backend.runtime_v3.life import capabilities
                actor_choices = protected and original['camera']['mode'] == 'actor' and capabilities(original, protected)['can_act']
                viewpoint = (f'Предложи поступки героя {protected} в открытой сцене arrival.'
                             if actor_choices else 'Для arrival предложи направления наблюдения.')
                narrative_instruction += viewpoint + ' ' + EXPLICIT_FORMAT + '. ' + CHOICE_CONTRACT
            else:
                narrative_instruction += ('actions — ровно шесть разных продолжений '
                    'открытой сцены, каждое {"text":"…","facts":[]} с ID ранее известных POV сведений, '
                    'либо пустым списком для непосредственно видимой сцены.')
        narrative = ""
        max_input = config.get("_budget_caps", {}).get("max_input")
        try:
            if material is None:
                messages = build_context(
                    camera,
                    [],
                    narrative_instruction,
                    "background",
                    config.get("context_length", 32768),
                    config.get("max_tokens", 2000),
                    max_input=max_input, prompts=config.get("_prompts"),
                    world_history=history,
                    pacing_decision=group_policy, extraction_contract=version,
                )
                if with_arrival or authored:
                    from backend.runtime_v3.context_contract import PROSE_ONLY_OUTPUT
                    for message in messages:
                        if message['role'] == 'system':
                            message['content'] = message['content'].replace(PROSE_ONLY_OUTPUT, '').replace('Не выводи варианты действий.', '')
                from backend.services.token_budget import preflight_downstream, extraction_output, extraction_reserve
                from context_builder import estimate
                preflight_downstream(config, lambda reserve: build_context(camera, [], instruction, 'background',
                    config['context_length'],reserve,max_input=max_input,extraction_text='',period_authority=authority,wish_tracking=bool(wishes),extraction_contract=version,prompts=config.get('_prompts'),
                    world_history=history,pacing_decision=messages.selection['pacing'],initiative_decision=messages.selection['initiative']),
                    'long_term_extraction')
                report["llm_calls"] += 1
                from backend.services.letter_sources import generate_result
                narrative, artifacts = generate_result(generate, "long_term_narrative", messages,
                    config.get("max_tokens", 2000), config.get("temperature", 0.8), camera['world_state'],
                    context_key=([period_id, *group_key] if period_id else group_key))
                if authored and narrative.lstrip().startswith(('{','```')):
                    from backend.runtime_v3.structured_payload import object_payload
                    wire, _ = object_payload(narrative)
                    narrative = _scene_text(wire.get('scene'))
                    if not isinstance(narrative, str):
                        raise ValueError('Модель не вернула текст сцены периода.')
                    advance_wishes.bind_targets(wishes, wire.get('wish_targets', []), resolution_state)
                if with_arrival:
                    try:
                        wire = json.loads(narrative)
                    except ValueError:
                        wire = None
                    private = _scene_text(wire.get('scene')) if isinstance(wire, dict) else None
                    if isinstance(private, str):
                        narrative = private
                        from backend.services.letter_sources import enabled, parse
                        artifacts = parse(narrative) if enabled(camera['world_state']) else []
                        public = _scene_text(wire.get('arrival'))
                        if isinstance(public, str) and public.strip():
                            frame = {'actions': wire.get('actions')}
                            # Replayed stages can carry an older authoring contract.
                            if any(m['content'].startswith('Текущий ввод\n') and EXPLICIT_FORMAT in m['content']
                                   for m in messages):
                                frame['_explicit_speech'] = True
                            arrival = (report['actual_target'], public, frame)
            else:
                narrative, supplied_delta, messages = material
                from backend.services.letter_sources import enabled, parse
                artifacts = parse(narrative) if enabled(camera['world_state']) else []
            if cancelled is not None and cancelled.is_set():
                return None
            if not narrative.strip():
                raise ValueError("Пустой результат длительного перехода.")
            update = extraction_output(config,estimate([{'content':narrative}])) if material is None else 0
            feedback = None
            from backend.runtime_v3.scene_repair import SceneCandidate
            semantic_candidate = SceneCandidate(resolution_state, narrative, '', turn,
                namespace=namespace,
                version=config.get('_extraction_contract', 1), on_record=(lambda audit:on_candidate(messages,audit)) if on_candidate else None) if config.get('_extraction_contract', 1) >= 6 else None
            current_policy = config.get('_extraction_contract',1) >= 10
            repair_wish = material is None and bool(config.get('_lta_recovery') and wishes)
            fallback = None
            for attempt in range(2 if repair_wish or not current_policy else 1):
                payload = None
                try:
                    if material is None:
                        messages = build_context(
                            camera,
                            [],
                            instruction,
                            "background",
                            config.get("context_length", 32768),
                            extraction_reserve(config, update),
                            max_input=max_input, extraction_text=narrative, period_authority=authority, wish_tracking=bool(wishes),
                            extraction_contract=config.get("_extraction_contract", 1),
                            validation_feedback=feedback,
                            pacing_decision=messages.selection["pacing"],
                            initiative_decision=messages.selection["initiative"],
                            prompts=config.get("_prompts"),
                            world_history=history,
                        )
                        report["llm_calls"] += 1
                        payload = "".join(
                            generate(
                                "long_term_extraction" if attempt == 0 else "long_term_repair",
                                messages,
                                update,
                                0.1,
                                context_key=([period_id, *group_key] if period_id else group_key),
                                response_format={"type": "json_object"},
                            )
                        )
                    else:
                        payload = deepcopy(supplied_delta)
                    original_wire = payload
                    assessment = None
                    outcomes = []
                    if wishes:
                        from backend.runtime_v3.structured_payload import object_payload
                        payload, _ = object_payload(payload)
                        outcomes = payload.pop('wish_outcomes', [])
                    if authority:
                        try:
                            payload, assessment = authority.read(payload)
                        except AgencyBoundary as exc:
                            if not repair_wish or exc.code != 'lta_assessment_missing':
                                raise
                            raise StructuralDeltaError('Отсутствует или некорректна обязательная оценка hero_agency.', exc.code, repairable=True) from exc

                    def apply_group(raw):
                        if raw.final_scene.get("elapsed_minutes", 0) != 0:
                            raise ValueError("Время группы задаётся Runtime, а не Extraction.")
                        from backend.runtime_v3.long_term_promotions import prepare

                        birth_sources = [c.source_id for c in group if c.kind == "birth"]
                        if any(not isinstance(row, dict) or row.get("pregnancy_id") not in birth_sources
                               for row in raw.records["births"]):
                            raise ValueError("Рождение не входит в причины выбранной фоновой группы.")
                        episode = current_policy and material is not None and bool(period_id)
                        promotions = prepare(raw, result, [c.id for c in group], full_cards=bool(period_id), episode=episode)
                        allowed = set(camera['_background_actor_ids'])
                        if material is not None:
                            allowed.update(promotions)
                        # Prevent arbitrary remote facets and unscheduled player choices from
                        # hitchhiking on an accepted NPC group. Knowledge still needs #76 proof.
                        if material is None and len(raw.records["events"]) > 8:
                            raise ValueError("Лимит событий группы превышен.")
                        if not current_policy:
                            validate_event_causes(raw, [c.id for c in group])
                        for event in raw.records["events"]:
                            if not isinstance(event, dict):
                                continue
                            if any(
                                not isinstance(event.get(key, []), list)
                                or any(not isinstance(cid, str) for cid in event.get(key, []))
                                for key in ("participants", "witnesses")
                            ):
                                raise ValueError("Повреждены участники события.")
                            if (
                                len(set(event.get("participants", []) + event.get("witnesses", [])))
                                > 16
                            ):
                                raise ValueError("Лимит участников события превышен.")
                            if not authority and protected and protected in event.get("participants", []) + event.get(
                                "witnesses", []
                            ):
                                raise ValueError(
                                    "Фоновое событие использует управляемого персонажа."
                                )
                            linked = set(event.get("participants", []))
                            if episode and not linked and any(
                                row.get("source_event_id") == event.get("id") and row.get("perceived_by")
                                for row in raw.records["thread_changes"] if isinstance(row, dict)
                            ):
                                # An observation compiled from thread.perceived_by
                                # has witnesses, never invented participants.
                                linked.update(event.get("witnesses", []))
                            # An interval episode is itself the source. Its
                            # principals need not take part in each NPC action
                            # or overhear every observation in the episode.
                            if not (episode and version >= 11) and not linked & allowed:
                                raise ValueError("Событие не связано с выбранной причиной.")
                            # The group occurs at a known instant. StateResolver checks explicit claims.
                            event.setdefault("minute", minute)
                        from backend.runtime_v3.player_actions import contract_options
                        resolved = StateResolver(
                            resolution_state,
                            narrative,
                            "",
                            chronology_events=(history or {}).get("events", []),
                            letter_sources=artifacts,
                            turn_id=turn,
                            **contract_options(config.get("_extraction_contract", 1)),
                            observed=False,
                            mode="background",
                            protected_actor_id=protected,
                            period_authority=authority, hero_assessment=assessment,
                            advance_external=config.get("_lta_contract", 1) >= 3,
                            protected_knowledge_actor_ids=[protected] if protected else [],
                            pacing_decision=messages.selection["pacing"],
                            initiative_decision=messages.selection["initiative"],
                            milestone_query=(history or {}).get("_milestone_query"),
                            development_query=(history or {}).get("_development_query"),
                            relationship_query=(history or {}).get("_relationship_query"),
                            relationship_receipts=batch["relationship_changes"],
                            actor_names={c["id"]: c["name"] for c in result["character_cards"]},
                            minimal_promotion_ids=promotions, advance_period_id=period_id,
                            event_namespace=namespace,
                        ).resolve(raw)
                        if resolved.state["meta"]["world_time"] != minute:
                            raise ValueError("Исход изменяет установленную временную границу.")
                        if (
                            protected and not authority
                            and resolved.state["characters"][protected]
                            != result["world_state"]["characters"][protected]
                        ):
                            raise ValueError("Фоновый исход изменяет управляемого персонажа.")
                        for cid in promotions:
                            continued = any(
                                r.get("actor_id") == cid
                                for section in ("roles", "residences")
                                for r in resolved.state[section].values()
                            ) or any(
                                cid in (r["source_id"], r["target_id"])
                                for r in resolved.state["objective_relations"].values()
                            )
                            created = resolved.state['characters'].get(cid, {})
                            creator = (created.get('nature') or {}).get('creator_id')
                            participated = episode and any(cid in e.get('participants', []) for e in resolved.history['events'])
                            if not created or not (participated or continued or creator in resolved.state['characters']):
                                raise ValueError(
                                    "Создание персонажа не подтверждено принятой ролью или связью."
                                )
                        if not current_policy and not resolved.history["events"]:
                            if raw.records["events"]:
                                raise ValueError("Заявленные события группы не приняты Runtime.")
                            # A calm outcome is valid only when no domain change was lost.
                            if any(resolved.state[k] != resolution_state[k] for k in resolution_state if k not in ('meta', 'camera')):
                                raise ValueError("Изменение мира без принятого события исхода.")
                        return resolved

                    progress('validate')
                    if current_policy:
                        from backend.runtime_v3.consequences import resolve_consequences
                        def resolve_group(raw):
                            try:
                                return apply_group(raw)
                            except StructuralDeltaError:
                                raise
                            except ValueError as exc:
                                raise StructuralDeltaError(str(exc), 'long_term_outcome_invalid') from exc
                        raw, resolved = resolve_consequences(payload,resolution_state,narrative,turn,[],resolve_group,
                            version=version, namespace=namespace,
                            birth_causes={c.id:c.source_id for c in group if c.kind == 'birth'})
                    else:
                        raw = semantic_candidate.parse(payload, defer_errors=True) if semantic_candidate else RawTurnResult.parse(payload)
                        if config.get('_extraction_contract', 1) >= 5:
                            from backend.runtime_v3.raw import compile_semantic
                            raw = compile_semantic(raw, resolution_state, narrative, turn,
                                namespace=namespace)
                        resolved = apply_group(raw)
                    rejected = [w for w in resolved.warnings if w.get('action') in
                                ('skip_group','skip_section','skip_claim','preserve_scene')]
                    if repair_wish and attempt == 0 and rejected and report['llm_calls'] < request.max_llm_calls:
                        fallback = raw, resolved, outcomes
                        report['diagnostics'].extend(rejected)
                        feedback = semantic_candidate.feedback(rejected, original_wire)
                        continue
                    if fallback and not preserves_outcomes(resolution_state, fallback[1], resolved):
                        raw, resolved, outcomes = fallback
                    break
                except (StructuralDeltaError, ValueError) as exc:
                    if not isinstance(exc, StructuralDeltaError):
                        exc = StructuralDeltaError(str(exc), 'long_term_outcome_invalid', repairable=True)
                    can_repair = ((repair_wish or not current_policy) and payload is not None and attempt == 0 and exc.repairable
                                  and report['llm_calls'] < request.max_llm_calls)
                    report['diagnostics'].extend(exc.diagnostics('long_term_repair' if can_repair else 'unresolved_group'))
                    if not can_repair:
                        if fallback:
                            raw, resolved, outcomes = fallback
                            break
                        raise exc
                    feedback = semantic_candidate.feedback(exc.diagnostics('long_term_repair'), payload) if semantic_candidate else repair_feedback(exc.diagnostics('long_term_repair'), payload, resolution_state)
            # Restore camera only; off-camera location changes remain canonical.
            resolved.state["camera"] = deepcopy(result["world_state"]["camera"])
            if authority and (resolved.state["camera"]["pov_actor_id"] or protected) == protected:
                location = resolved.state["characters"][protected]["location_id"]
                if location != result["world_state"]["characters"][protected]["location_id"]:
                    resolved.state["camera"].update(location_id=location, present_character_ids=[protected],
                                                    situation="", remote_interactions=[], observed_character_ids=[])
            if material is not None:
                # Only a delegated episode that explicitly ends with the hero
                # can carry a physical cast into the chapter. Never populate
                # it from an address, witnesses or an NPC-only camera.
                frame = resolved.state['camera']
                ending = ((raw.semantic_candidate or {}).get('scene') or {}).get('ending')
                if (authority and config.get('_extraction_contract', 1) >= 11 and ending
                        and frame['mode']=='actor' and (frame.get('pov_actor_id') or protected)==protected
                        and raw.final_scene.get('location_id') == frame['location_id']
                        and frame['location_id'] is not None and protected in ending.get('present_ids', [])):
                    present = [cid for cid in raw.final_scene.get('present_character_ids', [])
                               if cid in resolved.state['characters']
                               and resolved.state['characters'][cid]['location_id'] == frame['location_id']]
                    if protected in present:
                        frame['present_character_ids'] = present
                        frame['observed_character_ids'] = [cid for cid in frame.get('observed_character_ids', [])
                                                          if cid not in present]
                # A background endpoint belongs to its own camera. Apply only proven
                # departures to the player's cast; sharing an address grants no sight.
                moved = {m['actor_id'] for m in resolved.history['movements']}
                arrival_camera = resolved.state['camera']
                for field in ('present_character_ids', 'observed_character_ids'):
                    arrival_camera[field] = [cid for cid in arrival_camera[field] if cid not in moved or
                                             resolved.state['characters'][cid]['location_id'] == arrival_camera['location_id']]
            from backend.runtime_v3.remote import release_call_channel

            for event in resolved.history["events"]:
                if event.get("termination") and event.get("remote_interaction_id"):
                    release_call_channel(resolved.state, event["remote"])
            resolved.state["camera"]["present_character_ids"] = [
                cid
                for cid in resolved.state["camera"]["present_character_ids"]
                if resolved.state["characters"][cid]["life_status"] != "dead"
            ]
            from backend.runtime_v3.protagonist import reconcile

            reconcile(resolved.state)
            assert_world_state_v3_invariants(resolved.state)
            claims = {e["id"]: e for e in raw.records["events"] if isinstance(e, dict)}
            accepted_ids = set()
            for event in resolved.history["events"]:
                # Remote delivery/read receipts are canonical audit events, not
                # additional literary claims with local Extraction IDs.
                if event.get('remote_interaction_id'):
                    continue
                links = [key for key in claims.get(event.get("local_id"), {}).get("advance_candidate_ids", [])
                         if key in group_key]
                event["advance_source_ids"] = [
                    c.source_id for c in group if c.id in links
                ]
                event["advance_candidate_ids"] = links
                accepted_ids.update(links)
            report["unresolved"].extend(
                dict(id=c.id, reason="no_outcome")
                for c in group
                if c.id not in accepted_ids and resolved.history["events"]
            )
            result["world_state"] = resolved.state
            from backend.services.npc_review import publish_cards
            publish_cards(result, resolved)
            partial = any(w.get("action") in ("skip_group", "skip_section", "skip_claim", "preserve_scene")
                          for w in resolved.warnings)
            if wishes:
                advance_wishes.record(wishes, outcomes, resolution_state, resolved, turn, namespace, partial)
                if authored:
                    for item in wishes:
                        if item['complete']:
                            item.pop('blocked', None)
                            item.pop('rejection', None)
                        elif not item.get('obstacle'):
                            item['blocked'] = 'rejected' if partial else 'unaddressed'
                            for warning in resolved.warnings:
                                if warning.get('code') in ('residence_transition_invalid', 'risk_denied'):
                                    item['rejection'] = ('unknown_home' if warning.get('reason') == 'Runtime v3: unknown residence location'
                                                         else warning['code'])
            for section, rows in resolved.history.items():
                if section == 'turns' and config.get('_lta_contract', 1) >= 3 and partial:
                    continue  # Rejected actions in the draft cannot become literary canon.
                if section in ('movements', 'relationship_changes', 'state_changes'):
                    # Several accepted groups may share a turn ID. Keep the
                    # instant of each transition for historical comparisons.
                    for row in rows:
                        row.setdefault('minute', minute)
                batch[section].extend(rows)
            developed = bool(resolved.history["events"]) or bool(period_id and any(
                resolved.state[key] != resolution_state[key] for key in resolution_state
                if key not in ('camera', 'meta')))
            report["accepted" if developed else "quiet"].append(
                dict(
                    candidate_ids=sorted(accepted_ids) if developed else sorted(c.id for c in group),
                    minute=minute,
                    event_ids=[e["id"] for e in resolved.history["events"]],
                    summaries=[e["text"] for e in resolved.history["events"] if not e.get("remote_interaction_id")],
                )
            )
            report["diagnostics"].extend(resolved.warnings)
            barrier = report['interruption'] or {}
            if (authority and barrier.get('kind') == 'pregnancy_due' and
                    resolved.state['pregnancies'][barrier['source_id']]['status'] == 'born'):
                report['interruption'] = None
            if period_id and partial:
                report["unresolved"].extend(dict(id=c.id, reason="rejected") for c in group)
            stop = (dict(kind='time_stopped', minute=minute) if (resolved.state['meta'].get('clocks') or {}).get('stopped')
                    else player_interruption(temporal_boundaries(resolved.state), protected, minute, version))
            if stop and stop["minute"] <= report["actual_target"] and (
                report["interruption"] is None or stop["minute"] < report["actual_target"]
            ):
                report["actual_target"] = stop["minute"]
                report["interruption"] = stop
            if resolved.state["meta"].get("protagonist_required"):
                report["actual_target"] = minute
                report["interruption"] = dict(
                    kind="protagonist_required", minute=minute
                )
                report["unresolved"].extend(
                    dict(id=c.id, reason="interrupted")
                    for later in chosen[group_index + 1 :]
                    for c in later
                )
                break
        except AgencyBoundary as exc:
            for item in wishes:
                item['blocked'] = exc.code
            report["diagnostics"].append(dict(kind="lta_agency", code=exc.code))
            if exc.code == "player_decision":
                report.update(actual_target=minute, interruption=dict(kind="hero_decision", minute=minute))
                report["decisions"].append(dict(id=period_id, kind="hero_decision", domains=[exc.domain],
                                                option=exc.option, context=decision_context(exc.domain, exc.option), minute=minute))
            report["unresolved"].extend(dict(id=c.id, reason="player_decision" if exc.domain else "rejected")
                                        for c in group)
        except (ValueError, StructuralDeltaError, BackgroundGenerationError) as exc:
            if isinstance(exc, BackgroundGenerationError) and config.get('_lta_recovery'):
                # The period's clock and provisional targets have not been committed.
                exc.calls = report['llm_calls']
                raise
            if config.get('_lta_contract', 1) < 3 and config.get('_extraction_contract',1) >= 10 and narrative.strip():
                batch['turns'].append(dict(id=identity('advance-prose',turn,[c.id for c in group],narrative),
                    turn_id=turn, sequence=turn-1, narrative=narrative, player_input='',
                    player_observed=False, camera_before=deepcopy(resolution_state['camera']),
                    camera=deepcopy(resolution_state['camera']), game_time_before=minute,world_time=minute))
            for item in wishes:
                item['blocked'] = 'rejected'
            report["diagnostics"].append(
                dict(
                    kind="unresolved_group",
                    message=str(exc),
                    code=getattr(exc, "code", "invalid_outcome"),
                )
            )
            report["unresolved"].extend(
                dict(id=c.id, reason="rejected") for c in group
            )
    if cancelled is not None and cancelled.is_set():
        return None
    advance_clock(result, report["actual_target"], batch, age_portraits=bool(period_id))
    if report["actual_target"] < projection.actual_target:
        report["calendar"] = annual_occurrences(
            original,
            projection.start,
            report["actual_target"],
            {
                cid
                for cid, level in projection.relevance.items()
                if level in ("active", "background")
            },
        )[:24]
        report["decisions"] = [
            c for c in report["decisions"] if c["minute"] <= report["actual_target"]
        ]
    report['coverage'] = dict(accepted_groups=len(report['accepted']), quiet_groups=len(report['quiet']),
        rejected_causes=sum(r['reason'] == 'rejected' for r in report['unresolved']),
        budget_unattempted=sum(r['reason'] == 'budget' for r in report['unresolved']))
    report['status'] = ('calendar_only' if request.max_llm_calls == 0 else
                        'incomplete' if report['unresolved'] else
                        'developed' if report['accepted'] else
                        'calendar_only' if not report['llm_calls'] else 'quiet')
    if not period_id:
        batch["state_changes"].append(
            dict(
                kind="long_term_advance",
                turn_id=turn,
                minute=report["actual_target"],
                before=projection.start,
                after=report["actual_target"],
                report=deepcopy(report),
            )
        )
        result["last_long_term_advance"] = report
    result.pop("last_time_skip", None)
    result["world_state"] = assert_world_state_v3_invariants(
        result["world_state"], original
    )
    if arrival and arrival[0] == report['actual_target']:
        result['_public_arrival'] = arrival[1:]
    return result, batch, report


def run(snapshot, request, *, generate=None, config=None, history=None, cancelled=None,
        recorded_groups=None, on_candidate=None, checkpoint=None, stage_checkpoint=None, recovered=None, spent=0, progress=lambda stage, report=None: None):
    request = AdvanceRequest.model_validate(request)
    config = config or {}
    if '_extraction_contract' not in config:
        from backend.runtime_v3.player_actions import EXTRACTION_VERSION
        if EXTRACTION_VERSION >= 10:
            config = dict(config, _extraction_contract=EXTRACTION_VERSION)
            config.setdefault('_lta_contract', new_contract(snapshot, request, EXTRACTION_VERSION))
            if config['_lta_contract'] == 4:
                prior = snapshot.get('last_long_term_advance') or {}
                config.setdefault('_lta_interval', not request.resume_id or bool(prior.get('interval_contract')))
                config.setdefault('_lta_recovery', not request.resume_id or bool(prior.get('recovery_contract')))
            if track_wishes(snapshot, request, config['_lta_contract']):
                config['_wish_tracking'] = True
    options = dict(generate=generate, config=config, history=history, cancelled=cancelled,
                   on_candidate=on_candidate)
    if config.get('_lta_contract', 1) == 1:
        if request.max_llm_calls is None:
            request = request.model_copy(update={'max_llm_calls': 4})
        return _run_period(snapshot, request, recorded_groups=recorded_groups, **options)
    from backend.runtime_v3.long_term_periods import advance
    return advance(snapshot, request, checkpoint=checkpoint, stage_checkpoint=stage_checkpoint, recovered=recovered, spent=spent, progress=progress, **options)
