"""Author an elapsed interval, then resolve dated episodes against its evolving branch."""
from copy import deepcopy
from dataclasses import replace
import json

from backend.runtime_v3 import advance_wishes
from backend.runtime_v3.calendar import current_time
from backend.runtime_v3.camera import observe
from backend.runtime_v3.commitments import temporal_boundaries
from backend.runtime_v3.context import build_context
from backend.runtime_v3.long_term import Candidate, _run_period, advance_clock, player_interruption
from backend.runtime_v3.models import WorldHistoryV3, identity
from backend.runtime_v3.simulation import BackgroundGenerationError, optional_generate
from backend.runtime_v3.structured_payload import object_payload
from backend.services.token_budget import interval_extraction_output, extraction_reserve, interval_output, interval_visible, preflight_downstream
from context_builder import estimate


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


AUTHOR = """Ты ведущий длительного перехода. Весь отрезок времени проживают люди с разными целями и знаниями.
day=0 начинается в start текущего периода. Используй даты от start до end включительно. Исходная сцена
кампании и прожитые события до start — прошлое. Продолжай их последствия. Покажи, как прежние события меняли дальнейшие решения. Можно
сжимать месяцы в несколько предложений. Выбирай значимые эпизоды и их даты согласно истории. Возможны
инициативы вне исходной камеры, повседневные перемены, отказ, новая линия и обоснованное спокойствие.
Контекст Director подсказывает возможности. Ни камера, ни список подсказок не ограничивают место и состав
эпизодов. Уважай индивидуальные знания, характер, согласие, правила мира и ограничения риска.
В wish_dependencies перечисли причинные зависимости пожеланий, например {"w2":["w1"]}. Совпадение участников само по себе не задаёт порядок.
План — частная рабочая память ведущего на ВЕСЬ переход. Пересмотри его по принятому канону в каждом периоде.
Предположения плана не произошли. Не извлекай последствия из плана. Пожелания требуют развития либо
обоснованной альтернативы. Не выдавай признание, предложение или визит за взаимность или постоянное жильё.
Верни JSON с полями plan, wish_targets, episodes, quiet_reason. plan — массив открытых линий со строками
line, possibility, decision и массивами actor_ids, depends_on (имена линий/пожеланий). Отрази инициативы NPC,
связи между пожеланиями и потенциальные развилки. episodes — прожитые эпизоды только текущего периода,
по времени: [{day:число полных суток от начала периода, actor_ids:[ID], text:"что произошло и почему",
depends_on:[номера предшествующих эпизодов начиная с 1]}]. Для точной даты можно указать offset_minutes
от начала периода. При одновременном указании day и минут внутри суток они складываются. У каждой записи своя законченная проза. Оставь quiet_reason с содержательной причиной,
если весь отрезок прошёл без значимых событий. wish_targets задаёт критерии проверки, даже когда исход
ещё открыт: [{wish_id,evidence:[{kind,actor,target,value,co_residents}]}]. kind — relation, household,
residence или role. Нужны ID персонажей и места; у household перечисли всех сожителей. Не приписывай
герою решения сверх делегированного режима. Пиши на языке кампании."""

EXTRACT = """Извлеки изменения из каждого пронумерованного эпизода по отдельности, включая независимые
и причинно связанные изменения. В depends_on перечисли номера более ранних эпизодов, без исхода которых данный эпизод невозможен. Номер episode начинается с 1. Каждая delta использует обычный контракт
последствий; elapsed_minutes=0, время уже задал ведущий. Оценку полномочий запиши в episodes[i].delta.hero_agency. Не добавляй длительность к дате эпизода.
Для решения героя о работе или учёбе различай обычную смену и радикальный отказ от сложившейся карьеры.
При закрытии или замене роли укажи significance: routine для обычного перевода, повышения или планового окончания
обучения, major для радикального выбора (например, уход из профессии). Такой выбор в hero_agency — irreversible.
При увольнении по решению другого лица укажи transition=external и decision_actor_id.
При подтверждённом сообщении о постоянном жилье можно связать Fact с каноническим адресом:
claim={subject_id:ID жильца,predicate:"residence",value:ID места,scope:""}. Отметь только фактических получателей.
Предположения плана не события. Пожелания и список участников не дают согласия, Knowledge или присутствия.
Не восстанавливай пропущенные эпизоды из фантазии. Включи delta и при отсутствии перемен.
Оцени именно прожитый текст в целом: coverage=interval для развития отрезка, quiet для обоснованного
спокойствия или isolated_scene, если одиночное мгновение подменяет длительный период. Краткость сама по себе
не ошибка. Если ведущий пропустил критерии проверки пожеланий, можно добавить wish_targets с wish_id
и evidence (relation, residence, household, role); критерий сам по себе не подтверждает результат. Верни JSON {"coverage":"interval","episodes":[{"episode":1,"delta":{...}}]}."""


