"""LTA orchestration. Every period goes through the same calendar, context and Resolver."""
from copy import deepcopy
from math import ceil

from backend.runtime_v3.commitments import temporal_boundaries
from backend.runtime_v3.long_term import _run_period, destination, period_budget, plan
from backend.runtime_v3.long_term_agency import PeriodAuthority
from backend.runtime_v3.models import WorldHistoryV3, identity
from backend.runtime_v3.simulation import BackgroundGenerationError


def select_group(projection, visits, considered, *, hero_focus=None, wish_attempts=None):
    eligible = [c for c in projection.candidates if not c.requires_player
                and any(projection.relevance[cid] != 'archived' for cid in c.actor_ids)]
    if not eligible:
        return []
    def priority(c):
        due = c.kind in ('scheduled', 'birth') and c.id not in considered
        return (not due, c.minute if due else 0,
                c.kind != 'wish' if wish_attempts is not None else False,
                (wish_attempts or {}).get(c.source_id, 0),
                bool(hero_focus and c.actor_ids != (hero_focus,)),
                min(visits.get(cid, 0) for cid in c.actor_ids), c.id in considered,
                -c.score, c.id)
    first = min(eligible, key=priority)
    # Related causes share one POV and one pair of calls. Do not mix private
    # circumstances of unrelated NPCs to pack more actors into a prompt.
    related = [c for c in sorted(eligible, key=priority)
               if c.actor_ids == first.actor_ids and c.minute == first.minute]
    return related[:8]


