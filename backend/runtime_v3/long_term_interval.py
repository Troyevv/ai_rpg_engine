"""Author an elapsed interval, then resolve dated episodes against its evolving branch."""
from copy import deepcopy
from dataclasses import replace
import json

from backend.runtime_v3 import advance_wishes
from backend.runtime_v3.calendar import current_time, ordinal, profile_of
from backend.runtime_v3.camera import observe
from backend.runtime_v3.commitments import clock_barrier, temporal_boundaries
from backend.runtime_v3.context import build_context
from backend.runtime_v3.long_term import Candidate, _run_period, advance_clock, player_interruption
from backend.runtime_v3.models import WorldHistoryV3, identity
from backend.runtime_v3.simulation import BackgroundGenerationError, optional_generate
from backend.runtime_v3.structured_payload import object_payload
from backend.services.token_budget import MARGIN, interval_extraction_output, extraction_reserve, interval_output, interval_visible, preflight_downstream
from context_builder import estimate


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


AUTHOR = """Ты ведущий длительного перехода. Весь отрезок времени проживают люди с разными целями и знаниями.
Используй даты от start до end включительно. Исходная сцена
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
по времени: [{actor_ids:[ID], text:"что произошло и почему",
depends_on:[номера предшествующих эпизодов начиная с 1]}]. Добавь дату каждого эпизода в указанном ниже формате.
У каждой записи своя законченная проза. Оставь quiet_reason с содержательной причиной,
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


def extraction_envelope(messages, *, roles=None, input_limit=None):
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
    if roles:
        # A change in the episode and an already existing occupation are
        # different questions for Extraction. Both use the same domain owner.
        original = msg['content']
        fields = dict(phase=dict(enum=['started','ongoing']),
                      actor_id=dict(type='string'), kind=dict(type='string'),
                      title=dict(type='string'), evidence=dict(type='string'),
                      perceived_by=dict(type='array', items=dict(type='string')))
        result = dict(source_actor_id=dict(type=['string','null'], description='Кто говорит. При наблюдении опусти.'),
                      perceived_by=dict(fields['perceived_by'], description='Кто услышал эту реплику или сам видел событие.'),
                      learned=dict(type='string', description='Что теперь знает слушатель или очевидец.'),
                      assertion=dict(enum=['observation','testimony','rumor']),
                      agreed_by=fields['perceived_by'], agreement_id=dict(type='string'),
                      scheduled_for=fields['perceived_by'], starts_on=dict(type='string'), ends_on=dict(type='string'),
                      continues_after_period=dict(type='boolean'),
                      repeats_when=dict(type=['string','null']))
        # A single ordinal binds outcomes, careers and actions. Flat answers
        # from prior builds are still decoded by the same domain compilers.
        entry['properties'] = dict(episode=entry['properties']['episode'],
            results=dict(type='array', items=dict(type='object', properties=result)),
            observed_roles=dict(type='array', items=dict(type='object', properties=fields)),
            depends_on=entry['properties']['depends_on'], delta=delta)
        # Show a single place for ordinary new propositions. Prior facts
        # and ordered relays still use step IDs. The decoder also accepts the
        # full scene contract from older replies and in-progress intervals.
        options = delta['properties'].get('scene_steps', {}).get('items', {}).get('oneOf', [])
        for option in options:
            step = option.get('properties', {})
            if step.get('kind', {}).get('const') != 'information':
                continue
            claim = step['claims']['items']
            claim['properties'].pop('fact', None)
            claim['properties'].pop('text', None)
            claim['properties']['fact_id'] = dict(type='string', minLength=1)
            claim.pop('oneOf', None)
            claim['required'] = ['fact_id','perceived_by']
        msg['content'] = 'JSON Schema\n' + encode(schema)
        # Keep the optional projection within this request's input budget.
        # Do not replace the message list object: it carries resolver metadata.
        help_text = (
            'В episodes запиши каждый номер один раз. Внутри той же записи укажи результаты '
            'в results, занятия в observed_roles и действия в delta. Пустые списки можно опустить. '
            'Для разговора запиши по порядку, кто кому что сообщил. Для ответа поменяй направление. '
            'Пример. А передал Б конверт от В. Б прочёл письмо о встрече в порту в пятницу. '
            'Б назвал А день, о порте промолчал. А обещал дать ответ завтра.\n'
            '{"episode":1,"results":['
            '{"perceived_by":["А","Б"],"learned":"А передал Б конверт от В."},'
            '{"source_actor_id":"В","perceived_by":["Б"],"learned":"Встреча в пятницу в порту."},'
            '{"source_actor_id":"Б","perceived_by":["А"],"learned":"Встреча в пятницу."},'
            '{"source_actor_id":"А","perceived_by":["Б"],"learned":"А ответит насчёт встречи завтра."}],"delta":{}}\n'
            'Для слуха добавь assertion=rumor. Передачу уже существующего fact_id запиши один раз через information в delta. '
            'Важные действия, перемещения и изменения состояния укажи в delta. '
            'Итог дела из threads передай в thread_changes с id, status, state и evidence. '
            'Для просьбы или заявления, ожидающего ответа, достаточно текста в results. '
            'Новые утверждённые даты целых дней (отпуск, поездка) запиши в results в эпизоде согласования. '
            'Пример {"learned":"Начальник утвердил отпуск Нины с 3 по 9 июня.",'
            '"perceived_by":["Нина"],"scheduled_for":["Нина"],"starts_on":"2030-06-03","ends_on":"2030-06-09"}. '
            'В scheduled_for укажи тех, чей календарь меняется. Например, в отпуск уходит только Нина. '
            'Runtime сам создаст запись календаря. Если поездка или встреча уже завершилась в этих же '
            'эпизодах, сохрани её итог в results, добавь к договорённости continues_after_period=false. '
            'В scheduled_event_changes оставь уточнения существующих записей и встречи с указанным временем. '
            'Сверь графики с scheduled_events. Для подтверждения прежнего графика укажи agreement_id. '
            'Его перенос или завершение запиши в scheduled_event_changes по прежнему id. '
            'Для нового регулярного графика добавь к соответствующему результату repeats_when с условием '
            'повторения и agreed_by с участниками договора. Если его уже заменили или срок истёк, '
            'добавь continues_after_period=false. Слушатель не обязательно сторона договора. '
            'В observed_roles укажи впервые показанную работу или учёбу, если её ещё нет в roles. '
            'Для первой смены или начала учёбы phase=started, для уже действующего занятия phase=ongoing. '
            'Для предложения достаточно results. Завершение и замену передай в delta.role_changes. '
            'Если действующих ролей несколько, в replaces укажи id заменяемой должности. ')
        short = ('Внутри каждого эпизода разбей results по источникам и получателям. '
                 'Для утверждённых будущих дат укажи starts_on, ends_on и scheduled_for. '
                 'Укажи learned и perceived_by. В observed_roles укажи занятия с phase started или ongoing. '
                 'Изменения состояния запиши в delta. ')
        system = next((m for m in messages if m.get('role') == 'system'), None)
        base = list(messages)
        if system:
            base[base.index(system)] = dict(system, content=system['content'] + (
                '\nВ каждом эпизоде укажи изменения мира в delta и новые знания в results. '
                'Один результат — одна короткая фраза '
                '(ориентир 8–15 слов) с одной аудиторией и одним источником. '
                'Отделяй содержание документов от их доставки, личный разговор от последующего пересказа, '
                'реплику от ответа. В learned сформулируй новое знание с точки зрения получателя perceived_by. '
                'Оставь невысказанные мысли и тему умолчания в прозе. Слушатель помнит услышанную часть. '
                'В разговоре запиши обе стороны обмена, включая ответ, отказ или отложенное решение. '
                'Из results Runtime уже создаёт facts и information. В delta оставь другие последствия.'))
        for instructions in (help_text, short):
            tip = ('Разговор в results запиши по репликам. source_actor_id говорит, '
                   'perceived_by слушает, learned содержит только переданное сообщение. '
                   'Будущие согласованные даты передавай один раз через starts_on, ends_on и scheduled_for в results. '
                   'Если в эпизоде что-то сделали, сохрани и само действие в delta. '
                   'Для значимого поступка без отдельной механики достаточно occurrence в scene_steps. '
                   'Например, решение обсудили, затем документ подписали. В results запиши известные условия, '
                   'в delta сохрани подписание. Для смены держателя важной вещи используй possession_deltas. '
                   'Кто что узнал и что изменилось в мире — разные последствия. '
                   'Когда меняется поведение, интерес, привычка или самостоятельность, запиши в delta.development_evidence '
                   'значимый личный опыт, в том числе у детей. Укажи actor_id, meaning и короткую устойчивую тему theme. '
                   'Для той же линии развития повторяй theme из прежнего опыта. Когда черта стала устойчивой, '
                   'покажи в develops, как она проявляется и в других ситуациях. Например, '
                   '"develops":{"field":"habits","text":"Сначала пробует сам, потом просит о помощи"}. '
                   'Привязку к эпизодам выполнит Runtime.'
                   if instructions == help_text else 'В results запиши знания, в delta действия и изменения мира.')
            note = dict(role='user', content=instructions + 'Действующие занятия к началу периода\n'
                        + encode(roles) + '\n' + tip)
            if estimate([*base, note]) <= input_limit:
                messages[:] = [*base, note]
                break
        else:
            msg['content'] = original
    return messages


def episode_records(part, field, diagnostics):
    """Read both embedded observations and legacy top-level, numbered rows."""
    for entry in part['episodes']:
        if not isinstance(entry, dict) or field not in entry:
            continue
        rows = entry[field]
        if not isinstance(rows, list):
            diagnostics.append(dict(section=field, episode=entry.get('episode'), code='invalid_episode_records'))
            continue
        for row in rows:
            if isinstance(row, dict):
                yield dict(row, episode=entry.get('episode'))
            else:
                diagnostics.append(dict(section=field, episode=entry.get('episode'), code='invalid_episode_record'))
    legacy = part.get(field, [])
    if isinstance(legacy, list):
        yield from legacy
    else:
        diagnostics.append(dict(section=field, code='invalid_role_observations'
                                if field == 'observed_roles' else 'invalid_results'))


def episode_results(part, diagnostics):
    """Keep each perception with the dated delta in its own Extraction batch."""
    local = {e['episode'] for e in part['episodes'] if isinstance(e, dict) and type(e.get('episode')) is int}
    results = {}
    for field in ('results', 'standing_agreements'):
        for i, row in enumerate(episode_records(part, field, diagnostics)):
            n = row.get('episode') if isinstance(row, dict) else None
            if type(n) is not int or n not in local:
                diagnostics.append(dict(section=field, index=i, code='unknown_result_episode'))
                continue
            if field == 'standing_agreements':
                row = dict(text=row.get('text'), repeats_when=row.get('repeats_when'), perceived_by=row.get('agreed_by'),
                           agreed_by=row.get('agreed_by'),
                           continues_after_period=row.get('continues_after_period', True))
            # Recorded and in-flight periods can still return a single flat result.
            claims = row.get('claims', [row])
            if not isinstance(claims, list):
                diagnostics.append(dict(section=field, index=i, episode=n, code='invalid_results'))
                claims = [row] if 'text' in row or 'learned' in row else []
            for claim in claims:
                if not isinstance(claim, dict):
                    diagnostics.append(dict(section=field, index=i, episode=n, code='invalid_result'))
                    continue
                if 'learned' in claim:
                    claim = dict(claim, text=claim['learned'])
                results.setdefault(n, []).append({key:claim[key] for key in (
                    'text','assertion','perceived_by','source_actor_id','agreed_by','agreement_id',
                    'repeats_when','continues_after_period','scheduled_for','starts_on','ends_on') if key in claim})
    for role in episode_records(part, 'observed_roles', []):
        if not isinstance(role, dict) or role.get('phase') != 'prospective':
            continue
        n = role.get('episode')
        if type(n) is int and n in local:
            # An offer has an audience, but no start date or active role.
            results.setdefault(n, []).append(dict(text=role.get('evidence'), perceived_by=role.get('perceived_by')))
    return results


def matching_schedule(plan, state, parties, cadence):
    """Match an explicitly proposed calendar change, never its prose."""
    if (not isinstance(plan, dict) or not isinstance(plan.get('id'), str)
            or plan.get('status', 'pending') != 'pending'
            or plan.get('assertion') not in ('agreed','rescheduled')):
        return False
    old = state['scheduled_events'].get(plan['id'], {})
    people = plan.get('character_ids', old.get('character_ids'))
    return (isinstance(people, list) and all(isinstance(cid, str) for cid in people)
            and set(people) == set(parties) and plan.get('condition') == cadence
            and not plan.get('temporal') and plan.get('due_minute') is None)


def bind_dated_result(delta, row, state, actors, diagnostics, number, index, explicit, bindings):
    """Use explicit approved dates, never an episode's date or the list of listeners."""
    from backend.runtime_v3.calendar import scheduled_window
    participants = row.get('scheduled_for')
    start, end = row.get('starts_on'), row.get('ends_on')
    if (not isinstance(start, str) or end is not None and not isinstance(end, str)
            or not isinstance(participants, list) or not participants
            or not all(isinstance(cid,str) and cid in actors for cid in participants)):
        diagnostics.append(dict(section='results', episode=number, index=index, code='invalid_agreement'))
        return
    parties = sorted(set(participants))
    text = row['text']
    plan = dict(assertion='agreed', description=text, character_ids=parties,
                temporal=dict(date=start), evidence=text)
    if end:
        plan['end_temporal'] = dict(date=end)
    window = scheduled_window(state, dict(plan, time_semantics='explicit'))
    first, last = window['start_minute'], window['end_minute']
    if first is None or last is None or last < first or last < state['meta']['world_time']:
        diagnostics.append(dict(section='results', episode=number, index=index, code='result_date_not_scheduled'))
        return
    changes = delta.get('scheduled_event_changes', [])
    if not isinstance(changes, list):
        return
    def date_only(value):
        if not isinstance(value, dict):
            return value
        return {key:v for key,v in value.items() if v is not None}

    plan['id'] = identity('interval-agreement', parties, text, start, end, state['meta']['turn_id'])
    matches = []
    for existing in [*changes, *state['scheduled_events'].values()]:
        if not isinstance(existing, dict) or not isinstance(existing.get('id'), str):
            continue
        prior = state['scheduled_events'].get(existing['id'], {})
        ids = existing.get('character_ids', prior.get('character_ids'))
        if (isinstance(ids,list) and all(isinstance(cid,str) for cid in ids)
                and sorted(ids) == parties and date_only(existing.get('temporal')) == plan['temporal']
                and date_only(existing.get('end_temporal')) == plan.get('end_temporal')):
            if existing.get('description') == text or existing.get('evidence') == text:
                return
            # Only a one-to-one calendar change from this same episode can
            # supply the ID. Never coalesce independent results by date.
            if (existing['id'] in explicit and existing.get('assertion') == 'agreed'
                    and existing.get('status', 'pending') == 'pending'
                    and not existing.get('condition') and existing.get('due_minute') is None):
                matches.append(existing['id'])
    if len(matches) == 1 and matches[0] not in bindings.values():
        if plan['id'] != matches[0]:
            bindings[plan['id']] = matches[0]
        return
    if bindings.get(plan['id']) in matches:
        return
    delta['scheduled_event_changes'] = [*changes, plan]