RELATION_TARGETS = (' Для критерия relation используй в value канонический вид связи: '
                    + ', '.join(advance_wishes.RELATION_KINDS) + '. Начало отношений пары — partner.')


def story_plan(rows):
    if not isinstance(rows, list):
        raise ValueError('plan должен быть массивом сюжетных линий')
    result = []
    for row in rows:
        if isinstance(row, str):
            row = dict(line=row)
        if not isinstance(row, dict) or not isinstance(row.get('line'), str) or not row['line'].strip():
            raise ValueError('В плане отсутствует название линии')
        item = {key: row[key] for key in ('line', 'possibility', 'decision') if isinstance(row.get(key), str)}
        for key in ('actor_ids', 'depends_on'):
            values = row.get(key, [])
            if isinstance(values, list):
                item[key] = [v for v in values if isinstance(v, str)]
        result.append(item)
    return result


def extraction_envelope(messages):
    msg = next(m for m in messages if m['content'].startswith('JSON Schema\n'))
    delta = json.loads(msg['content'].split('\n', 1)[1])
    definitions = delta.pop('$defs', {})
    # Extraction metadata is optional. Runtime verifies bound targets even without a claim.
    delta['required'] = [k for k in delta.get('required', []) if k != 'wish_outcomes']
    scene_fields = delta['properties']['scene']['properties']
    scene_fields['elapsed_minutes'] = dict(type='integer', const=0)
    scene_fields.pop('end_time', None)
    entry = dict(type='object', required=['episode', 'delta'], additionalProperties=False,
                 properties=dict(episode=dict(type='integer', minimum=1),
                                 depends_on=dict(type='array', items=dict(type='integer',minimum=1)), delta=delta))
    schema = dict(type='object', required=['episodes','coverage'], additionalProperties=False,
                  properties=dict(coverage=dict(enum=['interval','quiet','isolated_scene']), episodes=dict(type='array', items=entry)))
    from backend.services.draft_initial import runtime_schema
    target_schema = runtime_schema(advance_wishes.Target, inline_refs=False)
    definitions.update(target_schema.pop('$defs', {}))
    schema['properties']['wish_targets'] = dict(type='array', items=target_schema)
    schema['$defs'] = definitions
    msg['content'] = 'JSON Schema\n' + encode(schema)
    return messages


def extraction_payload(reply):
    """Recover one missing object terminator in a complete extraction envelope."""
    try:
        wire, _ = object_payload(reply)
    except json.JSONDecodeError as exc:
        # A closing array cannot end an open JSON object. Only insert its
        # terminator if the entire response then parses with unique keys.
        if exc.msg != "Expecting ',' delimiter" or exc.doc[exc.pos:exc.pos + 1] != ']':
            raise
        prefix = exc.doc[:exc.pos] + '}]'
        try:
            # Require this exact bracket to terminate the top-level episodes
            # array. Never guess delimiters inside an individual consequence.
            envelope, _ = object_payload(prefix + '}')
            if not envelope or next(reversed(envelope)) != 'episodes':
                raise exc
            wire, _ = object_payload(prefix + exc.doc[exc.pos + 1:])
        except ValueError:
            raise exc from None
        return wire, dict(code='extraction_object_terminator_restored', position=exc.pos)
    return wire, None