def advance(snapshot, request, *, generate, config, history, cancelled, on_candidate,
            checkpoint, recovered, spent, progress):
    state = snapshot['world_state']
    now = state['meta']['world_time']
    target = destination(snapshot, request, calendar_weeks=config.get('_lta_contract') == 4)
    count, estimate = period_budget(snapshot, now, target, config)
    limit = config.get('_lta_auto_cap', estimate) if request.max_llm_calls is None else request.max_llm_calls
    prior = snapshot.get('last_long_term_advance') or {}
    hero_periods = config.get('_lta_contract', 1) >= 3
    recorded_request = request.model_dump(exclude={'resume_id'} if hero_periods else
                                          {'resume_id', 'autonomy', 'wishes', 'wish_mode', 'limits', 'forbidden'})
    if not config.get('_wish_tracking') and request.wish_mode == 'desired':
        recorded_request.pop('wish_mode', None)
    execution = prior['execution_id'] if request.resume_id else config.get('_advance_id') or identity(
        'advance-execution', snapshot.get('history_head'), now, state['meta']['turn_id'],
        request.model_dump(exclude=set() if config.get('_wish_tracking') else {'wish_mode'}))
    continuing = bool(request.resume_id)
    previous_coverage = prior.get('coverage', {}) if continuing else {}
    origin = prior['start'] if continuing else now
    span = prior['period_span'] if continuing else max(1, ceil((target - now) / max(1, count)))
    turn = state['meta']['turn_id'] + 1
    result = deepcopy(snapshot)
    report = dict(execution_id=execution, start=origin, requested_target=target, actual_target=now,
                  request=prior['request'] if continuing else recorded_request,
                  delegation=dict(mode='player_controlled', actor_id=state['camera']['controlled_actor_id'],
                                  start=origin, end=target), turn_id=turn,
                  period_span=span, period_offset=prior['period_offset']+len(prior['periods']) if continuing else 0,
                  periods=[], visits=dict(prior.get('visits', {})), considered=list(prior['considered']) if continuing else [],
                  max_llm_calls=limit, estimated_calls=estimate, llm_calls=0, interruption=None,
                  decisions=[], accepted=[], quiet=[], unresolved=[], diagnostics=[])
    if config.get("_lta_contract") == 4:
        report["chapter_contract"] = True
    if hero_periods:
        report['delegation'].update(mode=request.autonomy, branch_root=(
            prior['delegation'].get('branch_root', snapshot.get('history_head')) if continuing
            else snapshot.get('history_head')))
    if config.get('_lta_recovery'):
        report['recovery_contract'] = True
    if not recovered:
        progress('threads', report)
    if config.get('_wish_tracking') and not recovered:
        from backend.runtime_v3.advance_wishes import threads
        report['wish_threads'] = deepcopy(prior['wish_threads']) if continuing else threads(snapshot, request.wishes, ordered=config.get('_lta_recovery'))
    if recovered:
        result, report = recovered['snapshot'], recovered['report']
        limit = report['max_llm_calls']
    report['llm_calls'] = max(spent, report['llm_calls'])
    batch = WorldHistoryV3().to_dict()
    history = dict(history or {})
    while report['actual_target'] < target and not report['interruption']:
        if cancelled and cancelled.is_set():
            return None
        if any(n >= 2 for n in report.get('stalled', {}).values()):
            report['stop_reason'] = 'story_review'
            break
        start = report['actual_target']
        end = target if limit == 0 else min(start + span, target)
        if limit:
            end = min([end, *(b['due_minute'] for b in temporal_boundaries(result['world_state'])
                               if start < b['due_minute'] < end)])
        wishes = report.get('wish_threads', [])
        progress('plan', report)
        projection = plan(result, request, history, version=config.get('_extraction_contract', 11),
                          until=end, visits=report['visits'], hero_periods=hero_periods, wish_threads=wishes)
        actor_id = report['delegation']['actor_id']
        hero_turn = hero_periods and (report['period_offset'] + len(report['periods'])) % 2 == 0
        group = select_group(projection, report['visits'], report['considered'],
                             hero_focus=actor_id if hero_turn else None,
                             wish_attempts={w['id']:w['attempts'] for w in wishes} if wishes and (
                                 request.wish_mode == 'authored' or hero_turn) else None)
        if config.get('_lta_recovery') and group and group[0].kind == 'wish' and request.wish_mode == 'authored':
            group = [group[0]]
        remaining = limit - report['llm_calls']
        phone = result['world_state']['meta']['communication']
        reserve = 1 + int(bool(phone.get('social') and phone.get('presentation') == 'phone'))
        # Hold completion calls when this allocation can reach the target.
        # A smaller explicit extension still buys complete pairs of period calls.
        intervals_left = ceil((target-start)/span)
        if config.get('_lta_recovery') and limit > 2 and (remaining >= intervals_left*2+reserve or end == target):
            remaining = max(0, remaining - reserve)
        if group and limit and remaining < 2 and projection.actual_target > start:
            report['stop_reason'] = 'budget'
            report['unresolved'].extend(dict(id=c.id, reason='budget') for c in group)
            break
        if group and limit and start < group[0].minute < projection.actual_target:
            # At a dated event, replan immediately. It may create an earlier due
            # process or unlock a dependency anywhere in the remaining interval.
            projection.actual_target = group[0].minute
            projection.interruption = None
        period_id = identity('advance-period', execution, start, projection.actual_target)
        group_ids = [c.id for c in group] if limit and generate else []
        # The period planner selects opportunities. Unselected alternatives are
        # not failed events or obligations, and must not inflate History.
        selected_ids = {c.id for c in group}
        projection.candidates = [
            c for c in projection.candidates
            if c.id in selected_ids or (c.requires_player and c.minute <= projection.actual_target)
        ]
        selected_wishes = [w for w in wishes if any(c.kind == 'wish' and c.source_id == w['id'] for c in group)]
        authority = None
        if hero_periods and group_ids and group[0].actor_ids == (actor_id,):
            if actor_id != result['world_state']['camera']['controlled_actor_id'] or not origin <= start <= end <= target:
                raise ValueError('Полномочия периода больше не действуют.')
            authority = PeriodAuthority(actor_id, period_id, turn, start, projection.actual_target,
                                        request.autonomy, frozenset(request.forbidden), '' if wishes else request.wishes, request.limits)
        if group_ids:
            progress('authored' if selected_wishes and request.wish_mode == 'authored' else 'simulate', report)
        proofs_before = {w['id']:len(w['proofs']) for w in selected_wishes}
        staged_wishes = deepcopy(selected_wishes)
        try:
            output = _run_period(result, request.model_copy(update={'max_llm_calls': max(0, remaining)}),
                                 generate=generate, config=config, history=history, cancelled=cancelled,
                                 on_candidate=on_candidate, projection=projection, turn_id=turn,
                                 period_id=period_id, authority=authority, wishes=staged_wishes, preceding=[w for w in wishes if w not in selected_wishes], progress=lambda stage:progress(stage, report), selected_group=group if group_ids else [])
        except BackgroundGenerationError as exc:
            report['stop_reason'] = 'provider_error'
            report['llm_calls'] += exc.calls
            report['diagnostics'].append(dict(kind='provider_error', code=exc.code))
            break
        for original, staged in zip(selected_wishes, staged_wishes):
            original.update(staged)
        if output is None:
            return None
        result, changes, period = output
        if period['llm_calls']:
            for item in selected_wishes:
                item['attempts'] += 1
                if config.get('_lta_recovery') and request.wish_mode == 'authored':
                    stalls = report.setdefault('stalled', {})
                    cid = item['id']
                    stalled = not item['complete'] and not item.get('obstacle') and item.get('blocked') != 'lta_explicit_limit'
                    stalls[cid] = stalls.get(cid, 0)+1 if stalled and len(item['proofs']) == proofs_before[cid] else 0
        considered = sorted({cid for c in group for cid in c.actor_ids}) if group_ids else []
        if hero_periods and not authority and actor_id in considered:
            considered.remove(actor_id)
        for cid in considered:
            report['visits'][cid] = report['visits'].get(cid, 0) + 1
        report['considered'] = list(dict.fromkeys([*report['considered'], *group_ids]))
        receipt = dict(id=period_id, start=start, end=period['actual_target'], actor_ids=considered,
                       candidate_ids=group_ids,
                       accepted_candidate_ids=[cid for g in period['accepted'] for cid in g['candidate_ids']],
                       event_ids=[e['id'] for e in changes['events']])
        report['periods'].append(receipt)
        changes['state_changes'].append(dict(kind='long_term_period', turn_id=turn, execution_id=execution, **receipt))
        for key in ('accepted', 'quiet', 'unresolved', 'diagnostics'):
            report[key].extend(period[key])
        report['actual_target'] = period['actual_target']
        report['decisions'] = period['decisions']
        report['interruption'] = period['interruption']
        report['llm_calls'] += period['llm_calls']
        progress('commit', report)
        if checkpoint:
            # SQLite binds the next read to the just-accepted private History
            # head. The player's save/variant still publishes in one transaction.
            history = checkpoint(result, report, changes)
        else:
            for section, rows in changes.items():
                batch[section].extend(rows)
                history[section] = [*history.get(section, []), *rows]
    result['world_state']['meta']['turn_id'] = turn
    report['resumable'] = report['actual_target'] < target and not report['interruption']
    if hero_periods:
        report['awaiting_decision'] = bool(report['interruption'] and report['actual_target'] < target
                                           and report['delegation']['actor_id'])
    report['coverage'] = dict(accepted_groups=len(report['accepted']), quiet_groups=len(report['quiet']),
                              rejected_causes=sum(r['reason']=='rejected' for r in report['unresolved']),
                              budget_unattempted=sum(r['reason']=='budget' for r in report['unresolved']))
    for key in ('accepted_groups', 'quiet_groups', 'rejected_causes'):
        report['coverage'][key] += previous_coverage.get(key, 0)
    report['previous_calls'] = prior.get('previous_calls', 0) + prior['llm_calls'] if continuing else 0
    if not limit:
        report['status'] = 'calendar_only'
    elif report['resumable'] or report['coverage']['rejected_causes'] or any(
            row['reason'] != 'player_decision' for row in report['unresolved']):
        report['status'] = 'incomplete'
    elif report['coverage']['accepted_groups']:
        report['status'] = 'developed'
    elif report['coverage']['quiet_groups']:
        report['status'] = 'quiet'
    else:
        report['status'] = 'calendar_only'

    if report['actual_target'] == target and not report['interruption']:
        if continuing and prior.get('pending_stages'):
            report['pending_stages'] = list(prior['pending_stages'])
        elif limit:
            phone = result['world_state']['meta']['communication']
            report['pending_stages'] = ['arrival']
            if phone.get('presentation') == 'phone' and phone.get('social'):
                report['pending_stages'].insert(0, 'social_activity')
    result['last_long_term_advance'] = report
    result.pop('last_time_skip', None)
    batch['state_changes'].append(dict(kind='long_term_advance', turn_id=turn, minute=report['actual_target'],
                                       before=now, after=report['actual_target'], report=deepcopy(report)))
    return result, batch, report
