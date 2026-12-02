"""Existing job/variant transaction and provider accounting for Long-term Advance."""

import json
from copy import deepcopy
from backend.runtime_v3.long_term import run
from backend.runtime_v3.calendar import calendar_label
from backend.runtime_v3.repository import read_history, relationship_reader
from backend.runtime_v3.milestones import reader
from backend.runtime_v3.personality import history_reader
from backend.services.usage import tracked_stream
from context_builder import describe_context


def execute(storage, job, handle, chat_stream, config):
    before = json.loads(job["memory_before_json"] or job["before_json"])
    config = dict(config, _extraction_contract=config.get('_extraction_contract', 1))
    sequential = config.get('_lta_contract') in (2, 3)
    recovered = json.loads(job.get('lta_checkpoint_json') or 'null')
    def read_at(snapshot):
        head = snapshot.get('history_head')
        with storage.connect() as db:
            history, _ = read_history(db, head)
        from backend.runtime_v3.repository import advance_receipt_reader
        return dict(history, _relationship_query=relationship_reader(storage, head),
                    _milestone_query=reader(storage, head), _development_query=history_reader(storage, head),
                    _advance_receipts=advance_receipt_reader(storage, head))

    history = read_at(recovered['snapshot'] if recovered else before)
    frames = json.loads(job["context_json"]) if job["context_json"] else []
    captured = recovered['frames'] if recovered else []
    def counted_calls():
        with storage.connect() as db:
            return db.execute("SELECT COUNT(*) FROM llm_requests WHERE job_id=?", (job["id"],)).fetchone()[0]

    spent = counted_calls() if sequential else 0

    def checkpoint(snapshot, report, changes):
        report['llm_calls'] = counted_calls()
        storage.save_lta_checkpoint(job, snapshot, report, captured, period_changes=changes)
        return read_at(snapshot)

    def generate(stage, messages, limit, temperature, *, context_key, **extra):
        # Only the root scene can reuse the original context unconditionally.
        # Later periods must see the regenerated branch's own accepted outcomes.
        if frames and stage == "long_term_narrative" and (not sequential or not captured):
            frame = next(
                (
                    f
                    for f in frames
                    if f["stage"] == stage and f.get("context_key") == context_key
                ),
                None,
            )
            if frame is None and not sequential:
                raise ValueError(
                    "Сохранённый контекст длительного перехода не соответствует группе."
                )
            if frame is not None:
                messages[:] = frame["messages"]
                messages.selection = frame["selection"]
        if (stage == 'long_term_narrative' and config.get('provider') == 'deepseek'
                and any('Верни JSON: scene — закрытая сцена этой группы' in m['content'] for m in messages)):
            extra['response_format'] = {'type':'json_object'}
        captured.append(
            dict(
                stage=stage,
                context_key=context_key,
                messages=list(messages),
                selection=getattr(messages, "selection", {}),
            )
        )

        def on_stream(stream):
            handle.stream = stream
            if handle.cancelled.is_set():
                stream.close()

        return tracked_stream(
            storage,
            chat_stream,
            job["id"],
            stage,
            config,
            messages,
            dict(describe_context(messages), context_key=context_key),
            temperature=temperature,
            max_tokens=limit,
            model=config["model"],
            require_complete=True,
            cancel_event=handle.cancelled,
            on_stream=on_stream,
            provider=config.get("provider", "local"),
            api_key=handle.api_key,
            **extra,
        )

    if recovered and recovered.get('final') is not None:
        after, report = recovered['snapshot'], recovered['report']
        batch, social_warnings = recovered['final']['batch'], recovered['final']['warnings']
    else:
        output = run(
            before,
            config["long_term_advance"],
            generate=generate,
            config=config,
            history=history,
            cancelled=handle.cancelled,
            on_candidate=lambda messages,audit:storage.record_extraction_candidate(getattr(messages,'request_id',None),audit),
            checkpoint=checkpoint if sequential else None, recovered=recovered, spent=spent,
            recorded_groups=[f["context_key"] for f in frames if f["stage"]=="long_term_narrative"] if frames else None,
        )
        if output is None:
            return
        after, batch, report = output
        social_warnings = []
        if not sequential and config.get('_extraction_contract',1) >= 11 and report['llm_calls'] < report['max_llm_calls']:
            from backend.services.smartphone import consider
            def public_activity(stage, messages, limit, temperature, **extra):
                report['llm_calls'] += 1
                return generate(stage, messages, limit, temperature, context_key='social_activity', **extra)
            sequence = after['world_state']['smartphone']['sequence']
            consider(before, after, batch, config, public_activity, handle.cancelled, social_warnings)
            if report['status'] in ('calendar_only','quiet') and after['world_state']['smartphone']['sequence'] > sequence:
                report['status'] = 'developed'
            for entry in batch['state_changes']:
                if entry.get('kind') == 'long_term_advance':
                    entry['report'] = dict(report)
    if sequential:
        after['last_long_term_advance'] = report
        def save_stages(complete=False):
            report['llm_calls'] = counted_calls()
            for change in batch['state_changes']:
                if change.get('kind') == 'long_term_advance':
                    change['report'] = dict(report)
            storage.save_lta_checkpoint(job, after, report, captured,
                                        final=dict(batch=batch, warnings=social_warnings, complete=complete))
        if not ((recovered or {}).get('final') or {}).get('complete'):
            report['llm_calls'] = max(report['llm_calls'], spent)
            save_stages()
            finish_stages(after, batch, report, config, generate, before, read_at(after),
                          handle.cancelled, social_warnings, save_stages)
            if handle.cancelled.is_set():
                return
            save_stages(complete=True)
    # Zero-budget jobs still have a recorded request/before boundary for regenerate.
    if sequential:
        storage.save_lta_context(job, captured, before)
    else:
        storage.save_context(job["id"], captured, before)
    text = "Длительный переход: " + calendar_label(after["world_state"])
    if (report["interruption"] or {}).get("kind") == "pregnancy_due":
        from backend.runtime_v3.kinship import knowledge_status
        state = after["world_state"]
        process = state["pregnancies"][report["interruption"]["source_id"]]
        observer = state["camera"]["pov_actor_id"] or state["camera"]["controlled_actor_id"]
        if knowledge_status(state, observer, process["fact_id"]) == "known":
            text += "\nНаступил срок родов."
        text += "\nПереход остановлен. Продолжи обычным ходом: можно осмотреться, отреагировать или остаться в стороне."
    elif (report["interruption"] or {}).get("kind") == "hero_decision":
        from backend.runtime_v3.selectors import public_advance_choices
        public = public_advance_choices(report['interruption'], report['decisions'], state=after['world_state'])
        question = next(c['context'] for c in public['decisions'] if c['kind'] == 'hero_decision')
        text += "\n" + question + " Сделай обычный ход за героя."
    elif report["interruption"]:
        text += "\nПереход прерван: требуется решение игрока."
    if report.get('pending_stages'):
        text += "\nПериоды сохранены. Можно продолжить с оставшегося заключительного этапа."
    elif report['status'] == 'incomplete':
        text += "\nСимуляция неполная. Принятые события сохранены; часть причин осталась без результата."
    elif report.get('awaiting_decision'):
        text += " После решения можно продолжить к исходной дате."
    elif report['status'] == 'calendar_only' and sequential:
        text += "\nНа этом этапе продвинулись календарь и объективные процессы."
    elif report['status'] == 'calendar_only':
        text += "\nИзменился календарь. Жизнь NPC в этом переходе не моделировалась."
    elif report['status'] == 'quiet':
        text += "\nРассмотренные ситуации пока не привели к новым событиям."
    text += f"\nРазрешено групп: {len(report['accepted'])}. Нерешённых причин: {len(report['unresolved'])}."
    choices, warnings = [], []
    arrival = after.pop('_public_arrival', None)
    if arrival:
        from backend.runtime_v3.narrative_frame import menu
        text, frame = arrival
        choices, warnings = menu(frame, after['world_state'])
    storage.job_progress(job["id"], "validating", narrative=text, complete=True)
    if not handle.cancelled.is_set():
        summary = {k:report[k] for k in ('start','requested_target','actual_target','status','llm_calls')} if sequential else report
        storage.commit_job(job['id'], after, choices, dict(long_term_advance=summary,
                           interpretation_warnings=warnings+social_warnings), history_batch=batch)