def bind_results(delta, rows, number, state, diagnostics):
    """Compile explicit audiences through the normal private Fact and Knowledge path."""
    from backend.runtime_v3.scene_steps import MAX_SCENE_STEPS
    steps = delta.get('scene_steps', [])
    if not rows or not isinstance(steps, list):
        return {}
    bindings = {}
    plans = delta.get('scheduled_event_changes')
    explicit = {p['id'] for p in plans if isinstance(p, dict) and isinstance(p.get('id'), str)
                and p['id'] not in state['scheduled_events']} if isinstance(plans, list) else set()
    actors = set(state['characters'])
    if isinstance(delta.get('promotions'), list):
        actors.update(v['id'] for v in delta['promotions'] if isinstance(v, dict) and isinstance(v.get('id'), str))
    steps = list(steps)
    for index, row in enumerate(rows):
        text = row.get('text')
        source = row.get('source_actor_id')
        parties = row.get('agreed_by')
        recipients = row.get('perceived_by', parties)
        assertion = row.get('assertion', 'testimony' if source else 'observation')
        if (not isinstance(text, str) or not text.strip() or not isinstance(recipients, list)
                or assertion not in ('observation','testimony','rumor')
                or source is not None and (not isinstance(source, str) or source not in actors)):
            diagnostics.append(dict(section='results', episode=number, index=index, code='invalid_result'))
            continue
        heard = list(dict.fromkeys(cid for cid in recipients if isinstance(cid, str) and cid in actors))
        if not heard or len(heard) != len(recipients):
            diagnostics.append(dict(section='results', episode=number, index=index, code='result_recipients_trimmed'))
        if not heard:
            continue
        cadence = row.get('repeats_when')
        if ((row.get('starts_on') or row.get('ends_on')) and not cadence
                and not row.get('agreement_id') and row.get('continues_after_period') is not False):
            bind_dated_result(delta, row, state, actors, diagnostics, number, index, explicit, bindings)
        if isinstance(cadence, str) and cadence.strip():
            plans = delta.get('scheduled_event_changes', [])
            if row.get('agreement_id') is not None:
                # Confirmation adds a memory, never a second calendar entry.
                ref = row['agreement_id']
                existing = state['scheduled_events'].get(ref) if isinstance(ref,str) else None
                if not existing or existing['status'] != 'pending':
                    diagnostics.append(dict(section='results', episode=number, index=index,
                                            code='agreement_reference_unresolved'))
                text = f'{text} ({cadence})'
            elif row.get('continues_after_period') is False:
                # The arrangement mattered at the time. It is not a future obligation.
                text = f'{text} ({cadence})'
            elif (not isinstance(plans, list) or not isinstance(parties, list) or not parties
                  or not all(isinstance(cid, str) and cid in actors for cid in parties)):
                diagnostics.append(dict(section='results', episode=number, index=index, code='invalid_agreement'))
            else:
                # Only a stated recurrence creates an ongoing commitment.
                # Its precise terms also belong in the participants' memory.
                parties = list(dict.fromkeys(parties))
                pid = identity('interval-agreement', sorted(parties), text, cadence, state['meta']['turn_id'])
                # The typed change owns the matching schedule. A later saved
                # batch may still name the ID an older compiler gave its echo.
                matches = [p['id'] for p in plans if matching_schedule(p, state, parties, cadence)]
                if len(matches) == 1 and pid != matches[0] and pid not in state['scheduled_events']:
                    bindings[pid] = matches[0]
                if not matches and not any(p['id'] == pid or
                        (p['status']=='pending' and p['description']==text and p.get('condition')==cadence
                         and set(p['character_ids'])==set(parties)) for p in state['scheduled_events'].values()):
                    delta['scheduled_event_changes'] = [*plans, dict(id=pid, assertion='agreed',
                        character_ids=parties, description=text, condition=cadence, evidence=text)]
                text = f'{text} ({cadence})'
        claim = dict(fact=dict(text=text), assertion=assertion, perceived_by=heard)
        if any(isinstance(s, dict) and s.get('kind') == 'information' and s.get('source_actor_id') == source
               and isinstance(s.get('claims'), list) and claim in s['claims'] for s in steps):
            continue
        if len(steps) >= MAX_SCENE_STEPS:
            diagnostics.append(dict(section='results', episode=number, index=index, code='result_step_limit'))
            continue
        steps.append(dict(kind='information', text=text, source_actor_id=source, claims=[claim],
                          medium='observation' if assertion == 'observation' else 'testimony'))
    delta['scene_steps'] = steps
    return bindings


