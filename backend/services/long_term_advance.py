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
    sequential = config.get('_lta_contract') in (2, 3, 4)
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
    # The provider receipt and branch checkpoint commit separately. On worker loss
    # between them, replay only the outstanding complete reply of this exact job.
    unacknowledged = None
    durable_calls = recovered['report']['llm_calls'] if recovered else 0
    if config.get('_lta_interval') and job.get('attempt_epoch', 0) and spent > durable_calls:
        with storage.connect() as db:
            row = db.execute('''SELECT id, stage, status, response_text, context_json,
                json_extract(diagnostics_json,'$.context_key') AS context_key
                FROM llm_requests WHERE job_id=? ORDER BY rowid DESC LIMIT 1''', (job['id'],)).fetchone()
        if row and row['stage'] in ('long_term_narrative','long_term_extraction','long_term_repair') and row['status'] == 'complete':
            unacknowledged = dict(row)
            spent -= 1  # The runner counts this receipt once when consuming it below.

    from time import time
    public = dict(config.get('_lta_progress') or {})
    public.setdefault('started', time())
    public.setdefault('visible_changes', 0)
    public.setdefault('confirmed', 0)

    previous = before.get('last_long_term_advance') or {}
    if not recovered and config['long_term_advance'].get('resume_id') and previous:
        from backend.repositories.advance_chronicle import project
        with storage.connect() as db:
            last_view = project(db, job['save_id'], before, before)
        public.update(visible_changes=len(last_view['timeline']),
                      confirmed=sum(w['status'] == 'fulfilled' for w in last_view.get('wishes', [])))
    prior_calls = previous.get('previous_calls', 0) + previous.get('llm_calls', 0) if config['long_term_advance'].get('resume_id') else 0
    public['previous_calls'] = prior_calls

    def progress(stage, report=None, *, persist=True):
        if not sequential:
            return
        public['stage'] = stage
        public['calls'] = counted_calls()
        public['sequence'] = public.get('sequence', 0) + 1
        if report:
            state = before['world_state']
            # Only a durable checkpoint may move the calendar on this screen.
            minute = report['actual_target'] if stage != 'commit' else public.get('minute', report['start'])
            public.update(start=report['start'], target=report['requested_target'], minute=minute,
                          start_label=calendar_label(state, report['start']), current_label=calendar_label(state, minute),
                          target_label=calendar_label(state, report['requested_target']),
                          limit=report['max_llm_calls'], period=report['period_offset']+len(report['periods'])+
                          int(stage in ('threads','plan','authored','simulate','validate')),
                          wishes=len(report.get('wish_threads', [])))
        if persist:
            storage.save_lta_progress(job, public)

    progress('restore' if recovered else 'prepare', recovered['report'] if recovered else None)

    def checkpoint(snapshot, report, changes):
        report['llm_calls'] = counted_calls()
        from backend.repositories.advance_chronicle import project
        with storage.connect() as db:
            view = project(db, job['save_id'], before, dict(snapshot, last_long_term_advance=report), final=changes)
        public['visible_changes'] = len(view['timeline'])
        public['confirmed'] = sum(w['status'] == 'fulfilled' for w in view.get('wishes', []))
        progress('saved_period', report, persist=False)
        storage.save_lta_checkpoint(job, snapshot, report, captured, period_changes=changes, public_progress=public)
        return read_at(snapshot)

    def stage_checkpoint(snapshot, report):
        stored_report = dict(report, llm_calls=counted_calls())
        try:
            storage.save_lta_checkpoint(job, snapshot, stored_report, captured)
        except ValueError as exc:
            from backend.services.provider_attempt import RequestJournalError
            raise RequestJournalError('Не удалось сохранить промежуточный результат перехода.') from exc

    def generate(stage, messages, limit, temperature, *, context_key, **extra):
        nonlocal unacknowledged
        stage_name = {'long_term_extraction':'extract','long_term_repair':'repair',
                      'long_term_arrival_check':'verify', 'long_term_arrival':'scene','social_activity':'social'}.get(stage)
        if stage_name:
            progress(stage_name)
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
                and any('Верни JSON: scene — закрытая сцена этой группы' in m['content'] or 'и wish_targets.' in m['content'] for m in messages)):
            extra['response_format'] = {'type':'json_object'}
        captured.append(
            dict(
                stage=stage,
                context_key=context_key,
                messages=list(messages),
                selection=getattr(messages, "selection", {}),
            )
        )

        if unacknowledged is not None:
            row = unacknowledged
            unacknowledged = None
            if (row['stage'] != stage or json.loads(row['context_key'] or 'null') != context_key
                    or json.loads(row['context_json']) != list(messages)):
                from backend.runtime_v3.simulation import BackgroundGenerationError
                raise BackgroundGenerationError('Контекст сохранённого ответа изменился.', code='recovery_context_changed')
            messages.request_id = row['id']
            return (row['response_text'],)

        if stage == 'long_term_arrival' and config.get('_lta_contract') == 4:
            save_stages()  # Freeze the exact POV prompt before entering the provider.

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
            checkpoint=checkpoint if sequential else None, stage_checkpoint=stage_checkpoint, recovered=recovered, spent=spent, progress=progress,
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
            if 'arrival' in report.get('pending_stages', []):
                progress('chapter', report)
            arrival_history = read_at(after) if report.get('pending_stages') else history
            pinned = next((f for f in reversed(captured) if report.get('chapter_contract') and f['stage'] == 'long_term_arrival'), None)
            if pinned and recovered and 'arrival' in report.get('pending_stages', []):
                # The worker may have died after the durable provider receipt and
                # before the checkpoint acknowledging this stage. A new sibling
                # has a different job ID, so it cannot consume the old reply.
                with storage.connect() as db:
                    receipt = db.execute("""SELECT response_text FROM llm_requests WHERE job_id=?
                        AND stage='long_term_arrival' AND status='complete' ORDER BY rowid DESC LIMIT 1""",
                        (job['id'],)).fetchone()
                    checked = db.execute('''SELECT response_text, context_json FROM llm_requests WHERE job_id=? AND stage='long_term_arrival_check' AND status='complete' ORDER BY rowid DESC LIMIT 1''', (job['id'],)).fetchone()
                if receipt:
                    pinned = dict(pinned, completed_reply=receipt['response_text'])
                if checked:
                    pinned = dict(pinned, verification=(json.loads(checked['context_json']), checked['response_text']))
            if not pinned and not job['replaces_id'] and config['long_term_advance'].get('resume_id'):
                pinned = next((f for f in reversed(frames) if f['stage'] == 'long_term_arrival'), None)
            turns = []
            if report.get('chapter_contract') and 'arrival' in report.get('pending_stages', []) and not pinned:
                camera = after['world_state']['camera']
                turns, _ = storage.context_history(job['save_id'], job['replaces_id'], config.get('recent_turns', 6),
                    camera.get('pov_actor_id') or camera.get('controlled_actor_id'), before.get('campaign', {}).get('protagonist_id'))
            def capture_arrival(messages):
                captured.append(dict(stage='long_term_arrival', context_key=[report['execution_id'], 'arrival'],
                                     messages=list(messages), selection=messages.selection))
            def chapter_timeline():
                from backend.repositories.advance_chronicle import project
                with storage.connect() as db:
                    return project(db, job['save_id'], before, after, final=batch)['timeline']
            finish_stages(after, batch, report, config, generate, before, arrival_history,
                          handle.cancelled, social_warnings, save_stages, turns, pinned, capture_arrival, chapter_timeline)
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
        decision_view = public_advance_choices(report['interruption'], report['decisions'], state=after['world_state'])
        question = next(c['context'] for c in decision_view['decisions'] if c['kind'] == 'hero_decision')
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
    choices, warnings = [], []
    arrival = after.pop('_public_arrival', None)
    chapter_changes = {}
    if arrival:
        from backend.runtime_v3.narrative_frame import menu
        text, frame = arrival
        choices, warnings = menu(frame, after['world_state'])
        if report.get('chapter_contract'):
            chapter_changes.update(chapter_number=report['chapter']['number'], menu_available=len(choices))
    if (report.get('chapter_contract') and not report['interruption'] and report['actual_target'] == report['requested_target']
            and not (set(report.get('pending_stages', [])) - {'arrival'}) and (not arrival or warnings)):
        chapter_changes['retry_chapter'] = True
    storage.job_progress(job["id"], "validating", narrative=text, complete=True)
    if not handle.cancelled.is_set():
        summary = {k:report[k] for k in ('start','requested_target','actual_target','status','llm_calls')} if sequential else report
        progress('chronicle', report)
        from backend.repositories.advance_chronicle import project
        with storage.connect() as db:
            batch['advance_chronicle'] = project(db, job['save_id'], before, after, final=batch)
        stage = ('decision' if report['interruption'] else 'scene_error' if report.get('stop_reason') == 'arrival_error'
                 else 'error' if report.get('stop_reason') in ('story_review','provider_error')
                 else 'budget' if report.get('resumable') or chapter_changes.get('retry_chapter') and not arrival else 'complete')
        progress(stage, report)
        storage.commit_job(job['id'], after, choices, dict(long_term_advance=summary,
                           interpretation_warnings=warnings+social_warnings, **chapter_changes), history_batch=batch)