def finish_stages(after, batch, report, config, generate, before, history, cancelled, warnings, checkpoint):
    """Use the accepted POV for the existing arrival, separately from private NPC prose."""
    from backend.runtime_v3 import narrative_frame
    from backend.runtime_v3.context import build_context
    from backend.runtime_v3.simulation import optional_generate, BackgroundGenerationError
    from backend.services.smartphone import consider
    stages = report.get('pending_stages', [])
    for stage in list(stages):
        if cancelled.is_set() or report['llm_calls'] >= report['max_llm_calls']:
            break
        def call(name, messages, limit, temperature, **kwargs):
            report['llm_calls'] += 1
            return generate(name, messages, limit, temperature,
                            context_key=[report['execution_id'], stage], **kwargs)
        if stage == 'social_activity':
            sequence = after['world_state']['smartphone']['sequence']
            origin_state = before['world_state']
            interval = dict(before, world_state=dict(origin_state, meta=dict(origin_state['meta'], world_time=report['start'])))
            # The period nodes already own these events in History. Pass them to
            # phone planning without appending duplicates to the final node.
            interval_events = {eid for period in history['state_changes']
                               if period.get('kind') == 'long_term_period'
                               and period.get('execution_id') == report['execution_id']
                               for eid in period['event_ids']}
            activity = dict(batch, events=[e for e in history['events'] if e['id'] in interval_events])
            existing_events = len(activity['events'])
            consider(interval, after, activity, config, call, cancelled, warnings)
            batch['events'].extend(activity['events'][existing_events:])
            if sequence != after['world_state']['smartphone']['sequence']:
                report['status'] = 'developed' if report['status'] == 'quiet' else report['status']
        else:
            try:
                limit = config.get('max_tokens', 2000)
                camera_view = deepcopy(after)
                current = camera_view['world_state']
                old = before['world_state']
                if current['camera']['situation'] == old['camera']['situation']:
                    current['camera']['situation'] = ''
                for cid, actor in current['characters'].items():
                    if actor['situation'] == old['characters'].get(cid, {}).get('situation'):
                        actor['situation'] = ''
                messages = build_context(camera_view, [], 'Короткая открытая сцена по окончании перехода. '
                    'Учитывай только доступное текущей точке зрения. Не совершай действий за героя.',
                    'turn', config.get('context_length', 32768), limit, world_history=history,
                    extraction_contract=config['_extraction_contract'], prompts=config.get('_prompts'),
                    max_input=config.get('_budget_caps', {}).get('max_input'))
                reply = ''.join(optional_generate(call)('long_term_arrival', messages, limit,
                                config.get('temperature', .8), response_format={'type':'json_object'}))
                decoded = narrative_frame.recorded_reply(reply, messages)
                if not decoded or not decoded[0].strip():
                    raise ValueError('Модель не вернула сцену прибытия.')
                after['_public_arrival'] = decoded
            except (ValueError, BackgroundGenerationError) as exc:
                report['stop_reason'] = 'arrival_error'
                warnings.append(dict(section=stage, reason=str(exc), action='resume'))
                break
        if cancelled.is_set():
            return
        stages.remove(stage)
        checkpoint()
    if stages:
        report.setdefault('stop_reason', 'budget')
        report.update(status='incomplete', resumable=True)