def bind_observed_roles(part, indexed, state, diagnostics):
    """Compile observations into their own episodes without altering a saved draft."""
    observations = episode_records(part, 'observed_roles', diagnostics)
    local = {e['episode'] for e in part['episodes'] if isinstance(e, dict) and type(e.get('episode')) is int}
    for i, row in enumerate(observations):
        n = row.get('episode') if isinstance(row, dict) else None
        entry = indexed.get(n) if type(n) is int and n in local else None
        delta = (entry or {}).get('delta')
        if (not isinstance(delta, dict) or not isinstance(delta.get('role_changes', []), list)
                or not all(isinstance(row.get(k), str) and row[k].strip()
                           for k in ('actor_id', 'kind', 'title', 'evidence'))):
            diagnostics.append(dict(section='observed_roles', index=i, code='invalid_role_observation'))
            continue
        # Older drafts used a boolean for roles already in effect.
        phase = row.get('phase', 'started' if row.get('started_here') is True else 'ongoing')
        if phase == 'prospective':
            continue
        if phase not in ('started', 'ongoing'):
            diagnostics.append(dict(section='observed_roles', index=i, code='invalid_role_observation'))
            continue
        changes = delta.get('role_changes', [])
        previous = (other['delta']['role_changes'] for j, other in indexed.items() if j <= n and other
                    and isinstance(other.get('delta'), dict)
                    and isinstance(other['delta'].get('role_changes'), list))
        if any(isinstance(role, dict) and role.get('status', 'active') == 'active'
               and all(role.get(k) == row[k] for k in ('actor_id', 'kind', 'title'))
               for group in (state['roles'].values(), *previous) for role in group):
            continue
        observation = {k:row[k] for k in ('actor_id','kind','title','evidence','perceived_by') if k in row}
        observation['already_active'] = phase == 'ongoing'
        indexed[n] = dict(entry, delta=dict(delta, role_changes=[*changes, observation]))


def episode_observations(wire):
    """Unwrap observations returned one level too deep, keeping the recorded reply."""
    episodes = wire.get('episodes')
    if not isinstance(episodes, list):
        return wire
    result = []
    for row in episodes:
        if isinstance(row, dict) and isinstance(row.get('delta'), dict):
            for key in ('observed_roles', 'results', 'standing_agreements', 'depends_on'):
                values = row['delta'].get(key)
                if isinstance(values, list) and isinstance(row.get(key, []), list):
                    delta = dict(row['delta'])
                    delta.pop(key)
                    merged = list(row.get(key, []))
                    merged.extend(value for value in values if value not in merged)
                    row = dict(row, delta=delta, **{key:merged})
        result.append(row)
    return dict(wire, episodes=result)


def extraction_payload(reply, *, version=10):
    """Recover lossless wire mistakes without repeating a whole period."""
    duplicates = [] if version >= 11 else None
    split = [] if version >= 11 else None
    try:
        wire, _ = object_payload(reply, identical_keys=duplicates, split_scenes=split)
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
    if split:
        return wire, dict(code='split_episode_scene', fields=list(dict.fromkeys(split + duplicates)))
    if duplicates:
        return wire, dict(code='identical_extraction_fields', fields=list(dict.fromkeys(duplicates)))
    return wire, None


def episode_offset(episode):
    day, offset = episode.get('day'), episode.get('offset_minutes')
    if type(day) is int:
        if offset is None:
            return day * 1440
        if type(offset) is int and 0 <= offset < 1440:
            return day * 1440 + offset
        if type(offset) is int and offset // 1440 != day:
            raise ValueError('conflicting_episode_date')
    return offset


def dated_offset(episode, state, start, end, version):
    """Translate a civil date and wall clock once, for both Extraction and execution."""
    stamp = episode.get('date')
    if version < 11 or stamp is None or not current_time(state, start)['date']:
        return episode_offset(episode)
    profile = profile_of(state)
    try:
        days = ordinal(stamp, profile) - ordinal(current_time(state, start)['date'], profile)
    except ValueError:
        raise ValueError('invalid_episode_date') from None
    midnight = start // 1440 * 1440 + days * 1440
    clock = episode.get('time')
    if clock is None:
        # A date alone needs a position on that day, not an asserted clock.
        minute = midnight + start % 1440
        if midnight <= end < minute:
            minute = end
    else:
        if isinstance(clock, str) and len(clock) == 4 and clock[1] == ':':
            clock = '0' + clock
        if (not isinstance(clock, str) or len(clock) != 5 or clock[2] != ':'
                or not clock.isascii() or not (clock[:2]+clock[3:]).isdigit()
                or int(clock[:2]) >= 24 or int(clock[3:]) >= 60):
            raise ValueError('invalid_episode_time')
        minute = midnight + int(clock[:2])*60 + int(clock[3:])
    return minute - start


def repeated_day_references(episodes, dependencies):
    """Some batches consistently use day numbers in both dependency lists."""
    earlier = {}
    matches = {}
    for n, ep in enumerate(episodes, 1):
        if not isinstance(ep, dict):
            continue
        authored, extracted = ep.get('depends_on'), dependencies.get(n)
        if isinstance(authored, list) and isinstance(extracted, list):
            for ref in authored:
                # Only impossible ordinals can be recovered. An index of an
                # earlier episode stays an index even if that episode failed.
                if (type(ref) is int and ref >= n and earlier.get(ref)
                        and any(type(i) is int and i == ref for i in extracted)):
                    matches[n, ref] = earlier[ref]
        day = ep.get('day')
        if type(day) is int:
            earlier[day] = n if day not in earlier else None
    return matches if len(set(matches.values())) >= 2 else {}