def arrival_context(after, before, batch, report, config, history, turns, pinned, limit, timeline=()):
    from backend.runtime_v3.context import build_context, ContextMessages
    if pinned:
        return ContextMessages(pinned['messages'], pinned['selection'])

    camera_view = deepcopy(after)
    current = camera_view['world_state']
    old = before['world_state']
    if current['camera']['situation'] == old['camera']['situation']:
        current['camera']['situation'] = ''
    for cid, actor in current['characters'].items():
        if actor['situation'] == old['characters'].get(cid, {}).get('situation'):
            actor['situation'] = ''
    direction = None
    instruction = ('Короткая открытая сцена по окончании перехода. Учитывай только доступное текущей точке зрения. '
                   'Не совершай действий за героя.')
    if report.get('chapter_contract'):
        instruction = ''
        direction = dict(start=calendar_label(current, report['start']),
            arrival=calendar_label(current, report['actual_target']),
            direction='Открой новую главу полноценной игровой сценой в настоящем времени. '
            'Начни в установленном месте с конкретной детали и инициативы присутствующих. '
            'Покажи знакомые POV перемены через обстановку, поведение и реплики. '
            'Оставь живую ситуацию для ответа, не пересказывай хронику. '
            'Делегирование закончилось: никаких решений или реплик за игрока.')
        if report.get('interval_contract'):
            from backend.runtime_v3.chapter_grounding import anchor
            direction['anchor'] = anchor(current)
            direction['timeline'] = list(timeline)
            if config.get('_extraction_contract', 1) >= 11:
                from backend.runtime_v3.long_term_periods import closing_exchange
                exchange = closing_exchange(report, current)
                if exchange:
                    direction['just_said'] = dict(messages=exchange, instruction=(
                        'Последние реплики на момент arrival. Продолжи с их последствий. '
                        'Учитывай, кто что уже услышал.'))
            turns = []
        if report.get('wish_threads'):
            from backend.runtime_v3.advance_wishes import known_progress
            pov = current['camera'].get('pov_actor_id') or current['camera']['controlled_actor_id']
            direction['confirmed_period_changes'] = known_progress(report['wish_threads'], current, pov, history['events'])
        history = dict(history, events=[*history['events'], *batch['events']])
    def compose():
        return build_context(camera_view, turns, instruction, 'turn', config.get('context_length', 32768), limit,
                             world_history=history, extraction_contract=config['_extraction_contract'],
                             prompts=config.get('_prompts'), max_input=config.get('_budget_caps', {}).get('max_input'),
                             chapter_opening=direction)
    # Projection is free. If dense History exceeds the model's context, keep dated
    # samples across the whole interval; the chronicle itself retains every visible row.
    while True:
        try:
            return compose()
        except ValueError:
            rows = (direction or {}).get('timeline', [])
            if not rows:
                if direction and direction.pop('just_said', None):
                    continue
                raise
            direction.setdefault('timeline_total', len(rows))
            direction['timeline'] = rows[1::2]