def episode_delta(entry, diagnostics):
    """Adapt an episode to the regular Resolver without changing its authority or timestamp."""
    delta = dict(entry['delta'])
    if 'hero_agency' in entry:
        if 'hero_agency' in delta and delta['hero_agency'] != entry['hero_agency']:
            raise ValueError('conflicting_episode_agency')
        delta['hero_agency'] = entry['hero_agency']
    scene = delta.get('scene')
    duration = scene.get('elapsed_minutes') if isinstance(scene, dict) else None
    if type(duration) is int and 0 < duration <= 10080:
        # The author already dated this endpoint. A duration estimate cannot advance it twice.
        delta['scene'] = dict(scene, elapsed_minutes=0)
        diagnostics.append(dict(episode=entry['episode'], code='episode_duration_ignored', minutes=duration))
    return delta


def resolver_receipt(messages):
    return dict(request_id=getattr(messages, 'request_id', None),
                selection={key: messages.selection[key] for key in ('pacing', 'initiative')})


def resolution_context(receipt):
    from backend.runtime_v3.context import ContextMessages
    messages = ContextMessages([], receipt['selection'])
    messages.request_id = receipt['request_id']
    return messages


def resolve_episode(resolve, delta, messages, wishes, before, report, number, repair):
    """Compare speculative interpretations from one baseline before publishing either."""
    from types import SimpleNamespace
    from backend.runtime_v3.long_term import preserves_outcomes

    trial = deepcopy(wishes)
    output = resolve(delta, trial, messages)
    if output is None:
        return None
    part = output[2]
    errors = part['diagnostics']
    if repair and errors and not part['interruption'] and any(r['reason'] == 'rejected' for r in part['unresolved']):
        report['diagnostics'].extend(dict(w, episode=number, attempt='original') for w in errors)
        try:
            fixed, repair_messages = repair(errors)
        except ValueError as exc:
            report['diagnostics'].append(dict(episode=number, code='repair_failed', reason=str(exc)))
        else:
            revised_wishes = deepcopy(wishes)
            revision = resolve(fixed, revised_wishes, repair_messages)
            if revision is None:
                return None

            def outcomes(packet):
                return SimpleNamespace(state=packet[0]['world_state'], history=packet[1])

            if preserves_outcomes(before, outcomes(output), outcomes(revision)):
                output, trial = revision, revised_wishes
            else:
                report['diagnostics'].append(dict(episode=number, code='repair_removed_accepted_change'))
    for wish, updated in zip(wishes, trial):
        wish.update(updated)
    return output