def reconcile_episode_dependencies(episodes, number, author, extracted, diagnostics, *, day_refs=None):
    """Disambiguate a day by a confirmed ordinal or a repeated batch convention."""
    refs = []
    for own, other in ((author, extracted), (extracted, author)):
        for ref in own:
            if type(ref) is int and ref >= number:
                # Never reinterpret a valid ordinal, including a rejected one.
                matches = [i for i, ep in enumerate(episodes[:number-1], 1)
                           if isinstance(ep, dict) and type(ep.get('day')) is int and ep['day'] == ref]
                if len(matches) == 1 and ((number, ref) in (day_refs or {})
                                          or any(type(i) is int and i == matches[0] for i in other)):
                    diagnostics.append(dict(episode=number, code='episode_day_reference_normalized',
                                            day=ref, predecessor=matches[0]))
                    ref = matches[0]
            refs.append(ref)
    return refs


def resolve_relative_dates(episodes, state):
    """Resolve an author's civil-day intervals once for Extraction and Resolver."""
    from backend.runtime_v3.calendar import from_ordinal
    profile = profile_of(state)
    resolved = []
    for episode in episodes:
        if isinstance(episode, dict) and 'date' not in episode and 'day' not in episode and 'offset_minutes' not in episode:
            ref, days = episode.get('after_episode'), episode.get('after_days')
            if (type(ref) is int and 1 <= ref <= len(resolved) and type(days) is int and days >= 0
                    and isinstance(resolved[ref-1], dict)):
                try:
                    date = from_ordinal(ordinal(resolved[ref-1].get('date'), profile) + days, profile)
                except (ValueError, OverflowError):
                    pass  # Keep the original undated record for local diagnostics.
                else:
                    episode = dict(episode, date=date)
        resolved.append(episode)
    return resolved


def episode_source(episode, number, state, start, end, version):
    row = dict(episode=number, text=episode.get('text'), day=episode.get('day'),
               offset_minutes=episode.get('offset_minutes'), actor_ids=episode.get('actor_ids', []),
               depends_on=episode.get('depends_on', []))
    if version >= 11:
        try:
            offset = dated_offset(episode, state, start, end, version)
        except ValueError:
            return row  # Diagnose this episode independently at resolution.
        if type(offset) is int and 0 <= offset <= end-start:
            stamp = current_time(state, start+offset)
            row['episode_date'] = stamp['date'] or dict(world_day=stamp['day'])
            if stamp['date']:
                from backend.runtime_v3.calendar import RU_WEEKDAY_NAMES
                row['episode_weekday'] = (profile_of(state).get('weekday_names') or RU_WEEKDAY_NAMES)[stamp['weekday']]
            if episode.get('time') is not None or episode.get('offset_minutes') is not None:
                row['episode_time'] = stamp['time']
    return row


def bind_custody_sources(delta, state, number, diagnostics):
    """A first placement with explicit evidence can supply its own occurrence."""
    items = delta.get('possession_deltas')
    steps = delta.get('scene_steps', [])
    if not isinstance(items, list) or not isinstance(steps, list):
        return
    ids = {s['id'] for s in steps if isinstance(s, dict) and isinstance(s.get('id'), str)}
    for index, row in enumerate(items):
        if not isinstance(row, dict) or row.get('operation') not in ('introduce','transfer'):
            continue
        placement, evidence = row.get('updates'), row.get('evidence')
        item, source = row.get('item_id'), row.get('source_event_id')
        if (not isinstance(item, str) or not isinstance(placement, dict) or placement.get('owner_id')
                or row.get('fact_id') or source is not None and not isinstance(source, str)):
            continue
        holder = placement.get('holder_id')
        if not isinstance(holder, str) or holder not in state['characters']:
            continue
        if row['operation'] == 'transfer':
            previous = state['possessions'].get(item, {}).get('holder_id')
            if not previous or previous == holder or not source or source in ids:
                continue
            matches = [i for i, step in enumerate(steps) if isinstance(step, dict)
                       and step.get('kind') == 'occurrence' and not step.get('id')
                       and step.get('actor_ids') in ([previous, holder], [holder, previous])]
            if len(matches) == 1:
                delta['scene_steps'] = list(delta['scene_steps'])
                delta['scene_steps'][matches[0]] = dict(steps[matches[0]], id=source)
                ids.add(source)
                diagnostics.append(dict(section='possession_deltas', index=index, episode=number,
                                        code='episode_transfer_source_bound', entity=source))
            continue
        if (item in state['possessions'] or not isinstance(evidence, str) or not evidence.strip()
                or row.get('decision_actor_id') not in (None, holder)):
            continue
        if source in ids and not any(
                isinstance(s, dict) and s.get('id') == source and s.get('kind') == 'information'
                and isinstance(s.get('target_ids'), list) and holder in s['target_ids'] for s in steps):
            continue
        # This records only where the item is. The audience of the episode
        # and recipients of other messages do not become witnesses.
        sid = identity('custody', number, index, item)
        if sid in ids:
            continue
        if delta['possession_deltas'] is items:
            delta['possession_deltas'] = list(items)
            delta['scene_steps'] = list(delta.get('scene_steps', []))
        # A voluntary sole custodian knows their own placement. Project the
        # placement alone, since the evidence can mention other people's acts.
        voluntary = row.get('transition') == 'voluntary'
        name = state['characters'][holder].get('display_name') or holder
        text = f'{name} держит у себя предмет «{row["name"]}».' if row.get('name') else evidence
        delta['scene_steps'].append(dict(id=sid, kind='occurrence', actor_ids=[holder],
                                         witnesses=[holder] if voluntary else [], text=text, evidence=evidence))
        delta['possession_deltas'][index] = dict(row, source_event_id=sid)
        if source:
            diagnostics.append(dict(section='possession_deltas', index=index, episode=number,
                                    code='episode_custody_source_bound', previous=source, entity=sid))


def episode_delta(entry, diagnostics, *, version=10, state=None, item_revisions=None, episode_time=None,
                  agreement_ids=None):
    """Adapt an episode to the regular Resolver without changing its authority or timestamp."""
    delta = dict(entry['delta'])
    if 'hero_agency' in entry:
        if 'hero_agency' in delta and delta['hero_agency'] != entry['hero_agency']:
            raise ValueError('conflicting_episode_agency')
        delta['hero_agency'] = entry['hero_agency']
    scene = delta.get('scene')
    if version >= 11:
        # A recurring, undated arrangement has no calendar day to refine.
        # Extraction can echo the clock of the discussion into every change.
        plans = delta.get('scheduled_event_changes')
        if agreement_ids and isinstance(plans, list):
            plans = list(plans)
            for index, plan in enumerate(plans):
                if not isinstance(plan, dict) or not isinstance(plan.get('id'), str):
                    continue
                old_id = plan['id']
                if old_id in agreement_ids and old_id not in state['scheduled_events']:
                    plans[index] = dict(plan, id=agreement_ids[old_id])
                    diagnostics.append(dict(episode=entry['episode'], code='episode_agreement_bound',
                                            previous=old_id, entity=agreement_ids[old_id]))
            delta['scheduled_event_changes'] = plans
        if episode_time and isinstance(plans, list):
            for index, plan in enumerate(plans):
                if (not isinstance(plan, dict) or plan.get('assertion') != 'rescheduled'
                        or not isinstance(plan.get('id'), str) or not plan.get('condition')
                        or plan.get('temporal') != dict(time=episode_time)):
                    continue
                old = (state or {}).get('scheduled_events', {}).get(plan['id'])
                if (old and old.get('commitment') and old.get('time_semantics')=='explicit'
                        and not old.get('temporal') and old.get('due_minute') is None):
                    if delta['scheduled_event_changes'] is plans:
                        delta['scheduled_event_changes'] = list(plans)
                    delta['scheduled_event_changes'][index] = {k:v for k,v in plan.items() if k != 'temporal'}
                    diagnostics.append(dict(episode=entry['episode'], code='episode_clock_echo', index=index))
        if state is not None:
            bind_custody_sources(delta, state, entry['episode'], diagnostics)
        items = delta.get('possession_deltas')
        if item_revisions and isinstance(items, list):
            for index, row in enumerate(items):
                if not isinstance(row, dict) or not isinstance(row.get('item_id'), str):
                    continue
                pid = row['item_id']
                actual = (state or {}).get('possessions', {}).get(pid, {}).get('revision')
                if (pid in item_revisions and type(row.get('expected_revision')) is int
                        and row['expected_revision'] in item_revisions[pid] and actual is not None
                        and actual != row['expected_revision']):
                    if delta['possession_deltas'] is items:
                        delta['possession_deltas'] = list(items)
                    delta['possession_deltas'][index] = dict(row, expected_revision=actual)
                    diagnostics.append(dict(episode=entry['episode'], code='episode_item_revision_bound',
                                            item_id=pid, requested=row['expected_revision'], actual=actual))
        ending = scene.get('ending') if isinstance(scene, dict) else None
        if 'scene_remote_interactions' in delta and delta['scene_remote_interactions'] is None:
            del delta['scene_remote_interactions']
            diagnostics.append(dict(episode=entry['episode'], code='empty_remote_annotations'))
        if (isinstance(scene, dict) and 'remote_interactions' not in scene
                and isinstance(delta.get('scene_remote_interactions'), list)):
            delta['scene'] = scene = dict(scene, remote_interactions=delta.pop('scene_remote_interactions'))
            diagnostics.append(dict(episode=entry['episode'], code='episode_remote_annotations_normalized'))
        if (isinstance(ending, dict) and ending.get('location_id') is None
                and set(ending) <= {'location_id','present_ids'} and isinstance(ending.get('present_ids', []), list)):
            # A cast without an endpoint carries no position. Keep the dated
            # scene and its operations without moving anyone to the camera.
            delta['scene'] = scene = {k:v for k,v in scene.items() if k != 'ending'}
            diagnostics.append(dict(episode=entry['episode'], code='empty_episode_ending',
                                    actor_ids=ending.get('present_ids', [])))
    duration = scene.get('elapsed_minutes') if isinstance(scene, dict) else None
    if type(duration) is int and 0 < duration <= 10080:
        # The author already dated this endpoint. A duration estimate cannot advance it twice.
        delta['scene'] = dict(scene, elapsed_minutes=0)
        diagnostics.append(dict(episode=entry['episode'], code='episode_duration_ignored', minutes=duration))
    return delta