def finish_stages(after, batch, report, config, generate, before, history, cancelled, warnings, checkpoint, turns, pinned, capture_arrival, chapter_timeline):
    """Use the accepted POV for the existing arrival, separately from private NPC prose."""
    from backend.runtime_v3 import narrative_frame
    from backend.runtime_v3.chapter_grounding import verify, ChapterContradiction
    from backend.runtime_v3.simulation import optional_generate, BackgroundGenerationError
    from backend.services.smartphone import consider
    stages = report.get('pending_stages', [])
    for stage in list(stages):
        exhausted = report['llm_calls'] >= report['max_llm_calls']
        prepare_pending = stage == 'arrival' and report.get('chapter_contract') and not pinned
        recorded_reply = (report.get('arrival_draft') or (pinned or {}).get('completed_reply')) if stage == 'arrival' else None
        if cancelled.is_set() or (exhausted and not prepare_pending and recorded_reply is None):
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
                active_stage = 'long_term_arrival'
                limit = config.get('max_tokens', 2000)
                if report.get('interval_contract') and config.get('budget_mode') == 'auto':
                    # Six choices (label and optional dialogue) plus title share the scene's call.
                    limit += 6 * 96 + 64
                    limit = min(limit, config['_budget_caps'].get('max_output') or limit, config['context_length'] - 256)
                chapter = report.get('chapter_contract')
                if chapter:
                    report.setdefault('arrival_status', report['status'])
                timeline = chapter_timeline() if report.get('interval_contract') and not pinned else []
                messages = arrival_context(after, before, batch, report, config, history, turns, pinned, limit, timeline)
                feedback = report.get('arrival_feedback')
                if feedback and report.get('interval_contract') and config['_extraction_contract'] >= 11:
                    feedback += (' Начни с обстановки в момент anchor.time, без новых действий, слов '
                                 'или решений героя. В начале рядом только anchor.present_ids. Если кто-то '
                                 'присоединится к сцене, покажи его появление после начального момента.')
                    frame = after['world_state']['camera']
                    if frame['mode'] == 'actor' and frame['present_character_ids'] == [frame['controlled_actor_id']]:
                        feedback += (' В момент открытия герой один. Начни с неподвижной точки зрения. '
                                     'Можно дать игроку повод действовать через деталь места или звук извне.')
                if feedback and all(m['content'] != feedback for m in messages):
                    messages.append(dict(role='system', content=feedback))
                if exhausted and recorded_reply is None:
                    capture_arrival(messages)
                    break
                reply = recorded_reply
                if reply is None:
                    reply = ''.join(optional_generate(call)('long_term_arrival', messages, limit,
                                    config.get('temperature', .8), response_format={'type':'json_object'}))
                decoded = narrative_frame.recorded_reply(reply, messages, chapter=chapter)
                if chapter and decoded is None and reply.strip() and not reply.lstrip().startswith(('{', '[', '```')):
                    decoded = (reply.strip(), {})
                if not decoded or not decoded[0].strip() or (chapter and decoded[0] == reply and reply.lstrip().startswith('{')):
                    if reply.lstrip().startswith('{'):
                        from backend.runtime_v3.structured_payload import object_payload
                        object_payload(reply)
                    raise ValueError('Модель не вернула сцену прибытия.')
                if chapter and config.get('_lta_recovery'):
                    actions, _ = narrative_frame.menu(decoded[1], after['world_state'])
                    if len(actions) != 6:
                        raise ValueError('Для открытия главы нужны шесть доступных герою вариантов действий.')
                if report.get('interval_contract'):
                    report['arrival_draft'] = reply
                    checkpoint()
                    check_receipt = (pinned or {}).get('verification')
                    if not check_receipt and report['llm_calls'] >= report['max_llm_calls']:
                        break
                    def check(stage, messages, *args, **kwargs):
                        if check_receipt and check_receipt[0] == list(messages):
                            return [check_receipt[1]]
                        if report['llm_calls'] >= report['max_llm_calls']:
                            raise BackgroundGenerationError('Исчерпан лимит проверки сцены.')
                        return optional_generate(call)(stage, messages, *args, **kwargs)
                    active_stage = 'long_term_arrival_check'
                    try:
                        check_limit = 512 + config.get('_reasoning_reserve', 0)
                        if config.get('budget_mode') != 'auto':
                            check_limit = min(check_limit, config.get('max_tokens', check_limit))
                        verify(check, after['world_state'], decoded[0], output_limit=check_limit)
                    except ChapterContradiction as exc:
                        report.pop('arrival_draft', None)
                        report['arrival_feedback'] = str(exc)
                        raise
                    report.pop('arrival_draft', None)
                    report.pop('arrival_feedback', None)
                if chapter:
                    title = decoded[1].get('chapter_title')
                    if not isinstance(title, str) or not title.isprintable() or not 1 <= len(title.strip()) <= 120:
                        title = 'Новая глава'
                    number = before.get('chapter_number', 1) + 1
                    report['chapter'] = dict(number=number, title=title.strip())
                    after['chapter_number'] = number
                    if report.get('arrival_status'):
                        report['status'] = report['arrival_status']
                after['_public_arrival'] = decoded
            except (ValueError, BackgroundGenerationError) as exc:
                from backend.runtime_v3.structured_payload import invalid_response_code
                code = exc.code if isinstance(exc, BackgroundGenerationError) else invalid_response_code(exc)
                if isinstance(exc, ChapterContradiction):
                    code = 'scene_contradiction'
                report['failure'] = dict(stage=active_stage, code=code)
                report['stop_reason'] = 'arrival_error'
                warnings.append(dict(section=stage, reason=str(exc), action='resume'))
                break
        if cancelled.is_set():
            return
        report.pop('failure', None)
        stages.remove(stage)
        checkpoint()
    if stages:
        report.setdefault('stop_reason', 'budget')
        report.update(status='incomplete', resumable=True)