def simulate(snapshot, request, *, generate, config, history, cancelled, on_candidate, projection, turn_id,
             period_id, authority, wishes, preceding, progress, selected_group, interval_report, stage_checkpoint=None):
    state = snapshot['world_state']
    start, end = projection.start, projection.actual_target
    result = deepcopy(snapshot)
    result['world_state']['meta']['turn_id'] = turn_id
    batch = WorldHistoryV3().to_dict()
    report = dict(actual_target=start, interruption=None, decisions=[], diagnostics=[], accepted=[],
                  quiet=[], unresolved=[], episodes=[], llm_calls=0)
    generate = optional_generate(generate)
    group_ids = [c.id for c in selected_group]
    key = [period_id, *group_ids]
    focus = authority.actor if authority else selected_group[0].actor_ids[0]
    camera = observe(snapshot, focus, allow_protagonist=True)
    related = {cid for w in wishes for cid in w['actors']}
    related.update(cid for c in selected_group for cid in c.actor_ids)
    related.add(focus)
    cause_ids = {c.source_id for c in selected_group}
    period_threads = [t for t in state['threads'].values() if t['status'] in ('active', 'developing')
                      and (related.intersection(t['character_ids']) or t['id'] in cause_ids)]
    camera['_background_actor_ids'] = sorted(related | {cid for t in period_threads for cid in t['character_ids']})
    # This request-local camera frames a period, not a census of the focus location.
    frame = camera['world_state']['camera']
    established = set(state['camera']['present_character_ids']) if frame['location_id'] == state['camera']['location_id'] else set()
    frame['present_character_ids'] = [cid for cid in frame['present_character_ids']
                                      if cid in established or cid in related]
    context = dict(prompts=config.get('_prompts'), world_history=history,
                   max_input=config.get('_budget_caps', {}).get('max_input'),
                   extraction_contract=config['_extraction_contract'], pacing_decision=projection.policy)
    window = dict(origin=current_time(state, interval_report['start']), target=current_time(state, interval_report['requested_target']),
                  start=current_time(state, start), end=current_time(state, end), minutes=end-start)
    direction = (encode(window) + '\n' + projection.policy['period_direction'] + '\n' +
                 (authority.instructions(tracked=True) if authority else 'У героя нет делегированных полномочий.') +
                 advance_wishes.instructions(wishes, request.wish_mode, state, focus, history.get('events', []), interval=True))
    obligations = [dict(id=c.id, kind=c.kind, source_id=c.source_id, minute=c.minute)
                   for c in selected_group if c.kind in ('scheduled','birth')]
    memory = dict(reason=request.reason, due=obligations, plan=interval_report['story_plan'], confirmed=interval_report.get('accepted_memory', []),
                  previous_wishes=[dict(id=w['id'], complete=w['complete']) for w in preceding],
                  previous_review=interval_report.get('interval_feedback'), risk=projection.policy.get('risk', {}))
    stalled_wishes = [w['id'] for w in wishes if interval_report.get('stalled', {}).get(w['id'], 0) >= 2]
    if stalled_wishes:
        memory['revisit_wishes'] = stalled_wishes
        direction += '\nПересмотри перечисленные в revisit_wishes линии по принятой истории. Раскрой доступный шаг или обусловленную обстоятельствами альтернативу.'
    direction += '\nРабочая память ведущего / GM-only\n' + encode(memory)
    open_threads = len(period_threads)
    narrative_limit = interval_output(config, end-start, open_threads, len(wishes))
    pending = interval_report.get('interval_draft') or {}
    if pending.get('period_id') != period_id:
        pending = dict(period_id=period_id)
    def save_draft():
        interval_report['interval_draft'] = pending
        if stage_checkpoint:
            stage_checkpoint(snapshot, interval_report)
    active_stage = 'long_term_narrative'
    length = config.get('context_length', 32768)
    def call(stage, messages, limit, temperature):
        nonlocal active_stage
        active_stage = stage
        if report['llm_calls'] >= request.max_llm_calls:
            raise BackgroundGenerationError('Лимит обращений исчерпан', code='call_budget')
        report['llm_calls'] += 1
        return ''.join(generate(stage, messages, limit, temperature, context_key=key, response_format={'type':'json_object'}))

    def extraction(text, reserve, feedback=None, *, resolver_feedback=False, actor_ids=()):
        nonlocal active_stage
        active_stage = 'long_term_repair' if feedback else 'long_term_extraction'
        instructions = (EXTRACT + RELATION_TARGETS + f'\nПериод {start}–{end}. Пожелания: ' + json.dumps(
            [dict(wish_id=w['id'], text=w['text']) for w in wishes], ensure_ascii=False))
        if authority:
            instructions += '\n' + authority.instructions(tracked=True)
        if obligations:
            instructions += '\nДатированные процессы: ' + encode(obligations)
        if feedback:
            instructions += ('\nИсправь извлечение по диагностике Resolver: ' if resolver_feedback else
                             '\nИсправь структуру ответа Extraction: ') + feedback
        # The observer camera is synthetic here. A period can span many places:
        # use the authored cast and dated causes, not every resident at its anchor.
        cast = related | set(actor_ids)
        scoped_camera = dict(camera['world_state']['camera'])
        scoped_camera['present_character_ids'] = [cid for cid in scoped_camera['present_character_ids'] if cid in cast]
        view = dict(camera, world_state=dict(camera['world_state'], camera=scoped_camera),
                    _background_actor_ids=sorted(cast))
        return extraction_envelope(build_context(view, [], instructions, 'background', length, reserve,
            relevance_input='\n'.join([request.reason or '', *(w['text'] for w in wishes)]),
            extraction_text=text, period_authority=authority, wish_tracking=bool(wishes),
            **context))

    try:
        draft = pending.get('narrative')
        if draft is None:
            messages = build_context(camera, [], direction, 'background', length, narrative_limit,
                                     interval_author_rules=AUTHOR + RELATION_TARGETS, **context)
            expected = max(1, interval_visible(config, narrative_limit))
            preflight_downstream(config, lambda reserve: extraction('', reserve), 'long_term_extraction',
                                 expected_visible=expected if config.get('budget_mode') == 'auto' else None)
            draft, _ = object_payload(call('long_term_narrative', messages, narrative_limit, config.get('temperature', .8)))
        episodes = draft.get('episodes')
        quiet = draft.get('quiet_reason')
        if not isinstance(episodes, list) or not episodes and not (isinstance(quiet, str) and quiet.strip()):
            raise ValueError('Нет прожитых эпизодов или причины спокойного периода')
        if 'narrative' not in pending:
            pending['narrative'] = draft
            save_draft()
        try:
            report['story_plan'] = story_plan(draft.get('plan'))
        except ValueError as exc:
            # Optional author metadata cannot discard independent lived changes.
            report['diagnostics'].append(dict(code='plan_unavailable', reason=str(exc)))
            report['story_plan'] = deepcopy(interval_report['story_plan'])
        if not report['story_plan']:
            report['story_plan'] = [dict(line=w['text'], actor_ids=w['actors'], depends_on=w.get('follows', []))
                                    for w in wishes]
            report['story_plan'].extend(dict(line=t['description'], actor_ids=t['character_ids'])
                                        for t in period_threads)
        advance_wishes.bind_dependencies(wishes, preceding, draft.get('wish_dependencies'))
        advance_wishes.bind_targets(wishes, draft.get('wish_targets'), state)
        if cancelled and cancelled.is_set():
            return None
        source = encode(dict(quiet_reason=draft.get('quiet_reason'),
                             episodes=[dict(episode=i, text=e.get('text'), day=e.get('day'), offset_minutes=e.get('offset_minutes'),
                                            actor_ids=e.get('actor_ids', []), depends_on=e.get('depends_on', []))
                                       for i,e in enumerate(episodes, 1) if isinstance(e, dict)]))
        # Keep global episode numbers and the entire lived text for causality and
        # coverage. Retry smaller output ranges after length or JSON syntax failures.
        ranges = pending.setdefault('ranges', [[1, len(episodes)]])
        parts = pending.setdefault('parts', [])
        authored = {cid for e in episodes if isinstance(e, dict) and isinstance(e.get('actor_ids'), list)
                    for cid in e['actor_ids'] if isinstance(cid, str) and cid in state['characters']}
        while ranges:
            first, last = ranges[0]
            selected_text = encode(episodes[first-1:last])
            batch_limit = interval_extraction_output(config, estimate([{'content':selected_text}]), max(0, last-first+1))
            feedback = pending.get('feedback')
            messages = extraction(source, extraction_reserve(config, batch_limit), feedback, actor_ids=authored)
            if first != 1 or last != len(episodes):
                messages.append(dict(role='user', content=f'Оцени coverage всего текста. Верни delta только для эпизодов {first}–{last}. Сохрани исходную нумерацию и зависимости.'))
            try:
                wire, normalization = extraction_payload(call(active_stage, messages, batch_limit, .1))
                rows, coverage = wire.get('episodes'), wire.get('coverage')
                if not isinstance(rows, list) or coverage not in ('interval', 'quiet', 'isolated_scene'):
                    raise ValueError('Extraction не подтвердила охват периода или не вернула episodes')
                if not episodes and (rows or coverage != 'quiet'):
                    raise ValueError('Extraction расходится с описанием спокойного периода')
                if (first, last) != (1, len(episodes)) and any(not isinstance(row, dict)
                        or type(row.get('episode')) is not int or not first <= row['episode'] <= last for row in rows):
                    raise ValueError('Extraction вернула эпизод за пределами запрошенной группы')
            except (BackgroundGenerationError, ValueError) as exc:
                transport = isinstance(exc, BackgroundGenerationError)
                if transport and exc.code != 'output_limit':
                    raise
                if first < last and (transport or isinstance(exc, json.JSONDecodeError)):
                    if not transport:
                        diagnostic = dict(code='extraction_json_range_split', first=first, last=last,
                                          position=exc.pos, request_id=getattr(messages, 'request_id', None))
                        pending.setdefault('range_diagnostics', []).append(diagnostic)
                    mid = (first + last) // 2
                    ranges[:1] = [[first, mid], [mid + 1, last]]
                    pending.pop('feedback', None)
                elif feedback or transport:
                    raise
                else:
                    pending['feedback'] = str(exc)
                save_draft()
                if report['llm_calls'] >= request.max_llm_calls:
                    raise
                continue
            part = dict(wire=wire, receipt=resolver_receipt(messages))
            if normalization:
                part['normalization'] = normalization
            parts.append(part)
            ranges.pop(0)
            pending.pop('feedback', None)
            save_draft()
        report['diagnostics'].extend(pending.get('range_diagnostics', []))
        report['diagnostics'].extend(dict(part['normalization'], request_id=part['receipt']['request_id'])
                                     for part in parts if part.get('normalization'))
        entries = [row for part in parts for row in part['wire']['episodes']]
        coverage = 'isolated_scene' if any(part['wire']['coverage'] == 'isolated_scene' for part in parts) else parts[0]['wire']['coverage']
        receipts = {row['episode']:part['receipt'] for part in parts for row in part['wire']['episodes']
                       if isinstance(row, dict) and type(row.get('episode')) is int}
        if coverage == 'isolated_scene':
            report['stop_reason'] = 'story_review'
            report['review_reason'] = 'isolated_scene'
            report['diagnostics'].append(dict(code='interval_not_covered', section='episodes'))
            return result, batch, report
        for part in parts:
            advance_wishes.bind_targets(wishes, part['wire'].get('wish_targets'), state)
        indexed = {}
        dependencies = {}
        for entry in entries:
            n = entry.get('episode') if isinstance(entry, dict) else None
            if type(n) is int and 1 <= n <= len(episodes):
                indexed[n] = None if n in indexed else entry
                dependencies[n] = entry.get('depends_on', [])
            else:
                report['diagnostics'].append(dict(code='unknown_episode', section='episodes'))
        if not episodes:
            report['quiet'].append(dict(minute=end, candidate_ids=[], event_ids=[], summaries=[]))
    except BackgroundGenerationError as exc:
        exc.stage = active_stage
        exc.calls = report['llm_calls']
        raise
    except ValueError as exc:
        from backend.runtime_v3.structured_payload import invalid_response_code
        code = invalid_response_code(exc)
        if code == 'budget_preflight':
            error = BackgroundGenerationError(str(exc), code=code)
            error.stage, error.calls = active_stage, report['llm_calls']
            raise error from exc
        report['failure'] = dict(stage=active_stage, code=code)
        report['diagnostics'].append(dict(code='interval_response_invalid', reason=str(exc)))
        report['stop_reason'] = 'story_review'
        return result, batch, report

    from backend.runtime_v3.long_term_promotions import remap_references
    from backend.runtime_v3.resolver import normalized
    promoted_ids = {}
    initial_boundaries = {(b['id'], b['due_minute']) for b in temporal_boundaries(state)}
    accepted = set()
    history = dict(history)
    for n, ep in enumerate(episodes, 1):
        if cancelled and cancelled.is_set():
            return None
        cursor = result['world_state']['meta']['world_time']
        due = player_interruption(temporal_boundaries(result['world_state']), state['camera']['controlled_actor_id'],
                                  cursor, config['_extraction_contract'])
        try:
            if not isinstance(ep, dict) or not isinstance(ep.get('text'), str) or not ep['text'].strip():
                raise ValueError('missing_episode_text')
            offset = ep.get('offset_minutes')
            day = ep.get('day')
            if type(day) is int:
                if offset is None:
                    offset = day * 1440
                elif type(offset) is int and 0 <= offset < 1440:
                    offset += day * 1440
                elif type(offset) is int and offset // 1440 != day:
                    raise ValueError('conflicting_episode_date')
            if type(offset) is int and end < start + offset <= projection.actual_target:
                break
            if type(offset) is not int or not cursor <= start + offset <= end:
                raise ValueError('episode_outside_window')
            minute = start + offset
            if (result['world_state']['meta'].get('clocks') or {}).get('stopped') and minute > cursor:
                break
            if due and due['minute'] < minute:
                report['interruption'] = due
                end = due['minute']
                break
            author_deps, extracted_deps = ep.get('depends_on', []), dependencies.get(n, [])
            if not isinstance(author_deps,list) or not isinstance(extracted_deps,list):
                raise ValueError('invalid_episode_dependencies')
            deps = [*author_deps, *extracted_deps]
            if any(type(i) is not int or i not in accepted for i in deps):
                raise ValueError('episode_dependency_unconfirmed')
            entry = indexed.get(n)
            if entry is None or not isinstance(entry.get('delta'), dict):
                raise ValueError('episode_delta_missing_or_ambiguous')
            delta = episode_delta(entry, report['diagnostics'])
            if promoted_ids:
                delta = remap_references(delta, promoted_ids)
            actors = remap_references(ep.get('actor_ids', []), promoted_ids)
            cast = result['world_state']['characters']
            promotions = delta.get('promotions', [])
            proposed = {p['id'] for p in promotions if isinstance(p,dict) and isinstance(p.get('id'),str)} if isinstance(promotions,list) else set()
            if not isinstance(actors, list) or any(not isinstance(cid, str) or (cid not in cast and cid not in proposed) for cid in actors):
                raise ValueError('invalid_episode_actors')
            actors = [cid for cid in actors if cid in cast]
        except ValueError as exc:
            report['diagnostics'].append(dict(episode=n, code=str(exc)))
            report['unresolved'].append(dict(id=f'{period_id}/{n}', reason='rejected'))
            continue
        episode_id = identity('interval-episode', period_id, n)
        episode_authority = authority if authority and authority.actor in actors else None
        anchor = episode_authority.actor if episode_authority else next(
            (cid for cid in [*actors, *cast] if cid != state['camera']['controlled_actor_id']
             and cast[cid]['life_status'] != 'dead'), focus)
        ids = tuple(dict.fromkeys([anchor, *actors]))
        group = [Candidate(episode_id, 'episode', episode_id, ids, minute, 0, ())]
        group.extend(c for c in selected_group if c.minute == minute)
        projection_ep = replace(projection, start=cursor, actual_target=minute, candidates=group, interruption=None)
        def resolve(delta, trial_wishes, source_messages):
            if not episode_authority and isinstance(delta, dict):
                # NPC-only episodes use the usual protected-player Resolver.
                delta = {k:v for k,v in delta.items() if k != 'hero_agency'}
            output = _run_period(result, request.model_copy(update={'max_llm_calls':2}), config=config, history=history,
                               cancelled=cancelled, projection=projection_ep, period_id=episode_id, turn_id=turn_id,
                               selected_group=group, authority=replace(episode_authority, period_id=episode_id) if episode_authority else None,
                               wishes=trial_wishes, on_candidate=on_candidate, progress=progress,
                               material=(ep['text'], delta, source_messages))
            if on_candidate and output is not None:
                _, changes, validation = output
                on_candidate(source_messages, dict(kind='lta_episode_validation', period_id=period_id,
                    episode_id=episode_id, episode=n, minute=minute, event_ids=[e['id'] for e in changes['events']],
                    accepted=validation['accepted'], quiet=validation['quiet'], unresolved=validation['unresolved'],
                    diagnostics=validation['diagnostics'], interruption=validation['interruption']))
            return output
        def repair_episode(errors):
            cached = pending.get('episode_fix') or {}
            if cached.get('number') == n:
                return cached['delta'], resolution_context(cached['receipt'])
            repair_source = encode([dict(episode=n, text=ep['text'])])
            repair_limit = interval_extraction_output(config, estimate([{'content':repair_source}]), 1)
            repair = extraction(repair_source, extraction_reserve(config, repair_limit),
                                encode(dict(episode=n, rejected=errors, previous=delta)), resolver_feedback=True, actor_ids=actors)
            pending['repair_pending'] = n
            save_draft()
            fixed_reply = call('long_term_repair', repair, repair_limit, .1)
            pending.pop('repair_pending', None)
            pending['repair_used'] = True
            fixed, normalization = extraction_payload(fixed_reply)
            if normalization:
                report['diagnostics'].append(dict(normalization, episode=n, request_id=getattr(repair, 'request_id', None)))
            proposals = fixed.get('episodes')
            if (not isinstance(proposals, list) or len(proposals) != 1 or not isinstance(proposals[0], dict)
                    or proposals[0].get('episode') != n or not isinstance(proposals[0].get('delta'), dict)):
                raise ValueError('Неверная запись исправленного эпизода')
            fixed_delta = episode_delta(proposals[0], report['diagnostics'])
            if promoted_ids:
                fixed_delta = remap_references(fixed_delta, promoted_ids)
            pending['episode_fix'] = dict(number=n, delta=fixed_delta, receipt=resolver_receipt(repair))
            save_draft()
            return fixed_delta, repair

        messages = resolution_context(receipts[n])
        try:
            reuse_fix = (pending.get('episode_fix') or {}).get('number') == n
            can_repair = (not pending.get('repair_used') and report['llm_calls'] < request.max_llm_calls
                          and pending.get('repair_pending', n) == n)
            output = resolve_episode(resolve, delta, messages, wishes, result['world_state'], report, n,
                                     repair_episode if reuse_fix or can_repair else None)
        except BackgroundGenerationError as exc:
            exc.calls = report['llm_calls']
            raise
        if output is None:
            return None
        revised, changes, part = output
        rejected = [r for r in part['unresolved'] if r['reason'] != 'no_outcome']
        report['diagnostics'].extend(dict(w, episode=n) for w in part['diagnostics'])
        if rejected:
            report['unresolved'].append(dict(id=episode_id, reason=rejected[0]['reason']))
        report['episodes'].append(dict(number=n, minute=minute, actors=actors, depends_on=deps,
                                       events=[e['id'] for e in changes['events']], rejected=bool(rejected)))
        if rejected and not part['accepted'] and not part['interruption']:
            continue
        if proposed:
            for p in promotions:
                if isinstance(p, dict) and isinstance(p.get('id'),str) and p['id'] in proposed and isinstance(p.get('name'), str):
                    cid = identity('character', sorted(c.id for c in group), normalized(p['name']).casefold())
                    if cid in revised['world_state']['characters'] and p['id'] not in cast:
                        promoted_ids[p['id']] = cid
        result = revised
        # A newly accepted commitment or process can shorten this period. Later
        # episodes will be authored again against the world at that boundary.
        for boundary in temporal_boundaries(result['world_state']):
            deadline = boundary['due_minute']
            if (boundary['id'], deadline) not in initial_boundaries and minute < deadline < end:
                end = deadline
        for section, rows in changes.items():
            batch[section].extend(rows)
            if rows:
                history[section] = [*history.get(section, []), *rows]
        for section in ('accepted', 'quiet', 'decisions'):
            report[section].extend(part[section])
        # A world pause prevents a later date, but other already authored
        # episodes at this instant may still act, including resuming the clock.
        if part['interruption'] and part['interruption']['kind'] != 'time_stopped':
            report['interruption'] = part['interruption']
            end = part['actual_target']
            break
        if not rejected and part['accepted']:
            accepted.add(n)
    if not report['interruption'] and (result['world_state']['meta'].get('clocks') or {}).get('stopped'):
        end = result['world_state']['meta']['world_time']
        report['interruption'] = dict(kind='time_stopped', minute=end)
    if not report['interruption']:
        due = player_interruption(temporal_boundaries(result['world_state']), state['camera']['controlled_actor_id'],
                                  result['world_state']['meta']['world_time'], config['_extraction_contract'])
        if due and due['minute'] <= end:
            end = due['minute']
            report['interruption'] = due
        elif end == projection.actual_target:
            report['interruption'] = projection.interruption
    if episodes and not (report['accepted'] or report['quiet'] or report['interruption']):
        report['stop_reason'] = 'story_review'
        report['review_reason'] = 'unconfirmed_episodes'
        end = result['world_state']['meta']['world_time']
    advance_clock(result, end, batch, age_portraits=True)
    report['actual_target'] = end
    return result, batch, report