def separate_personal_reactions(delta, actors, number, diagnostics):
    """A person's own behaviour can follow a call between two other people.

    Compile that behaviour as its own experience. Keep the call's audience
    intact and leave unresolved IDs and milestone references to the Resolver.
    """
    rows = delta.get('development_evidence')
    if not isinstance(rows, list) or not isinstance(delta.get('scene_steps'), list):
        return
    for i, row in enumerate(rows):
        if not (isinstance(row, dict) and row.get('kind') == 'behavior'
                and row.get('actor_id') in actors and row.get('perceived_by') == [row['actor_id']]
                and row.get('source_kind', 'event') == 'event' and isinstance(row.get('source_event_id'), str)):
            continue
        sources = [s for s in delta['scene_steps'] if isinstance(s, dict) and s.get('id') == row['source_event_id']]
        if len(sources) != 1:
            continue
        source = sources[0]
        if (source.get('kind') == 'interaction' and source.get('channel') == 'call'
                and source.get('outcome') == 'completed' and isinstance(source.get('target_ids'), list)
                and row['actor_id'] != source.get('actor_id') and row['actor_id'] not in source['target_ids']
                and not source.get('witnesses')):
            if delta['development_evidence'] is rows:
                delta['development_evidence'] = list(rows)
            delta['development_evidence'][i] = {k:v for k,v in row.items() if k != 'source_event_id'}
            diagnostics.append(dict(episode=number, code='separate_personal_reaction',
                                    actor_id=row['actor_id'], source_event_id=source['id']))


def episode_participants(delta, world):
    """Explicit principals even for changes which compile their own events."""
    for section, fields in (
            ('development_evidence', ('actor_id',)), ('role_changes', ('actor_id',)),
            ('condition_changes', ('actor_id',)), ('residence_changes', ('actor_id',)),
            ('life_changes', ('id',)), ('social_relation_changes', ('source_id','target_id')),
            ('reproductive_events', ('gestational_actor_id','impregnating_actor_id')),
            ('births', ()), ('scene_steps', ())):
        rows = delta.get(section)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in fields:
                yield row.get(key)
            if section == 'births' and isinstance(row.get('pregnancy_id'), str):
                yield world['pregnancies'].get(row['pregnancy_id'], {}).get('gestational_actor_id')
            if section == 'scene_steps':
                if row.get('kind') in ('occurrence','movement') and isinstance(row.get('actor_ids'), list):
                    yield from row['actor_ids']
                elif row.get('kind') == 'interaction':
                    yield row.get('actor_id')
                elif row.get('kind') == 'information':
                    yield row.get('source_actor_id')


def episode_recipient(delta, actor):
    """Include explicit observers even if the author listed only the principals."""
    def receives(row):
        return (isinstance(row, dict) and isinstance(row.get('perceived_by'), list)
                and actor in row['perceived_by'])

    for key in ('condition_changes', 'life_changes', 'social_relation_changes', 'role_changes',
                'residence_changes', 'thread_changes', 'development_evidence', 'births'):
        if isinstance(delta.get(key), list) and any(map(receives, delta[key])):
            return True
    steps = delta.get('scene_steps')
    return isinstance(steps, list) and any(
        isinstance(step, dict) and step.get('kind') == 'information'
        and isinstance(step.get('claims'), list) and any(map(receives, step['claims']))
        for step in steps)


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

            if (not revision[2]['accepted'] and not revision[2]['interruption']
                    and not revision[2]['unresolved']):
                report['diagnostics'].append(dict(episode=number, code='repair_without_outcome'))
            elif preserves_outcomes(before, outcomes(output), outcomes(revision)):
                output, trial, delta = revision, revised_wishes, fixed
            else:
                report['diagnostics'].append(dict(episode=number, code='repair_removed_accepted_change'))
    for wish, updated in zip(wishes, trial):
        wish.update(updated)
    return output, delta


