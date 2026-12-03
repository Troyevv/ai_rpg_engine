"""LTA orchestration. Every period goes through the same calendar, context and Resolver."""
from copy import deepcopy
from math import ceil

from backend.runtime_v3.commitments import temporal_boundaries
from backend.runtime_v3.long_term import _run_period, automatic_call_limit, destination, interval_count, period_budget, plan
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
            checkpoint, recovered, spent, progress, stage_checkpoint=None):
    state = snapshot['world_state']
    now = state['meta']['world_time']
    target = destination(snapshot, request, calendar_weeks=config.get('_lta_contract') == 4)
    count, estimate = period_budget(snapshot, now, target, config)
    limit = request.max_llm_calls
    if limit is None:
        limit = config.get('_lta_auto_cap', automatic_call_limit(estimate, interval=config.get('_lta_interval'), start=now, target=target))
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
    if continuing and request.thinking is not None:
        report['request'] = dict(report['request'], thinking=request.thinking)
    if config.get("_lta_contract") == 4:
        report["chapter_contract"] = True
    if hero_periods:
        report['delegation'].update(mode=request.autonomy, branch_root=(
            prior['delegation'].get('branch_root', snapshot.get('history_head')) if continuing
            else snapshot.get('history_head')))
    if config.get('_lta_recovery'):
        report['recovery_contract'] = True
    interval = bool(config.get('_lta_interval'))
    if interval:
        report['interval_contract'] = True
        report['story_plan'] = deepcopy(prior.get('story_plan', [])) if continuing else []
        report['accepted_memory'] = deepcopy(prior.get('accepted_memory', [])) if continuing else []
        if continuing:
            if request.wish_mode == 'desired':
                report['stalled'] = dict(prior.get('stalled', {}))
            for k in ('arrival_draft', 'arrival_feedback', 'interval_feedback', 'interval_draft'):
                if k in prior:
                    report[k] = prior[k]
    if not recovered:
        progress('threads', report)
    if config.get('_wish_tracking') and not recovered:
        from backend.runtime_v3.advance_wishes import threads
        report['wish_threads'] = deepcopy(prior['wish_threads']) if continuing else threads(snapshot, request.wishes, ordered=config.get('_lta_recovery') and not interval)
    if recovered:
        result, report = recovered['snapshot'], recovered['report']
        limit = report['max_llm_calls']
        report.pop('failure', None)
        report.pop('stop_reason', None)
        report.pop('review_reason', None)
    report['llm_calls'] = max(spent, report['llm_calls'])
    span = report['period_span']
    split_attempted = False
    batch = WorldHistoryV3().to_dict()
    history = dict(history or {})
    while report['actual_target'] < target and not report['interruption']:
        if cancelled and cancelled.is_set():
            return None
        if request.wish_mode == 'authored' and any(n >= 2 for n in report.get('stalled', {}).values()):
            report['review_reason'] = 'authored_stalled'
            report['stop_reason'] = 'story_review'
            break
        start = report['actual_target']
        if (result['world_state']['meta'].get('clocks') or {}).get('stopped'):
            report['interruption'] = dict(kind='time_stopped', minute=start)
            break
        end = target if limit == 0 else min(start + span, target)
        boundaries = [b['due_minute'] for b in temporal_boundaries(result['world_state'])] if limit else []
        end = min((minute for minute in boundaries if start < minute < end), default=end)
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
        if config.get('_lta_recovery') and group and group[0].kind == 'wish' and request.wish_mode == 'authored' and not interval:
            group = [group[0]]
        if interval and not group and projection.actual_target > start:
            from backend.runtime_v3.long_term import Candidate
            focus = actor_id or next((cid for cid, actor in result['world_state']['characters'].items()
                                      if actor['life_status'] != 'dead'), None)
            if focus:
                group = [Candidate(identity('interval', execution, start), 'interval', focus, (focus,), projection.actual_target, 0, ())]
        remaining = limit - report['llm_calls']
        phone = result['world_state']['meta']['communication']
        reserve = 1 + int(interval) + int(bool(phone.get('social') and phone.get('presentation') == 'phone'))
        # Hold completion calls when this allocation can reach the target.
        # A smaller explicit extension still buys complete pairs of period calls.
        intervals_left = interval_count(start, target, span, boundaries) if interval else ceil((target-start)/span)
        if config.get('_lta_recovery') and limit > 2 and (remaining >= intervals_left*2+reserve or (not interval and end == target)):
            remaining = max(0, remaining - reserve)
            if interval:
                remaining = max(2, remaining - 2 * (intervals_left - 1))
        draft = report.get('interval_draft') if interval else None
        min_calls = 2
        if draft:
            ready = bool(draft.get('parts')) and not draft.get('ranges') and not draft.get('repair_pending')
            min_calls = 0 if ready else 1
        if group and limit and remaining < min_calls and projection.actual_target > start:
            report['stop_reason'] = 'budget'
            report['unresolved'].extend(dict(id=c.id, reason='budget') for c in group)
            break
        if group and limit and start < group[0].minute < projection.actual_target:
            # At a dated event, replan immediately. It may create an earlier due
            # process or unlock a dependency anywhere in the remaining interval.
            projection.actual_target = group[0].minute
            projection.interruption = None
        period_id = identity('advance-period', execution, start, projection.actual_target)
        group_ids = [c.id for c in group] if limit and generate and (not interval or remaining >= min_calls) else []
        # The period planner selects opportunities. Unselected alternatives are
        # not failed events or obligations, and must not inflate History.
        selected_ids = {c.id for c in group}
        projection.candidates = [
            c for c in projection.candidates
            if c.id in selected_ids or (c.requires_player and c.minute <= projection.actual_target)
        ]
        selected_wishes = [w for w in wishes if any(c.kind == 'wish' and c.source_id == w['id'] for c in group)]
        authority = None
        if hero_periods and group_ids and actor_id and (interval or group[0].actor_ids == (actor_id,)):
            if actor_id != result['world_state']['camera']['controlled_actor_id'] or not origin <= start <= end <= target:
                raise ValueError('Полномочия периода больше не действуют.')
            authority = PeriodAuthority(actor_id, period_id, turn, start, projection.actual_target,
                                        request.autonomy, frozenset(request.forbidden), '' if wishes else request.wishes, request.limits, interval=interval)
        if interval:
            selected_wishes = [w for w in wishes if not w['complete'] and not w.get('obstacle')]
        if group_ids:
            progress('authored' if selected_wishes and request.wish_mode == 'authored' else 'simulate', report)
        proofs_before = {w['id']:len(w['proofs']) + len(w.get('progress_events', [])) for w in selected_wishes}
        staged_wishes = deepcopy(selected_wishes)
        try:
            runner = _run_period
            extra = {}
            if interval and group_ids:
                from backend.runtime_v3.long_term_interval import simulate
                runner = simulate
                extra.update(interval_report=report, stage_checkpoint=stage_checkpoint)
            output = runner(result, request.model_copy(update={'max_llm_calls': max(0, remaining)}),
                            generate=generate, config=config, history=history, cancelled=cancelled,
                            on_candidate=on_candidate, projection=projection, turn_id=turn,
                            period_id=period_id, authority=authority, wishes=staged_wishes,
                            preceding=[w for w in wishes if w not in selected_wishes],
                            progress=lambda stage:progress(stage, report),
                            selected_group=group if group_ids else [], **extra)
        except BackgroundGenerationError as exc:
            report['stop_reason'] = 'provider_error'
            report['llm_calls'] += exc.calls
            stage = getattr(exc, 'stage', 'long_term_narrative')
            report['diagnostics'].append(dict(kind='provider_error', stage=stage, code=exc.code))
            if interval:
                report['failure'] = dict(code=exc.code, stage=stage)
                if exc.code == 'call_budget':
                    report['stop_reason'] = 'budget'
                duration = projection.actual_target - start
                if duration > 1440 and not report.get('interval_draft') and (
                        stage == 'long_term_narrative' and exc.code == 'output_limit' or exc.code == 'budget_preflight'):
                    span = report['period_span'] = max(1440, duration // 2)
                    if stage_checkpoint:
                        stage_checkpoint(result, report)
                    if not split_attempted and remaining - exc.calls >= 2:
                        split_attempted = True
                        report.pop('stop_reason', None)
                        report.pop('failure', None)
                        continue
            break
        for original, staged in zip(selected_wishes, staged_wishes):
            original.update(staged)
        if output is None:
            return None
        result, changes, period = output
        if interval:
            period['diagnostics'] = [dict(w, period_id=period_id) for w in period['diagnostics']]
        if interval and period.get('failure'):
            report['failure'] = period['failure']
        if interval and period.get('stop_reason') == 'story_review' and not period.get('failure'):
            # Semantic review needs a new author draft. Replaying the isolated scene cannot help.
            report.pop('interval_draft', None)
        if interval and 'story_plan' in period:
            report['story_plan'] = period['story_plan']
            recent = [dict(minute=e.get('minute'), text=e['text']) for e in changes['events'] if e.get('text')]
            for section in ('residences', 'roles', 'objective_relations', 'threads'):
                for c in changes['state_changes']:
                    for rid, row in c.get('upserts', {}).get(section, {}).items():
                        recent.append(dict(minute=c.get('minute'), section=section, id=rid,
                                           state={k:row[k] for k in ('status','state','location_id','kind','title') if k in row}))
            report['accepted_memory'] = (report['accepted_memory'] + recent)[-32:]
        if period.get('stop_reason'):
            report['stop_reason'] = period['stop_reason']
            if period.get('review_reason'):
                report['review_reason'] = period['review_reason']
            if interval:
                report['interval_feedback'] = period['diagnostics'][-4:]
        elif interval:
            report.pop('interval_feedback', None)
        if period.get('stop_reason') and period['actual_target'] == start and not period['accepted'] and not period['quiet']:
            report['llm_calls'] += period['llm_calls']
            report['diagnostics'].extend(period['diagnostics'])
            report['unresolved'].extend(period['unresolved'])
            break
        if period['llm_calls']:
            for item in selected_wishes:
                item['attempts'] += 1
                if config.get('_lta_recovery') and (request.wish_mode == 'authored' or interval):
                    stalls = report.setdefault('stalled', {})
                    cid = item['id']
                    stalled = not item['complete'] and not item.get('obstacle') and item.get('blocked') != 'lta_explicit_limit'
                    waiting = interval and any(w['id'] in item.get('follows', []) and not w['complete']
                                               and not w.get('obstacle') for w in wishes)
                    evidence = len(item['proofs']) + len(item.get('progress_events', []))
                    stalls[cid] = stalls.get(cid, 0)+1 if stalled and not waiting and evidence == proofs_before[cid] else 0
        considered = sorted({cid for c in group for cid in c.actor_ids}) if group_ids else []
        if 'episodes' in period:
            considered = sorted({cid for episode in period['episodes'] for cid in episode['actors']})
        if hero_periods and not authority and actor_id in considered:
            considered.remove(actor_id)
        for cid in considered:
            report['visits'][cid] = report['visits'].get(cid, 0) + 1
        report['considered'] = list(dict.fromkeys([*report['considered'], *group_ids]))
        receipt = dict(id=period_id, start=start, end=period['actual_target'], actor_ids=considered,
                       candidate_ids=group_ids,
                       accepted_candidate_ids=[cid for g in period['accepted'] for cid in g['candidate_ids']],
                       event_ids=[e['id'] for e in changes['events']])
        if 'episodes' in period:
            receipt.update(episodes=period['episodes'], calls=period['llm_calls'])
        report.pop('interval_draft', None)
        report.pop('failure', None)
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
        if period.get('stop_reason'):
            break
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