def period_recall(focus_text, confirmed, threads, state, focus):
    """Include recent information in search without using another actor's private claims."""
    recent = []
    for row in confirmed:
        if row.get('text'):
            recent.append(row['text'])
        recent.extend(
            claim['text'] for claim in row.get('claims', [])
            if focus in claim['recipients'] and state['knowledge'].get(
                focus + ':' + claim['fact_id'], {}).get('status') in ('known', 'suspected'))
    latest = list(dict.fromkeys(reversed(recent)))[:2]
    return '\n'.join([focus_text, *reversed(latest),
                      *(t.get('state') or t['description'] for t in threads[:3])]).strip()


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
    window = dict(start=current_time(state, start), end=current_time(state, end), minutes=end-start,
                  max_day=(end-start)//1440, last_day_minutes=(end-start)%1440,
                  origin=current_time(state, interval_report['start']), target=current_time(state, interval_report['requested_target']))
    direction = (encode(window) + '\n' + projection.policy['period_direction'] + '\n' +
                 (authority.instructions(tracked=True) if authority else 'У героя нет делегированных полномочий.') +
                 advance_wishes.instructions(wishes, request.wish_mode, state, focus, history.get('events', []), interval=True))
    obligations = [dict(id=c.id, kind=c.kind, source_id=c.source_id, minute=c.minute)
                   for c in selected_group if c.kind in ('scheduled','birth')]
    if config['_extraction_contract'] >= 11:
        for obligation in obligations:
            if obligation['kind'] == 'birth':
                from backend.runtime_v3.reproduction import delivery_window_start
                process = state['pregnancies'][obligation['source_id']]
                first = delivery_window_start(state, process, obligation['minute'])
                obligation.update(when=current_time(state, obligation['minute'])['summary'],
                                  window_start=current_time(state, max(start, first))['summary'],
                                  gestational_actor_id=process['gestational_actor_id'],
                                  children=deepcopy(process['children']))
                direction += ('\nВ due у записи kind=birth указан срок родов when. Если роды состоялись '
                              'между window_start и when, датой рождения станет дата этого эпизода. '
                              'children — данные ведущего для этой сцены. Персонажи узнают пол и число '
                              'детей только через наблюдение или сообщение. Имена выбирает семья.')
                continue
            plan = state['scheduled_events'].get(obligation['source_id'])
            if obligation['kind'] == 'scheduled' and plan:
                obligation.update(description=plan['description'], character_ids=plan['character_ids'],
                                  when=current_time(state, obligation['minute'])['summary'])
    confirmed = interval_report.get('accepted_memory', [])
    memory = dict(reason=request.reason, due=obligations, plan=interval_report['story_plan'], confirmed=confirmed,
                  previous_wishes=[dict(id=w['id'], complete=w['complete']) for w in preceding],
                  previous_review=interval_report.get('interval_feedback'), risk=projection.policy.get('risk', {}))
    author_rules = AUTHOR + RELATION_TARGETS
    dated = config['_extraction_contract'] >= 11 and window['start']['date'] and window['end']['date']
    if dated:
        # World minute IDs alone obscure which events are already in the past.
        # Group past outcomes by day instead of repeating a date, record IDs
        # and a world minute beside each line of a conversation.
        by_day = {}
        for row in confirmed:
            day = current_time(state, row['minute'])['date'] if type(row.get('minute')) is int else 'undated'
            lines = by_day.setdefault(day, [])
            if row.get('claims'):
                for claim in row['claims']:
                    lines.append(dict(source=row.get('source_actor_id'), recipients=claim['recipients'],
                                      assertion=claim['assertion'], message=claim['text']))
            else:
                lines.append({k:v for k,v in row.items() if k != 'minute'})
        memory['confirmed'] = by_day
        from backend.runtime_v3.long_term_calendar import episode_calendar
        memory['episode_calendar'] = episode_calendar(state, start, end, related | set(established), focus)
        if start == interval_report['start'] and frame.get('situation'):
            memory['opening_scene'] = frame['situation']
            author_rules += ('\nВ opening_scene последнее мгновение перед переходом. '
                             'Продолжай с него. Прошлые события в календаре могли уже состояться, '
                             'даже если в расписании для них ещё нет отметки об исполнении.')
        author_rules += ('\nСейчас начинается отрезок ' + window['start']['summary'] + '. '
                         'Его последняя точка — ' + window['end']['summary'] + '. '
                         'В каждом episodes[i] укажи date в формате YYYY-MM-DD и time в формате HH:MM '
                         'по местным часам. Это время завершения эпизода. Не вычисляй смещения. '
                         'В episode_calendar.days по месяцам даны числа для каждого дня недели. '
                         'В ages возраст в начале и конце отрезка, в birthdays возраст в день рождения. '
                         'Учитывай его при выборе класса, учёбы, работы и самостоятельности. '
                         'Для точного интервала вместо date дай after_episode (номер от 1) и after_days. '
                         'Например, возвращение через две недели после эпизода 3 — '
                         '{"after_episode":3,"after_days":14,"time":"17:00"}. Дату рассчитает движок. '
                         'Вначале поставь date и time, затем пиши text. Календарную подпись эпизода '
                         'показывает движок. В прозе сразу начинай с действия. Если важен день недели, '
                         'возьми его из календаря для выбранного числа. '
                         'Первый и последний дни могут быть неполными. В тексте и time одного эпизода '
                         'используй одно и то же время суток. События после конечного часа ещё впереди.')
    else:
        author_rules += ('\nВ каждом эпизоде day — число полных суток от start, offset_minutes — '
                         'дополнительные минуты. Для точного смещения можно передать только offset_minutes.')
    if start > interval_report['start'] and config['_extraction_contract'] >= 11:
        # A long request often names a particular future meeting. Once it
        # happened, repeating the original request as a new task can cause a
        # second exam, wedding, etc. Keep the original in its historical role.
        memory = dict(original_request=memory.pop('reason'), **memory)
        # The synthetic observer inherits the opening tableau even after
        # weeks have elapsed. Only the request-local frame is disposable.
        frame['situation'] = ''
        closed = [dict(id=e['id'], description=e['description'], outcome=e['outcome'])
                  for e in state['scheduled_events'].values()
                  if e.get('source_turn') == turn_id and e['status'] != 'pending']
        if closed:
            memory['closed_plans'] = closed[-8:]
        author_rules += ('\nЭто продолжение. original_request и plan относятся ко всему переходу. '
                         'В confirmed уже прожитые события, в closed_plans их завершённые договорённости. '
                         'Начни с последствий последнего эпизода, развивай новые события текущих дат.')
        direction += ('\noriginal_request и plan относятся ко всему переходу от origin до target. '
                      'Сверь их с confirmed и текущим состоянием мира: часть замыслов уже могла осуществиться '
                      'или утратить смысл. Продолжай с их последствий.')
    if obligations and config['_extraction_contract'] >= 11:
        direction += ('\nВ due перечислены планы и сроки. План сам по себе не означает, что всё состоялось. '
                      'Покажи судьбу договорённостей этого периода и последствия для участников.')
    stalled_wishes = [w['id'] for w in wishes if interval_report.get('stalled', {}).get(w['id'], 0) >= 2]
    if stalled_wishes:
        memory['revisit_wishes'] = stalled_wishes
        direction += '\nПересмотри перечисленные в revisit_wishes линии по принятой истории. Раскрой доступный шаг или обусловленную обстоятельствами альтернативу.'
    if not dated:
        direction += ('\nДаты эпизодов считаются от start этого отрезка. В day=max_day осталось last_day_minutes минут. '
                      f'Для эпизода ровно в конце достаточно offset_minutes={end-start} без day.')
    direction += ('\nПервый эпизод имеет depends_on=[]. Для остальных это номера причин по порядку в массиве с 1, '
                  'строго меньше номера текущего эпизода. Не используй day как номер. Простая последовательность дат связи не требует.'
                  '\nРабочая память ведущего / GM-only\n' + encode(memory))
    if start > interval_report['start'] and config['_extraction_contract'] >= 11:
        direction += ('\nПрошлое закончилось. Продолжи историю после событий confirmed. '
                      'В episodes идут только новые события в хронологическом порядке. '
                      'Начало ' + window['start']['summary'] + '. Конец ' + window['end']['summary']
                      + '. Более поздние планы пока остаются планами.')
    open_threads = len(period_threads)
    narrative_limit = interval_output(config, end-start, open_threads, len(wishes))
    if config['_extraction_contract'] >= 11 and config.get('budget_mode') == 'auto':
        visible = interval_visible(config, narrative_limit)
        direction += (f'\nОбъём всего ответа вместе с планом и JSON — {visible} токенов. '
                      'Распредели место до конца периода, оставь запас для итогов и закрытия JSON. '
                      'Можно объединять повторяющиеся события в один эпизод с датой результата.')
    pending = interval_report.get('interval_draft') or {}
    if pending.get('period_id') != period_id:
        pending = dict(period_id=period_id)
    def save_draft():
        interval_report['interval_draft'] = pending
        if stage_checkpoint:
            stage_checkpoint(snapshot, interval_report)
    active_stage = 'long_term_narrative'
    length = config.get('context_length', 32768)
    focus_text = '\n'.join([request.reason or '', *(w['text'] for w in wishes)])
    # The serialized calendar and authority often exceed the encoder's entire
    # query window. Keep them in the author prompt, outside retrieval input.
    recall = None
    if config['_extraction_contract'] >= 11:
        recall = period_recall(focus_text, confirmed, period_threads, state, focus)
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
        if config['_extraction_contract'] >= 11:
            instructions += ('\n' + window['start']['summary'] + ' — ' + window['end']['summary']
                             + '. Сроки от episode_date. Нет даты — опусти temporal. Новая встреча — новый id. '
                             'Новое место объяви в locations при первом появлении. '
                             'Для взаимного social_relation_changes вместо assent_steps достаточно assertion=established, '
                             'perceived_by обоих и evidence решения. '
                             'witnesses и fact_ids знания не дают. Если схема содержит results, '
                             'все новые сообщения и наблюдения перечисли только в results.')
        if authority:
            instructions += '\n' + authority.instructions(tracked=True)
        if obligations:
            instructions += '\nДатированные процессы: ' + encode(obligations)
            if config['_extraction_contract'] >= 11:
                if any(o['kind'] == 'birth' for o in obligations):
                    instructions += ('\nСостоявшиеся роды запиши в births с pregnancy_id=source_id процесса '
                                     'kind=birth и perceived_by тех, кто узнал о рождении. '
                                     'При сообщении пола используй sex_observations с child_id из children.')
                if any(o['kind'] == 'scheduled' for o in obligations):
                    instructions += ('\nДля показанного исхода встречи запиши scheduled_event_changes с id=source_id '
                                     'плана и assertion=occurred, cancelled, missed или rescheduled. '
                                     'У интервала с end_temporal начало обозначь started, завершение ended. '
                                     'Учитывай также планы, появившиеся в предыдущих эпизодах.')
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
        if config['_extraction_contract'] >= 11:
            # Only live plans can be updated by this batch. The author still
            # has calendar history. Past IDs otherwise attract new agreements
            # with the same participants months after their completion.
            view['world_state']['scheduled_events'] = {
                eid: event for eid, event in state['scheduled_events'].items() if event['status']=='pending'}
        roles = {}
        if config['_extraction_contract'] >= 11 and not feedback:
            roles = {cid:dict(name=state['characters'][cid]['display_name'], roles={})
                     for cid in sorted(set(actor_ids or related)) if cid in state['characters']}
            for role in state['roles'].values():
                if role['actor_id'] in roles and role['status'] == 'active':
                    roles[role['actor_id']]['roles'][role['id']] = role['title']
        messages = build_context(view, [], instructions, 'background', length, reserve,
            relevance_input=focus_text, extraction_text=text, period_authority=authority,
            wish_tracking=bool(wishes), **context)
        limit = min(length - reserve, config.get('_budget_caps', {}).get('max_input') or length)
        return extraction_envelope(messages, roles=roles, input_limit=limit - MARGIN)

    try:
        draft = pending.get('narrative')
        if draft is None:
            messages = build_context(camera, [], direction, 'background', length, narrative_limit,
                                     interval_author_rules=author_rules, relevance_input=recall, **context)
            if config['_extraction_contract'] >= 11 and start == interval_report['start']:
                from backend.runtime_v3.long_term_periods import previous_outcomes
                previous = previous_outcomes(snapshot, history, focus)
                available = min(length - narrative_limit, context['max_input'] or length) - MARGIN - estimate(messages)
                while previous:
                    prior = dict(role='user', content='Итоги прошлого перехода / GM-only\n'
                        'Это прошлые события, не общий запас знаний. Учитывай дальнейшие изменения.\n' + encode(previous))
                    if estimate([prior]) <= min(1800, available):
                        messages.insert(-1, prior)
                        break
                    previous.pop(0)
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
        if dated:
            episodes = resolve_relative_dates(episodes, state)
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
                             episodes=[episode_source(e, i, state, start, end, config['_extraction_contract'])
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
                wire, normalization = extraction_payload(call(active_stage, messages, batch_limit, .1),
                                                         version=config['_extraction_contract'])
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
        if config['_extraction_contract'] >= 11:
            parts = [dict(part, wire=episode_observations(part['wire'])) for part in parts]
        entries = [row for part in parts for row in part['wire']['episodes']]
        coverage = 'isolated_scene' if any(part['wire']['coverage'] == 'isolated_scene' for part in parts) else parts[0]['wire']['coverage']
        results = {}
        if config['_extraction_contract'] >= 11:
            for part in parts:
                results.update(episode_results(part['wire'], report['diagnostics']))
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
                if (config['_extraction_contract'] >= 11 and 'delta' not in entry
                        and (results.get(n) or entry.get('observed_roles'))):
                    entry = dict(entry, delta={})
                indexed[n] = None if n in indexed else entry
                dependencies[n] = entry.get('depends_on', [])
            else:
                report['diagnostics'].append(dict(code='unknown_episode', section='episodes'))
        if config['_extraction_contract'] >= 11:
            for part in parts:
                bind_observed_roles(part['wire'], indexed, state, report['diagnostics'])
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
    # Keep bindings local until this period actually commits. A stage checkpoint
    # still owns the before-state and must not see speculative identities.
    promoted_ids = dict(interval_report.get('episode_actor_ids', {}))
    agreement_ids = dict(interval_report.get('episode_agreement_ids', {}))
    current = config['_extraction_contract'] >= 11
    initial_boundaries = {(b['id'], b['due_minute']) for b in temporal_boundaries(state)}
    day_refs = repeated_day_references(episodes, dependencies) if current else {}
    plan_lines = {row['line'] for row in report['story_plan']} if current else set()
    item_revisions = {}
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
            offset = dated_offset(ep, state, start, projection.actual_target, config['_extraction_contract'])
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
            # The author can refer to named lines of the plan while Extraction
            # supplies the actual predecessor ordinals. Keep every numeric
            # reference (including a failed one) and any unknown labels.
            if current and extracted_deps and all(type(i) is int for i in extracted_deps):
                labels = [i for i in author_deps if isinstance(i,str) and i in plan_lines]
                if labels:
                    author_deps = [i for i in author_deps if i not in labels]
                    report['diagnostics'].append(dict(episode=n, code='episode_plan_lines',
                                                      lines=labels, predecessors=extracted_deps))
            deps = (reconcile_episode_dependencies(episodes, n, author_deps, extracted_deps, report['diagnostics'],
                                                   day_refs=day_refs)
                    if current else [*author_deps, *extracted_deps])
            if current and n == 1 and any(type(i) is int and i == 1 for i in deps):
                # The first episode has no possible predecessor. A repeated
                # own index here cannot refer to an earlier failed episode.
                deps = [i for i in deps if not (type(i) is int and i == 1)]
                report['diagnostics'].append(dict(episode=n, code='first_episode_self_reference_omitted'))
            if (current and n > 1 and len(accepted) == n - 1
                    and any(type(i) is int and i == n for i in deps)):
                # A typo cannot bypass a missing cause when all preceding
                # episodes already succeeded. Preserve any other references.
                deps = [i for i in deps if not (type(i) is int and i == n)]
                report['diagnostics'].append(dict(episode=n, code='episode_self_reference_omitted'))
            if config['_extraction_contract'] >= 11 and n > 1 and any(type(i) is int and i == 0 for i in deps):
                # Live replies sometimes name the first episode as 0 amid
                # one-based references. Never shift the other dependencies.
                deps = [1 if type(i) is int and i == 0 else i for i in deps]
                report['diagnostics'].append(dict(episode=n, code='first_episode_index_normalized'))
            if any(type(i) is not int or i not in accepted for i in deps):
                raise ValueError('episode_dependency_unconfirmed')
            if current:
                deps = list(dict.fromkeys(deps))
            entry = indexed.get(n)
            if entry is None or not isinstance(entry.get('delta'), dict):
                raise ValueError('episode_delta_missing_or_ambiguous')
            delta = episode_delta(entry, report['diagnostics'], version=config['_extraction_contract'],
                                  agreement_ids=agreement_ids,
                                  state=result['world_state'], item_revisions=item_revisions, episode_time=ep.get('time'))
            if promoted_ids:
                delta = remap_references(delta, promoted_ids)
            actors = remap_references(ep.get('actor_ids', []), promoted_ids)
            observations = remap_references(results.get(n, []), promoted_ids)
            bindings = bind_results(delta, observations, n, result['world_state'], report['diagnostics'])
            cast = result['world_state']['characters']
            births = delta.get('births')
            deliveries = set()
            if current and isinstance(births, list):
                deliveries = {row['pregnancy_id'] for row in births
                              if isinstance(row, dict) and isinstance(row.get('pregnancy_id'), str)
                              and row.get('assertion') == 'birth_completed'}
            # A newborn can be in the authored cast. The birth operation
            # creates the character, so it cannot be a pre-existing actor.
            newborns = {child['id'] for pid in deliveries
                        for child in result['world_state']['pregnancies'].get(pid, {}).get('children', [])}
            promotions = delta.get('promotions', [])
            proposed = {p['id'] for p in promotions if isinstance(p,dict) and isinstance(p.get('id'),str)} if isinstance(promotions,list) else set()
            if not isinstance(actors, list) or any(not isinstance(cid, str) or (cid not in cast and cid not in proposed and cid not in newborns) for cid in actors):
                raise ValueError('invalid_episode_actors')
            actors = [cid for cid in actors if cid in cast]
            if current and not ep.get('actor_ids'):
                for cid in episode_participants(delta, result['world_state']):
                    if not isinstance(cid, str) or cid not in cast or cid in actors:
                        continue
                    if cid == state['camera']['controlled_actor_id'] and not (
                            authority and authority.actor == cid and isinstance(delta.get('hero_agency'), dict)):
                        continue
                    actors.append(cid)
                if actors:
                    report['diagnostics'].append(dict(episode=n, code='episode_cast_from_steps', actors=list(actors)))
            if current and isinstance(delta.get('scene_steps'), list):
                # The author's list may name only the leads. An NPC addressed
                # by a lead can act in the same episode without a second cause.
                # Never grant authority over the player via this expansion.
                principals = set(actors)
                controlled = state['camera']['controlled_actor_id']
                for step in delta['scene_steps']:
                    if (not isinstance(step, dict) or step.get('kind') != 'interaction'
                            or not isinstance(step.get('actor_id'), str)
                            or not isinstance(step.get('target_ids'), list)):
                        continue
                    pair = [step['actor_id'], *step['target_ids']]
                    if not all(isinstance(cid, str) for cid in pair) or not principals.intersection(pair):
                        continue
                    for cid in pair:
                        if cid in cast and cid != controlled and cid not in actors:
                            actors.append(cid)
                            report['diagnostics'].append(dict(episode=n, code='episode_interlocutor_included', actor_id=cid))
            if (current and authority and authority.actor not in actors and isinstance(delta.get('hero_agency'), dict)
                    and episode_recipient(delta, authority.actor)):
                actors.append(authority.actor)
                report['diagnostics'].append(dict(episode=n, code='episode_recipient_included'))
            if current:
                separate_personal_reactions(delta, actors, n, report['diagnostics'])
        except ValueError as exc:
            diagnostic = dict(episode=n, code=str(exc))
            if str(exc) == 'episode_outside_window' and type(offset) is int:
                diagnostic.update(proposed_minute=start+offset, earliest=cursor, latest=end)
            if str(exc) == 'episode_dependency_unconfirmed':
                diagnostic['missing_episodes'] = list(dict.fromkeys(i for i in deps if type(i) is int and i not in accepted))
            report['diagnostics'].append(diagnostic)
            report['unresolved'].append(dict(id=f'{period_id}/{n}', reason='rejected'))
            continue
        episode_id = identity('interval-episode', period_id, n)
        episode_authority = authority if authority and authority.actor in actors else None
        anchor = episode_authority.actor if episode_authority else next(
            (cid for cid in [*actors, *cast] if cid != state['camera']['controlled_actor_id']
             and cast[cid]['life_status'] != 'dead'), focus)
        ids = tuple(dict.fromkeys([anchor, *actors]))
        group = [Candidate(episode_id, 'episode', episode_id, ids, minute, 0, ())]
        group.extend(c if c.minute == minute else replace(c, minute=minute)
                     for c in selected_group if c.minute == minute
                     or c.kind == 'birth' and c.source_id in deliveries)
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
            repair_source = encode([episode_source(ep, n, state, start, end, config['_extraction_contract'])])
            repair_limit = interval_extraction_output(config, estimate([{'content':repair_source}]), 1)
            feedback = dict(episode=n, rejected=errors, previous=delta)
            if current and any(e.get('code') in ('possession_rejected','possession_invalid') for e in errors):
                # The period's opening inventory may be several handoffs old.
                # Let Extraction distinguish a namesake from the same object.
                inventory = result['world_state']['possessions']
                items = delta.get('possession_deltas')
                if isinstance(items, list):
                    feedback['current_custody'] = {
                        item: {k:inventory[item][k] for k in ('name','kind','holder_id','owner_id','status')}
                        for row in items if isinstance(row, dict)
                        and isinstance(item := row.get('item_id'), str) and item in inventory}
                    feedback['custody_note'] = (
                        'Сверь предмет и прежнего держателя с current_custody. Схожие вещи могут различаться. '
                        'Для впервые показанной вещи укажи introduce с новым id и фактическим держателем. '
                        'Передачу сохрани в scene_steps, добровольное действие свяжи с decision_actor_id.')
            if current and any(e.get('code') == 'knowledge_fact_unknown' for e in errors):
                # The period-start snapshot cannot name facts created by a
                # preceding episode. Supply their actual IDs to the existing repair.
                new_facts = [f for fid, f in result['world_state']['facts'].items()
                             if fid not in state['facts'] and len(f['text']) <= 800]
                if new_facts:
                    feedback['earlier_episode_facts'] = [dict(id=f['id'], text=f['text'], visibility=f['visibility'])
                                                         for f in new_facts[-6:]]
            repair = extraction(repair_source, extraction_reserve(config, repair_limit),
                                encode(feedback), resolver_feedback=True, actor_ids=actors)
            pending['repair_pending'] = n
            save_draft()
            fixed_reply = call('long_term_repair', repair, repair_limit, .1)
            pending.pop('repair_pending', None)
            pending['repair_used'] = True
            fixed, normalization = extraction_payload(fixed_reply, version=config['_extraction_contract'])
            if normalization:
                report['diagnostics'].append(dict(normalization, episode=n, request_id=getattr(repair, 'request_id', None)))
            proposals = fixed.get('episodes')
            if (not isinstance(proposals, list) or len(proposals) != 1 or not isinstance(proposals[0], dict)
                    or proposals[0].get('episode') != n or not isinstance(proposals[0].get('delta'), dict)):
                raise ValueError('Неверная запись исправленного эпизода')
            fixed_delta = episode_delta(proposals[0], report['diagnostics'], version=config['_extraction_contract'],
                                        agreement_ids=agreement_ids,
                                        state=result['world_state'], item_revisions=item_revisions, episode_time=ep.get('time'))
            if promoted_ids:
                fixed_delta = remap_references(fixed_delta, promoted_ids)
            bind_results(fixed_delta, observations, n, result['world_state'], report['diagnostics'])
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
        (revised, changes, part), selected_delta = output
        rejected = [r for r in part['unresolved'] if r['reason'] != 'no_outcome']
        report['diagnostics'].extend(dict(w, episode=n) for w in part['diagnostics'])
        if rejected:
            report['unresolved'].append(dict(id=episode_id, reason=rejected[0]['reason']))
        report['episodes'].append(dict(number=n, minute=minute, actors=actors, depends_on=deps,
                                       events=[e['id'] for e in changes['events']], rejected=bool(rejected)))
        # A dated, validated scene can be a cause even without a mechanical
        # delta. Keep its explicit summary in GM memory, with no manufactured
        # witnesses, Knowledge, wish evidence or position.
        summary = selected_delta['scene'].get('situation') if isinstance(selected_delta.get('scene'), dict) else None
        if (current and not rejected and not part['interruption'] and not changes['events']
                and (part['quiet'] or part['accepted']) and isinstance(summary, str) and summary.strip()
                and (part['accepted'] or set(selected_delta) <= {'scene', 'hero_agency'})
                and not any(w.get('action') in ('skip_group','skip_section','drop_record')
                            for w in part['diagnostics'])):
            report['episodes'][-1]['summary'] = summary
            accepted.add(n)
        if rejected and not part['accepted'] and not part['interruption']:
            continue
        if current and not rejected and not part['interruption']:
            receipts_only = selected_delta.get('scheduled_event_changes')
            if (isinstance(receipts_only, list) and receipts_only
                    and set(selected_delta) <= {'hero_agency', 'scheduled_event_changes'}):
                from backend.runtime_v3.commitments import fulfilled_receipt
                plans = result['world_state']['scheduled_events']
                if all(isinstance(row, dict) and isinstance(row.get('id'), str)
                       and fulfilled_receipt(plans.get(row['id']), row) for row in receipts_only):
                    # The dependency is true even when no new event was written.
                    accepted.add(n)
            if selected_delta is delta:
                for alias, target in bindings.items():
                    if target in revised['world_state']['scheduled_events']:
                        agreement_ids[alias] = target
                        report['episode_agreement_ids'] = dict(agreement_ids)
            # One Extraction sees the period's opening revisions. It may count
            # a repeated handoff as a change even though custody never changed.
            # Reconcile only the local chain of successfully interpreted rows.
            for change in selected_delta.get('possession_deltas') or []:
                if not isinstance(change, dict) or type(change.get('expected_revision')) is not int:
                    continue
                pid = change.get('item_id')
                if isinstance(pid, str) and pid in revised['world_state']['possessions']:
                    rev = change['expected_revision']
                    item_revisions.setdefault(pid, set()).update((rev, rev+1))
        promotions = selected_delta.get('promotions')
        if isinstance(promotions, list):
            for p in promotions:
                if isinstance(p, dict) and isinstance(p.get('id'),str) and isinstance(p.get('name'), str):
                    cid = identity('character', sorted(c.id for c in group), normalized(p['name']).casefold())
                    if cid in revised['world_state']['characters'] and p['id'] not in cast:
                        promoted_ids[p['id']] = cid
                        if current:
                            report['episode_actor_ids'] = dict(promoted_ids)
        result = revised
        # An appointment introduced and fulfilled in this very batch must
        # not truncate the author's remaining episodes. Objective processes
        # still require their own boundary.
        for boundary in temporal_boundaries(result['world_state']):
            deadline = boundary['due_minute']
            if (clock_barrier(boundary, config['_extraction_contract'])
                    and (boundary['id'], deadline) not in initial_boundaries and minute < deadline < end):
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
            barrier = projection.interruption or {}
            # A forecast made before the period cannot revive a due process
            # that the accepted delivery already closed.
            if not (current and barrier.get('kind') == 'pregnancy_due' and
                    result['world_state']['pregnancies'][barrier['source_id']]['status'] == 'born'):
                report['interruption'] = projection.interruption
    if episodes and not (report['accepted'] or report['quiet'] or report['interruption']):
        report['stop_reason'] = 'story_review'
        report['review_reason'] = 'unconfirmed_episodes'
        end = result['world_state']['meta']['world_time']
    advance_clock(result, end, batch, age_portraits=True)
    report['actual_target'] = end
    return result, batch, report
