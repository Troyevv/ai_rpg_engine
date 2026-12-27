"""Extraction/11 memory through the real compiler, resolver, branch and prompt builder."""
from copy import deepcopy
import json

import pytest

from backend.repositories.preparation import Repository
from backend.runtime_v3.context import build_context
from backend.runtime_v3.history import audit_world_history
from backend.runtime_v3.models import Fact, Knowledge
from backend.runtime_v3.repository import append_history, event_reader, read_history
from test_narrative_choices import initial
from test_published_narrative263 import game, play
from test_scene264 import interpret

pytestmark = pytest.mark.extraction_current


def block(messages, name):
    return json.loads(next(m['content'].split('\n',1)[1] for m in messages if m['content'].startswith(name+'\n')))


def prompt(snap, history, text='Молчу.', **options):
    return build_context(snap, [], text, 'turn', 65536, 4096, world_history=history, **options)


def information(*claims, **fields):
    return dict(kind='information', claims=list(claims), **fields)


@pytest.mark.parametrize('kind', ['turn', 'long_term'])
def test_extraction_can_resolve_a_reply_against_the_visible_question(kind):
    snap = initial()
    snap['world_state']['meta']['turn_id'] = 7
    view = dict(kind=kind, sequence=6, audience_json='["a"]', pov_actor_id='a', user_text='Прежний ввод.',
                assistant_text='Начало старой сцены.' + 'x'*800 + ' Хочешь поехать одна?')
    def extract(turn):
        messages = build_context(snap, [turn], 'Хочу.', 'turn', 65536, 4096,
                                 world_history={}, extraction_text='Собеседница кивнула.')
        assert block(messages, 'completed_narrative') == 'Собеседница кивнула.'
        return block(messages, 'Текущий ввод')
    current = extract(view)
    assert current['player_input'] == 'Хочу.'
    assert current['reply_context']['previous_scene_end'] == view['assistant_text'][-640:]
    assert 'Прежний ввод.' not in str(current)
    assert 'reply_context' not in extract(dict(view, pov_actor_id='b'))
    assert 'reply_context' not in extract(dict(view, audience_json='["b"]'))
    assert 'reply_context' not in extract(dict(view, sequence=3))


def test_private_testimony_with_plot_labels_keeps_actual_recipient_only():
    state = initial()['world_state']
    fact = dict(text='Стучи со двора.', visibility='secret',
                secret_keeper_ids=['a','b'],secret_subject_ids=['b'])
    result = interpret(state,dict(scene_steps=[information(dict(fact=fact,perceived_by=['a']))]))
    fid, = result.state['facts']
    saved = result.state['facts'][fid]
    assert saved['visibility']=='secret' and not saved['story_secret']
    assert not saved['secret_keeper_ids'] and not saved['secret_subject_ids']
    assert set(result.state['knowledge'])=={'a:'+fid}
    assert not audit_world_history(result.history)


def test_private_addendum_is_separate_and_never_inherits_the_previous_audience():
    state = initial()['world_state']
    first = Fact(id='plan', text='Пересдача в июле.', visibility='secret', character_ids=['b']).model_dump()
    state['facts']['plan'] = first
    state['knowledge']['a:plan'] = Knowledge(actor_id='a',fact_id='plan').model_dump()
    proposal = dict(facts=[dict(id='plan',text=first['text']+' Потом вернусь в общежитие.',
                                visibility='secret',character_ids=['b'])])
    after = interpret(state,proposal).state
    assert after['facts']['plan'] == first
    fid, = after['facts'].keys() - {'plan'}
    assert after['facts'][fid]['visibility']=='secret' and after['facts'][fid]['text']==proposal['facts'][0]['text']
    assert after['knowledge']==state['knowledge']


def test_extended_report_keeps_prior_record_and_reaches_only_explicit_recipient():
    state = initial()['world_state']
    state['facts']['letter'] = Fact(id='letter', text='Ответ получен.', character_ids=['b']).model_dump()
    proposal = dict(facts=[dict(id='letter', text='Ответ получен. Работать можно с пятницы.')],
                    scene_steps=[information(dict(fact_id='letter', perceived_by=['a'], assertion='testimony'))])
    original = deepcopy(proposal)
    result = interpret(state, proposal)
    assert proposal == original
    assert result.state['facts']['letter'] == state['facts']['letter']
    fid, = result.state['facts'].keys() - {'letter'}
    assert result.state['facts'][fid]['text'] == proposal['facts'][0]['text']
    assert set(result.state['knowledge']) == {'a:'+fid}
    assert not audit_world_history(result.history)
    assert interpret(state, proposal).state['facts'] == result.state['facts']
    proposal['facts'][0]['visibility'] = 'secret'
    assert interpret(state, proposal).state['facts'] == state['facts']


@pytest.mark.parametrize('metadata', [dict(revision=0, dependencies={}, review_required=[]),
                                      dict(evidence='Предложение прозвучало у окна.')])
def test_snapshot_shaped_intentions_keep_independent_situation_and_npc_plan(metadata):
    state = initial()['world_state']
    plan = dict(id='model_id',text='Спрятать квитанцию.',status='active',**metadata)
    proposal = dict(character_changes=[dict(id=cid, intentions=[plan], situation='У окна.',
                                            evidence='Разговор у окна.') for cid in ('a','b')])
    original = deepcopy(proposal)
    result = interpret(state, proposal)
    assert proposal == original
    actors = result.state['characters']
    assert actors['a']['situation'] == actors['b']['situation'] == 'У окна.'
    assert actors['a']['intentions'] == state['characters']['a']['intentions']
    assert actors['b']['intentions'][-1]['text'] == plan['text']
    assert actors['b']['intentions'][-1]['id'] != plan['id']


def test_completed_inline_plans_do_not_replace_other_active_plans():
    from backend.runtime_v3.models import Motivation
    state = initial()['world_state']
    changes = []
    for cid in ('a', 'b'):
        state['characters'][cid]['intentions'] = [
            Motivation(id=cid+str(i), text=text).model_dump()
            for i,text in enumerate(('Дождаться встречи.', 'Увидеться с дочерью.'))]
        changes.append(dict(id=cid,situation='Встреча состоялась.',evidence='Дождались.',
                            intentions=[dict(id=cid+'0',text='Дождаться встречи.',status='completed',
                                             evidence='Оба пришли на встречу.')]))
    changes[0]['intentions'].append(dict(id='a1', text='Увидеться с дочерью.',
                                         status='superseded', evidence='Решил не ехать.'))
    result = interpret(state, dict(character_changes=changes))
    assert any(w['code']=='motivation_agency' for w in result.warnings)
    for cid in ('a','b'):
        done, pending = result.state['characters'][cid]['intentions']
        assert done['status']=='completed' and done['evidence']=='Оба пришли на встречу.'
        assert pending == state['characters'][cid]['intentions'][1]


def test_still_active_npc_echo_preserves_the_linked_event_without_duplicate_intention():
    from backend.runtime_v3.models import Motivation
    state = initial()['world_state']
    plan = Motivation(id='journal', text='Зайти за журналом.').model_dump()
    state['characters']['b']['intentions'] = [plan]
    step = dict(kind='occurrence', id='visit', actor_ids=['b'], text='Зашёл в диспетчерскую.')
    row = dict(id='b', source_event_id='visit', evidence=step['text'], intentions=[
        dict(id='journal', text=plan['text'], status='active', assertion='still_active')])
    result = interpret(state, dict(scene_steps=[step], character_changes=[row]))
    assert result.state['characters']['b']['intentions'] == [plan]
    assert result.history['events'][0]['text'] == step['text']


@pytest.mark.parametrize('text', ['Приехать к дочери.', 'Уехать навсегда.'])
def test_inline_revision_cannot_rewrite_player_plan_or_erase_independent_position(text):
    from backend.runtime_v3.models import Motivation
    state = initial()['world_state']
    plan = Motivation(id='visit', text='Приехать к дочери.').model_dump()
    state['characters']['a']['intentions'] = [plan]
    row = dict(id='a', situation='Пришёл в управление.', evidence='Открывает дверь.', intentions=[
        dict(id='visit', text=text, status='active', expected_revision=0)])
    result = interpret(state, dict(character_changes=[row]))
    actor = result.state['characters']['a']
    assert actor['situation'] == row['situation']
    assert actor['intentions'] == [plan]
    assert any(w['code']=='motivation_invalid' for w in result.warnings) == (text != plan['text'])


def test_repeated_fulfilment_keeps_original_schedule_evidence():
    from backend.runtime_v3.models import ScheduledEvent
    state = initial()['world_state']
    event = ScheduledEvent(id='repair', description='Осмотр трапа', character_ids=['a','b'],
                           status='resolved', outcome='fulfilled', evidence='Утром встретились.').model_dump()
    state['scheduled_events']['repair'] = event
    row = dict(id='repair', assertion='occurred', evidence='Подписали акт.')
    result = interpret(state, dict(scheduled_event_changes=[row]))
    assert result.state['scheduled_events']['repair'] == event
    assert not any(w['code']=='commitment_terminal' for w in result.warnings)
    conflict = interpret(state, dict(scheduled_event_changes=[dict(row, assertion='agreed')]))
    assert any(w['code']=='commitment_terminal' for w in conflict.warnings)


def test_standing_agreement_beside_player_input_is_a_visible_pending_plan():
    from backend.runtime_v3.models import ScheduledEvent
    snap = initial()
    plans = snap['world_state']['scheduled_events']
    for key, parties, status in [('ours',['a','b'],'pending'), ('other',['b'],'pending'), ('old',['a'],'resolved')]:
        plans[key]=ScheduledEvent(id=key, description=key, character_ids=parties, status=status,
                                  time_semantics='explicit', commitment=True).model_dump()
    data=block(prompt(snap, {}, 'Что мы решили?'), 'Текущий ввод')
    assert data['standing_agreements']==[dict(parties=['a','b'],terms='ours')]
    snap['world_state']['meta'].update(world_time=1440*8,
                         calendar=dict(start_minute=0,start_date='2031-07-01',start_weekday=1))
    plans['ours']['time_reference_minute']=1440*2
    data=block(prompt(snap, {}, 'Что мы решили?'), 'Текущий ввод')
    assert data['standing_agreements'][0]['recorded_date']=='2031-07-03'
    assert plans['ours']['due_minute'] is None and 'recorded_date' not in plans['ours']


def test_old_closed_matches_leave_room_for_new_plan_and_remain_history():
    from backend.runtime_v3.models import ScheduledEvent
    snap=initial()
    state=snap['world_state']
    for i in range(20):
        state['scheduled_events'][str(i)] = ScheduledEvent(id=str(i), description='Собрание в библиотеке.',
            character_ids=['a'],status='resolved',outcome='fulfilled').model_dump()
    state['scheduled_events']['weekly']=ScheduledEvent(id='weekly',description='Занятия.',
        character_ids=['a'],condition='По пятницам.',time_semantics='explicit',commitment=True).model_dump()
    events=block(prompt(snap,{},'Собрание в библиотеке.'),'Текущее состояние / GM-only')['scheduled_events']
    assert events[0]['id']=='weekly'
    assert len(events)==5 and all(e['status']=='resolved' for e in events[1:])


def test_old_intentions_do_not_bury_recent_plans_and_can_still_be_recalled():
    from backend.runtime_v3.models import Motivation
    snap=initial()
    state=snap['world_state']
    state['meta']['turn_id']=100
    rows=[Motivation(id='plan_'+str(i),text='Сходить на причал '+str(i),source_sequence=i).model_dump()
          for i in range(40)]
    rows[0]['text']='Найти зелёную тетрадь.'
    rows[-1]['text']='Обсудить расписание.'
    state['characters']['a']['intentions']=rows
    before=deepcopy(snap)
    def intents(query):
        return block(prompt(snap,{},query),'Текущее состояние / GM-only')['characters']['a']['intentions']
    latest = intents('Что будем делать?')
    assert latest[0]['id']=='plan_39' and latest[0]['recorded_turn']==40
    assert intents('Помнишь зелёную тетрадь?')[0]['id']=='plan_0'
    assert before==snap


def test_same_report_hidden_only_in_narration_for_the_same_visible_audience():
    snap=initial()
    state=snap['world_state']
    for i,actor in enumerate(('a','a','b')):
        fid='information-fact_'+str(i)
        state['facts'][fid]=Fact(id=fid,text='Ведомость найдена.',visibility='secret').model_dump()
        state['knowledge'][actor+':'+fid]=Knowledge(actor_id=actor,fact_id=fid).model_dump()
    snap['world_state']['camera']['present_character_ids']=['a','b']
    facts=block(prompt(snap,{},'Ведомость найдена?'),'Текущее состояние / GM-only')['facts']
    assert sorted(f['known_by'] for f in facts.values())==[['a'],['b']]
    assert len(state['facts'])==3


def test_legacy_report_copies_leave_room_for_other_news_and_do_not_overwrite_cast():
    snap=initial()
    state=snap['world_state']
    for i in range(25):
        fid=f'information-fact_{i:02d}'
        text='Ведомость найдена.' if i < 2 else f'Ведомость за день {i}.'
        state['facts'][fid]=Fact(id=fid, text=text, visibility='secret',
                                  character_ids=['a'] if i==1 else []).model_dump()
        state['knowledge']['a:'+fid]=Knowledge(actor_id='a',fact_id=fid).model_dump()
    facts=block(prompt(snap,{},'Ведомость?'),'Текущее состояние / GM-only')['facts']
    assert len(facts)==24 and 'information-fact_24' in facts
    assert 'information-fact_00' not in facts and facts['information-fact_01']['character_ids']==['a']
    assert len(state['facts'])==25 and len(state['knowledge'])==25


def test_reports_on_different_dates_or_about_different_people_remain_distinct():
    from backend.runtime_v3.scope import report_echoes
    state=initial()['world_state']
    events=[]
    for i,(minute,cast) in enumerate([(10,[]),(10,['b']),(20,['b'])]):
        fid=f'information-fact_{i}'
        events.append(dict(id=str(i),minute=minute))
        state['facts'][fid]=Fact(id=fid,text='Принёс письмо.',character_ids=cast).model_dump()
        state['knowledge']['a:'+fid]=Knowledge(actor_id='a',fact_id=fid,source_turn=3,
                                                source_event_id=str(i)).model_dump()
    assert report_echoes(state,events)=={'information-fact_0':'information-fact_1'}
    for event in events:
        event['recorded_minute']=event.pop('minute')
    assert report_echoes(state,events)=={'information-fact_0':'information-fact_1'}
    state['facts']['information-fact_0']['character_ids']=['a']
    assert not report_echoes(state,events)
    state['facts']['information-fact_0']['character_ids']=[]
    state['knowledge']['a:information-fact_0']['status']='suspected'
    assert not report_echoes(state,events)


def test_visible_thread_recalling_old_appointment_brings_its_terminal_status():
    from backend.runtime_v3.models import ScheduledEvent, Thread
    snap=initial()
    state=snap['world_state']
    state['meta'].update(turn_id=150,world_time=1440*180,
                         calendar=dict(start_minute=0,start_date='2030-07-01',start_weekday=0))
    state['threads']['family']=Thread(id='family',description='Забота о ребёнке.',status='developing',
        character_ids=['a','b'],discovered_by=['a','b'],state='Пересдача назначена на десятое июля.').model_dump()
    state['scheduled_events']['exam']=ScheduledEvent(id='exam',description='Пересдача в университете.',
        character_ids=['b'],source_turn=110,status='resolved',outcome='fulfilled',
        temporal=dict(date='2030-07-10')).model_dump()
    messages = prompt(snap, {}, 'Кто позаботится о ребёнке?')
    entry, = block(messages,'Текущий ввод')['past_plans']
    assert entry['date']=='2030-07-10' and entry['outcome']=='fulfilled' and entry['status']=='resolved'
    exam, = block(messages,'Текущее состояние / GM-only')['scheduled_events']
    assert exam['temporal_projection']['relevance']=='resolved'
    assert 'exam' not in block(messages,'Director / GM-only').get('due_event_ids',[])
    state['threads']['family']['discovered_by']=['c']
    assert 'past_plans' not in block(prompt(snap, {}, 'Кто позаботится о ребёнке?'),'Текущий ввод')


def test_manual_target_is_visible_beside_final_player_input_only_on_manual_skip():
    snap = initial()
    now = snap['world_state']['meta']['world_time']
    snap['_time_skip'] = dict(source='manual', actual_target=now+1440, elapsed_minutes=1440)
    messages = prompt(snap, {})
    assert block(messages,'Текущий ввод')['time_skip_target']==block(messages,'Текущее состояние / GM-only')['time_skip_target']['summary']
    snap['_time_skip']['source'] = 'wait'
    assert 'time_skip_target' not in block(prompt(snap, {}),'Текущий ввод')


def test_joint_secret_requires_a_linked_witnessed_act_and_respects_explicit_claims():
    state = initial()['world_state']
    fact = dict(id='signal', text='Договорились об условной фразе.', visibility='secret',
                story_secret=True, secret_keeper_ids=['a','b'])
    act = dict(kind='occurrence', text=fact['text'], actor_ids=['a','b'], witnesses=['a','b'],
               fact_ids=['signal'])
    payload = dict(facts=[fact], scene_steps=[act])
    result = interpret(state, payload)
    event, = result.history['events']
    assert set(result.state['knowledge']) == {'a:signal','b:signal'}
    assert all(k['source_event_id']==event['id'] for k in result.state['knowledge'].values())
    assert not audit_world_history(result.history)
    for field in ('witnesses','actor_ids'):
        assert set(interpret(state,dict(payload,scene_steps=[dict(act,**{field:['a']})])).state['knowledge'])=={'a:signal'}
    fact['secret_keeper_ids']=['b']
    assert set(interpret(state,payload).state['knowledge'])=={'b:signal'}
    payload['scene_steps'].append(information(dict(fact_id='signal',perceived_by=['a'],assertion='rumor')))
    knowledge = interpret(state,payload).state['knowledge']
    assert set(knowledge)=={'a:signal'} and knowledge['a:signal']['status']=='suspected'


@pytest.mark.parametrize('wrapped', [True, False])
def test_detached_information_group_needs_no_repeated_kind_and_preserves_audiences(wrapped):
    state=initial()['world_state']
    claims=[dict(fact=dict(text='Ответ о ключах.'),perceived_by=['a']),
            dict(fact=dict(text='Разговор о сарае.'),perceived_by=['b'],assertion='rumor')]
    result=interpret(state,dict(information=[dict(claims=claims)] if wrapped else dict(claims=claims)))
    assert sorted((k['actor_id'],k['status'],result.state['facts'][k['fact_id']]['text'])
                  for k in result.state['knowledge'].values())==[
        ('a','known','Ответ о ключах.'),('b','suspected','Разговор о сарае.')]
    assert not audit_world_history(result.history)


def test_detached_summary_echo_keeps_ordered_report_and_only_adds_new_claims():
    first = dict(fact=dict(text='В субботу занимаюсь.'), perceived_by=['a'])
    second = dict(fact=dict(text='В пятницу работаю.'), perceived_by=['a'])
    data = dict(scene_steps=[information(first, source_actor_id='b', medium='conversation', text='Дни занятий.')],
                information=[dict(source_actor_id='b', claims=[first, second])])
    original = deepcopy(data)
    result = interpret(initial()['world_state'], data)
    assert data == original
    assert len(result.state['facts']) == len(result.state['knowledge']) == 2
    assert [len(e['fact_ids']) for e in result.history['events']] == [1, 1]
    assert not audit_world_history(result.history)


def test_dated_summary_binds_subjects_and_speaker_to_one_ordered_claim():
    sentence='В понедельник Павел принёс ведомость.'
    first=dict(fact=dict(text=sentence),assertion='testimony',perceived_by=['a','b'])
    echo=dict(first, fact=dict(text=sentence,character_ids=['a','b'],visibility='secret'),status='known')
    payload=dict(scene_steps=[information(first, source_actor_id='b',medium='testimony',text=sentence)],
                 information=[dict(claims=[echo])])
    before=deepcopy(payload)
    result=interpret(initial()['world_state'],payload)
    fact,=result.state['facts'].values()
    event,=result.history['events']
    assert fact['character_ids']==['a','b'] and event['information_source']['actor_id']=='b'
    assert len(result.state['knowledge'])==2 and payload==before
    assert not audit_world_history(result.history)


def test_anonymous_reports_share_fact_without_collapsing_listeners_or_rumor():
    first = dict(fact=dict(text='Приняли опись.'), perceived_by=['a'])
    second = dict(fact=dict(text='Приняли опись.',visibility='secret'), perceived_by=['b'], assertion='rumor')
    data = dict(scene_steps=[information(first), information(second)])
    result = interpret(initial()['world_state'], data)
    fid, = result.state['facts']
    for who, event, status in zip(('a','b'),result.history['events'],('known','suspected'),strict=True):
        belief = result.state['knowledge'][who+':'+fid]
        assert belief['status'] == status and belief['source_event_id'] == event['id']
    assert not audit_world_history(result.history)
    second['fact']['text']='Не приняли опись.'
    assert len(interpret(initial()['world_state'],data).state['facts'])==2


def test_relay_with_unbound_id_and_identical_inline_fact_keeps_both_sources():
    state = initial()['world_state']
    fact = dict(text='Ответ получен.', visibility='secret')
    payload = dict(scene_steps=[
        information(dict(fact=fact, perceived_by=['a'])),
        information(dict(fact=dict(fact), fact_id='local', perceived_by=['b'], assertion='rumor'))])
    result = interpret(state, payload)
    fid, = result.state['facts']
    first, second = result.history['events']
    assert result.state['knowledge']['a:'+fid]['source_event_id'] == first['id']
    assert result.state['knowledge']['b:'+fid]['source_event_id'] == second['id']
    assert result.state['knowledge']['b:'+fid]['status'] == 'suspected'
    assert not audit_world_history(result.history)
    payload['scene_steps'][1]['claims'][0]['fact']['text'] = 'Другой ответ.'
    assert len(interpret(state, payload).history['events']) == 1


def test_forward_fact_reference_preserves_two_events_and_individual_certainty():
    snap = initial()
    payload = dict(scene_steps=[
        information(dict(fact_id='locker',perceived_by=['a'],assertion='rumor')),
        information(dict(fact=dict(id='locker',text='Шкафчик пуст.'),perceived_by=['b']))])
    original = deepcopy(payload)
    result = interpret(snap['world_state'], payload)
    assert payload == original
    first, second = result.history['events']
    fid, = result.state['facts']
    assert first['fact_ids'] == second['fact_ids'] == [fid]
    assert first['order'] < second['order']
    assert not audit_world_history(result.history)
    assert result.state['knowledge']['a:'+fid]['status'] == 'suspected'
    assert result.state['knowledge']['b:'+fid]['source_event_id'] == second['id']
    payload['scene_steps'][0]['claims'][0]['fact_id'] = 'another'
    assert len(interpret(snap['world_state'],payload).history['events']) == 1


@pytest.mark.parametrize('bad_step', [False, True])
def test_stale_listener_does_not_erase_other_perceptions(bad_step):
    snap = initial()
    news = dict(fact=dict(text='В субботу состоится экзамен.'),perceived_by=['a','b'],
                expected_revisions={'a':0,'b':42})
    steps = [information(news,dict(fact=dict(text='Билет остаётся у секретаря.'),perceived_by=['b']))]
    if bad_step: steps.insert(0,dict(kind='broken'))
    payload = dict(scene_steps=steps)
    original = deepcopy(payload)
    result = interpret(snap['world_state'],payload)
    assert payload == original and not audit_world_history(result.history)
    event, = result.history['events']
    exam, ticket = event['fact_ids']
    assert set(result.state['knowledge']) == {'a:'+exam,'b:'+ticket}
    assert [c['perceived_by'] for c in event['information_source']['claims']] == [['a'],['b']]
    assert any(w.get('recipient_id')=='b' and w['code']=='knowledge_revision_conflict' for w in result.warnings)
    news.update(perceived_by=['b'],expected_revisions={'b':42})
    rejected = interpret(snap['world_state'],dict(scene_steps=[information(news)]))
    assert not rejected.history['events'] and not rejected.state['knowledge']


def test_bad_address_and_witness_do_not_destroy_known_recipients():
    snap = initial()
    steps = [dict(kind='occurrence',actor_ids=['b'],witnesses=['a','missing'],text='Дверь распахнулась.'),
             information(dict(fact=dict(text='Запасной вход открыт.'),perceived_by=['a','missing']),
                         target_ids=['missing','a'], source_actor_id='b',medium='conversation')]
    result = interpret(snap['world_state'],dict(scene_steps=steps))
    assert [e['witnesses'] for e in result.history['events']] == [['a'],['a']]
    assert result.history['events'][1]['target_ids'] == ['a']
    assert [row['actor_id'] for row in result.state['knowledge'].values()] == ['a']
    assert {w.get('field') for w in result.warnings} >= {'witnesses','target_ids','perceived_by'}


def test_private_aside_does_not_hide_the_shared_announcement_or_expose_other_claims():
    snap = initial()
    step = information(dict(fact=dict(text='Встреча в среду.'),perceived_by=['a','b']),
                       dict(fact=dict(text='Код сейфа остался прежним.'),perceived_by=['c']),
                       text='Объявил дату и шепнул код сейфа соседу.')
    result = interpret(snap['world_state'],dict(scene_steps=[step]))
    snap['world_state'] = result.state
    before = deepcopy(result.history)
    messages = prompt(snap,result.history)
    event, = block(messages,'Недавняя история / GM-only')
    assert event['fact_ids'] == [block(messages,'Знания POV')[0]['fact_id']]
    assert event['witnesses'] == ['a','b']
    assert 'Встреча в среду.' in str(messages) and 'сейфа' not in str(messages)
    assert len(result.history['events'][0]['fact_ids']) == 2 and result.history == before


@pytest.mark.parametrize('reply', ['Она подумает о заявлении.', 'Она не поедет к морю.'])
def test_listener_recalls_the_message_without_the_narrators_aside(reply):
    snap = initial()
    step = information(dict(text=reply, perceived_by=['a']), source_actor_id='b',
                       text=reply + ' О письме брату она умолчала.')
    result = interpret(snap['world_state'], dict(scene_steps=[step]))
    snap['world_state'] = result.state
    before = deepcopy(result.history)
    messages = prompt(snap, result.history)
    event, = block(messages, 'Недавняя история / GM-only')
    assert event['text'] == reply and 'брату' not in str(messages)
    assert event['information_source']['actor_id'] == 'b'
    assert event['id'] == before['events'][0]['id']
    assert before['events'][0]['text'] == step['text'] and result.history == before


def test_learning_a_fact_later_does_not_reveal_the_private_exchange():
    snap = initial()
    step = information(dict(text='Выезд в среду.', perceived_by=['b']), source_actor_id='c',
                       text='На закрытом совете договорились о выезде в среду.')
    result = interpret(snap['world_state'], dict(scene_steps=[step]))
    snap['world_state'] = state = result.state
    fid, = state['facts']
    state['knowledge']['a:'+fid] = Knowledge(actor_id='a',fact_id=fid).model_dump()
    messages = prompt(snap, result.history, 'Когда выезд?')
    assert block(messages, 'Знания POV')[0]['fact_id'] == fid
    assert 'Выезд в среду.' in str(messages)
    assert 'закрытом совете' not in str(messages)
    assert result.history['events'][0]['id'] not in str(messages)


def test_missing_claim_does_not_break_the_thread_link_to_a_valid_disclosure():
    snap = initial()
    step = information(dict(fact=dict(text='Воду отключат.'), perceived_by=['a']),
                       dict(fact_id='missing', perceived_by=['b']),id='notice')
    result = interpret(snap['world_state'],dict(scene_steps=[step],
        thread_changes=[dict(id='case',description='Отключение воды.',source_event_id='notice')]))
    event, = result.history['events']
    thread = result.state['threads']['case']
    assert thread['source_event_id'] == event['id']
    assert thread['discovered_by'] == event['witnesses'] == ['a']
    assert len(result.state['knowledge']) == 1
    assert any(w.get('action')=='skip_claim' and w['claim_index']==1 for w in result.warnings)


def test_extraction_explains_how_to_record_an_agreed_meeting():
    messages = prompt(initial(), {}, 'Встречаемся завтра в девять.', extraction_text='Сосед согласился.')
    rules = messages[0]['content']
    assert all(s in rules for s in ('scheduled_event_changes', 'assertion=agreed', 'player_assertion=explicit_choice', 'player_evidence'))
    props = block(messages, 'JSON Schema')['properties']
    meeting = props['scheduled_event_changes']['items']['properties']
    assert 'player_assertion=explicit_choice' in meeting['player_evidence']['description']
    dimensions = props['relationship_changes']['items']['properties']['dimensions']
    assert 'social_relation_changes' in dimensions['description']
    assert 'player_evidence' in block(messages, 'Текущий ввод')['player_decisions']
    assert 'player_decisions' not in block(prompt(initial(), {}), 'Текущий ввод')


@pytest.mark.parametrize('quote,accepted', [('«Идём вместе»', True), ('«Идём порознь»', False),
                                            ('« »', False), ('«Идём вместе', False)])
def test_local_agreement_preserves_player_words_inside_extraction_quotes(quote, accepted):
    state = initial()['world_state']
    record = dict(id='walk', description='Прогулка', character_ids=['a','b'],
                  temporal=dict(day_offset=1), assertion='agreed', evidence='Условились.',
                  player_assertion='explicit_choice', player_evidence=quote)
    result = interpret(state, dict(scheduled_event_changes=[record]))
    assert ('walk' in result.state['scheduled_events']) is accepted


def test_local_recurring_schedule_can_change_without_assigning_a_calendar_day():
    from backend.runtime_v3.calendar import scheduled_boundary
    state = initial()['world_state']
    record = dict(id='walk',description='Прогулка',character_ids=['a','b'],
                  condition='Одно воскресенье в месяц',temporal=dict(day_period='morning'),
                  assertion='agreed',evidence='Условились.',player_assertion='explicit_choice',
                  player_evidence='Идём вместе')
    first = interpret(state, dict(scheduled_event_changes=[record]))
    plan = first.state['scheduled_events']['walk']
    assert plan['status']=='pending' and scheduled_boundary(first.state,plan) is None
    updated = dict(record, assertion='rescheduled', condition='Две субботы в месяц')
    second = interpret(first.state, dict(scheduled_event_changes=[updated]))
    assert second.state['scheduled_events']['walk']['condition'] == updated['condition']
    assert record['temporal'] == {'day_period':'morning'}


def test_off_camera_belief_reaches_only_extraction_for_the_named_actor():
    snap = initial()
    state = snap['world_state']
    state['facts']['key'] = Fact(id='key',text='Дубликат ключа остался у дворника.',visibility='secret').model_dump()
    state['knowledge']['c:key'] = Knowledge(actor_id='c',fact_id='key',revision=3).model_dump()
    name = next(c['name'] for c in snap['character_cards'] if c['id']=='c')
    query = 'У кого дубликат ключа?'
    assert 'остался у дворника' not in str(prompt(snap,{},query))
    unrelated = prompt(snap,{},query,extraction_text='Сосед пожал плечами.')
    assert 'остался у дворника' not in str(unrelated)
    extraction = prompt(snap,{},query,extraction_text=name+' вспомнил про дубликат ключа.')
    current = block(extraction,'Текущее состояние / GM-only')
    assert 'key' in current['facts'] and 'c' not in current['camera']['present_character_ids']
    assert current['facts']['key']['knowledge'] == {'c':dict(status='known',revision=3)}
    assert current['knowledge'] == []
    assert 'остался у дворника' not in str(prompt(snap,{},query))


def test_thread_audience_is_explicit_and_never_derived_from_cast():
    snap = initial()
    result = interpret(snap['world_state'],dict(thread_changes=[
        dict(id='pier',description='Ремонт причала',perceived_by=['a','missing'],character_ids=['b']),
        dict(id='hidden',description='Закрытая линия',character_ids=['a'])]))
    assert result.state['threads']['pier']['discovered_by'] == ['a']
    assert result.state['threads']['hidden']['discovered_by'] == []
    assert result.history['events'][0]['id'] == result.state['threads']['pier']['source_event_id']
    assert not result.state['knowledge']
    assert any(w['code']=='invalid_thread_recipient' for w in result.warnings)
    messages = prompt(dict(snap,world_state=result.state),result.history,'Ремонт причала. Закрытая линия.')
    assert block(messages,'Director / GM-only')['thread_ids'] == ['pier']
    assert 'Закрытая линия' not in str(block(messages,'Текущее состояние / GM-only'))


def test_completed_contact_is_remembered_but_not_turned_into_knowledge():
    snap = initial()
    result = interpret(snap['world_state'],dict(scene_steps=[
        dict(kind='interaction',actor_id='b',target_ids=['a'],outcome='completed',text='Отдал книгу.'),
        dict(kind='interaction',actor_id='a',target_ids=['b'],outcome='deferred',text='Ответ отложен.')]))
    snap['world_state'] = result.state
    messages = prompt(snap,result.history)
    events = block(messages,'Недавняя история / GM-only')
    assert [e['interaction_outcome'] for e in events] == ['completed','deferred']
    assert events[1]['participants']==['a'] and events[1]['target_ids']==[]
    assert any(w.get('action')=='omit_unreached_targets' for w in result.warnings)
    assert not result.state['knowledge'] and all(not e['witnesses'] for e in events)
    extraction = prompt(snap,result.history,extraction_text='Смотрю на книгу.')
    rows = block(extraction,'Текущее состояние / GM-only')['chronology_events']
    assert [e['interaction_outcome'] for e in rows] == ['completed','deferred']
    assert all('minute' not in e for e in rows)
    assert extraction.selection['sections']['history_events']['included'] == 2


def test_interval_keeps_last_visible_action_under_competing_older_matches():
    snap = initial()
    snap['world_state']['meta']['turn_id'] = 40
    camera = snap['world_state']['camera']
    camera.update(pov_actor_id='a', subject_id='a', mode='observer', controlled_actor_id=None)
    old = dict(text='Поездка в город. ' * 14, turn_id=36, witnesses=['a'], participants=['a','b'])
    events = [dict(old, id=f'old{i}') for i in range(24)]
    events += [dict(old, id='last', text='Я вернулся домой.', turn_id=40, witnesses=[], participants=['a'],
                    movement_assertion='completed_arrival', player_observed=True),
               dict(old, id='hidden', turn_id=40, participants=['b'], witnesses=['b'])]
    messages = build_context(snap, [], 'Поездка в город.', 'background', 65536, 4096,
                             interval_author_rules='Продолжи историю.', world_history=dict(events=events))
    selected = {e['id'] for e in block(messages, 'Недавняя история / GM-only')}
    assert 'last' in selected and 'hidden' not in selected and len(selected) < len(events)


def test_knowledge_keeps_acquisition_order_independent_of_recall_rank():
    snap = initial()
    state = snap['world_state']
    state['meta']['turn_id'] = 35
    for fid, text, turn in [('returned','Ключ вернули владельцу.',6),('given','Ключ передали на хранение.',5)]:
        state['facts'][fid] = Fact(id=fid,text=text,character_ids=['a']).model_dump()
        state['knowledge']['a:'+fid] = Knowledge(actor_id='a',fact_id=fid,source_turn=turn).model_dump()
    rows = block(prompt(snap, {}, 'Ключ вернули владельцу?'), 'Знания POV')
    assert [(row['fact_id'], row['learned_turn']) for row in rows] == [('given',5),('returned',6)]
    assert 'learned_turn' not in state['knowledge']['a:given']


def test_synchronous_observation_with_explicit_zero_offset_is_not_day_one():
    world = initial()['world_state']
    world['meta']['world_time'] = 526620
    result = interpret(world, dict(scene=dict(elapsed_minutes=0), scene_steps=[
        dict(kind='occurrence', actor_ids=['b'], text='Открыла журнал.', minute=0)]))
    assert result.history['events'][0]['minute'] == 526620
    assert result.state['meta']['world_time'] == 526620


def test_nearby_weekdays_are_available_without_a_scheduled_event():
    snap = initial()
    state = snap['world_state']
    state['meta'].update(world_time=2*1440, calendar=dict(start_minute=0, start_date='2028-10-21', start_weekday=5))
    assert block(prompt(snap, {}), 'Текущий ввод')['recent_weekdays'] == {
        '2028-10-21':'суббота','2028-10-22':'воскресенье','2028-10-23':'понедельник'}
    upcoming = block(prompt(snap, {}), 'Текущий ввод')['next_weekdays']
    assert len(upcoming)==7 and upcoming['2028-10-28']=='суббота'
    assert 'information' in block(prompt(snap, {}, extraction_text='Собеседник повторил услышанное.'), 'Текущий ввод')


def test_scene_partner_remembers_call_before_pov_switch_under_fact_pressure():
    snap = initial()
    state = snap['world_state']
    state['meta']['turn_id'] = 35
    for i in range(32):
        fid = f'old_{i}'
        state['facts'][fid] = Fact(id=fid,text=f'Документы мастерской {i}',character_ids=['a','b']).model_dump()
        for actor in 'ab':
            state['knowledge'][actor+':'+fid] = Knowledge(actor_id=actor,fact_id=fid,source_turn=1).model_dump()
    state['facts']['call'] = Fact(id='call',text='Отец сам позвонил из роддома.',visibility='secret',
                                  character_ids=['b']).model_dump()
    state['knowledge']['b:call'] = Knowledge(actor_id='b',fact_id='call',source_turn=28).model_dump()
    messages = prompt(snap, {}, 'Документы мастерской')
    facts = block(messages,'Текущее состояние / GM-only')['facts']
    assert len(facts) <= 24 and facts['call']['known_by'] == ['b']
    assert all(row['fact_id'] != 'call' for row in block(messages,'Знания POV'))


def test_experiences_from_one_advance_recall_witnessed_result_before_an_old_plan():
    from backend.runtime_v3.models import PersonalityProfile, DevelopmentEvidence
    snap = initial()
    state = snap['world_state']
    state['meta'].update(turn_id=19,world_time=9000)
    rows = [('Пересдача назначена в понедельник.', ['a'], 'experience'),
            ('Пересдачу сдала на четыре.', ['a'], 'turning_point'),
            ('Пересдачу обсуждали тайно с братом.', [], 'turning_point')]
    rows.extend([('После работы помогала дома.', ['a'], 'experience')]*5)
    profile = PersonalityProfile().model_dump()
    for i,(meaning,witnesses,kind) in enumerate(rows):
        profile['evidence'][str(i)] = DevelopmentEvidence(id=str(i), source_event_id='e'+str(i),
            minute=i*1000, source_turn=18, kind=kind, meaning=meaning, evidence=meaning, witnesses=witnesses).model_dump()
    state['characters']['b']['personality'] = profile
    messages = prompt(snap, {}, 'Что было после пересдачи?')
    experience = block(messages,'Наблюдавшийся опыт / по владельцу')['b']
    assert len(experience)<=3
    assert any(e['meaning']==rows[1][0] and 'date' in e for e in experience)
    assert rows[2][0] not in str(messages)


def test_fact_in_narration_shows_only_current_visible_recipients_and_certainty():
    snap = initial()
    state = snap['world_state']
    state['facts']['number'] = Fact(id='number',text='Номер обращения 217.',visibility='secret').model_dump()
    for cid, status in (('a','known'), ('b','suspected'), ('c','known')):
        state['knowledge'][cid+':number'] = Knowledge(actor_id=cid, fact_id='number', status=status).model_dump()
    before = deepcopy(state)
    messages = prompt(snap, {}, 'Номер обращения?', target_context_budget=100)
    fact = block(messages,'Текущее состояние / GM-only')['facts']['number']
    assert fact['known_by'] == ['a'] and fact['suspected_by'] == ['b']
    assert str(messages).count('Номер обращения 217.') == 1
    extraction = prompt(snap, {}, 'Номер обращения?', extraction_text='Номер обращения 217.')
    assert 'known_by' not in block(extraction,'Текущее состояние / GM-only')['facts']['number']
    assert state == before


def test_new_plan_keeps_its_weekday_in_next_turn_across_month_boundary():
    from backend.runtime_v3.models import ScheduledEvent
    snap = initial()
    state = snap['world_state']
    state['meta'].update(turn_id=132,world_time=0,calendar=dict(start_minute=0,start_date='2030-06-23',start_weekday=6))
    state['scheduled_events']['exam'] = ScheduledEvent(
        id='exam',description='Пересдача',character_ids=['b'],source_turn=132,commitment=True,
        temporal=dict(date='2030-07-08',time='10:00')).model_dump()
    messages = prompt(snap,{},'Открываю календарь.')
    assert block(messages,'Текущий ввод')['calendar_weekdays']['2030-07-08']=='понедельник'
    assert 'appointments' not in block(messages,'Текущий ввод')
    state['scheduled_events']['exam']['character_ids'].append('a')
    ordinary = block(prompt(snap,{},'Открываю календарь.'),'Текущий ввод')
    assert 'chapter_title' not in ordinary['response_format']
    assert ordinary['appointments'] == [
        dict(plan='Пересдача',date='2030-07-08',weekday='понедельник',time='10:00')]
    assert 'exam' not in block(messages,'Director / GM-only').get('due_event_ids',[])
    state['meta']['turn_id'] = 134
    extraction = prompt(snap, {}, 'Сверяю расписание.', extraction_text='Исправила запись на десятое июля.')
    assert 'exam' in {e['id'] for e in block(extraction,'Текущее состояние / GM-only')['scheduled_events']}
    assert 'rescheduled' in block(extraction,'Текущий ввод')['calendar_updates']


def test_annual_inspection_has_this_years_weekday_without_an_invented_clock():
    from backend.runtime_v3.models import ScheduledEvent
    snap = initial()
    state = snap['world_state']
    state['meta'].update(world_time=0, calendar=dict(start_minute=0, start_date='2027-10-20', start_weekday=2))
    state['scheduled_events']['audit'] = ScheduledEvent(
        id='audit', description='Проверка', character_ids=['a'], temporal=dict(date='2027-10-26')).model_dump()
    messages = prompt(snap, {}, 'Проверка')
    events = block(messages, 'Текущее состояние / GM-only')['scheduled_events']
    assert block(messages, 'Текущий ввод')['calendar_weekdays'] == {'2027-10-26': 'вторник'}
    window = next(e for e in events if e['id']=='audit')['temporal_projection']
    assert (window['date'], window['weekday_name']) == ('2027-10-26', 'tuesday')
    assert window['precision'] == 'day' and window['exact_time'] is None
    assert 'temporal_projection' not in state['scheduled_events']['audit']


@pytest.mark.parametrize('subjects,extra,applied', [(['b'],{},True),(['a','b'],{},False),
                                                   (['b'],dict(life_status='dead'),False)])
def test_finding_identifies_one_subject_never_its_other_readers(subjects, extra, applied):
    state = initial()['world_state']
    fact = dict(id='result',text='Обследование завершено.',visibility='secret',story_secret=True,
                character_ids=['a','b'],secret_subject_ids=subjects,secret_keeper_ids=['a','b'])
    row = dict(id='finding',fact_id='result',reproductive_capability='can_become_pregnant',**extra)
    result = interpret(state,dict(facts=[fact],life_changes=[row]))
    assert (result.state['characters']['b']['reproductive_capability']=='can_become_pregnant') == applied
    assert result.state['characters']['b']['life_status'] == state['characters']['b']['life_status']
    assert result.state['characters']['a']['reproductive_capability'] == state['characters']['a']['reproductive_capability']


@pytest.mark.parametrize('kind', ['partner','engaged'])
@pytest.mark.parametrize('evidence,accepted', [
    ('«Идём вместе». Собеседник согласился.', True),
    ('«месте». Собеседник согласился.', False),
    ('«Пока не готов». Другой участник согласился.', False),
])
def test_established_relationship_can_cite_current_player_in_its_own_evidence(kind,evidence,accepted):
    state = initial()['world_state']
    row = dict(kind=kind, source_id='a', target_id='b', perceived_by=['a','b'],
               assertion='established', evidence=evidence)
    after = interpret(state, dict(social_relation_changes=[row])).state
    assert any(r['kind']==kind for r in after['objective_relations'].values()) == accepted
    assert not interpret(state, dict(social_relation_changes=[dict(row,player_evidence='Чужие слова')])).state['objective_relations']


def test_proposal_alone_does_not_create_an_engagement():
    state = initial()['world_state']
    result = interpret(state, dict(scene_steps=[dict(kind='interaction', actor_id='a', target_ids=['b'],
        text='Сделал предложение. Ответа пока нет.', outcome='completed')]))
    assert result.state['objective_relations']==state['objective_relations']


def test_extraction_distinguishes_conditional_marriage_input_from_completed_scene():
    messages = prompt(initial(), {}, 'Если она согласна, расписываюсь.',
                      extraction_text='Регистратор задал вопрос и ждёт.')
    relation = block(messages,'JSON Schema')['properties']['social_relation_changes']['items']
    assert 'spouse — когда брак заключён в completed_narrative' in relation['description']
    assert 'граница событий' in block(messages, 'Текущий ввод')['player_decisions']


def test_gm_has_a_pregnancy_clock_without_broadcasting_it_to_the_cast():
    from test_reproduction import conceive, snap
    state = conceive().state
    pregnancy, = state['pregnancies'].values()
    messages = prompt(snap(state), {})
    clock, = block(messages, 'Беременность / GM-only')['processes']
    assert clock['actor_id']=='a' and not clock['known_by'] and clock['due']
    assert clock['days_until_due'] == 1
    assert 'pregnancies' not in block(messages, 'Текущее состояние / GM-only')
    assert pregnancy['children'][0]['id'] not in str(messages)
    state['camera'].update(controlled_actor_id='c',present_character_ids=['c'])
    assert 'Беременность / GM-only' not in str(prompt(snap(state), {}))


def test_personal_finding_only_reaches_explicit_recipient():
    state = initial()['world_state']
    row = dict(id='b',reproductive_capability='can_become_pregnant',perceived_by=['b'])
    result = interpret(state,dict(life_changes=[row]))
    notice, = result.state['knowledge'].values()
    assert notice['actor_id']=='b' and notice['status']=='known'
    assert result.state['facts'][notice['fact_id']]['visibility']=='secret'
    assert not result.state['characters']['b']['life_fact_id']


def test_unmatched_calendar_receipt_keeps_the_cafe_and_the_meeting():
    state = initial()['world_state']
    delta = dict(locations=[dict(id='cafe', name='Кафе у порта')],
                 scene_steps=[dict(kind='occurrence', text='Познакомились в кафе.',
                                   actor_ids=['a','b'], location_id='cafe')],
                 scheduled_event_changes=[dict(id='unknown', location_id='cafe', assertion='occurred',
                                               status='resolved', evidence='Встретились.')])
    result = interpret(state, delta)
    assert 'cafe' in result.state['locations']
    assert any(e['text']=='Познакомились в кафе.' for e in result.history['events'])
    assert result.state['scheduled_events'] == state['scheduled_events']
    assert any(w['code']=='unknown_occurrence_plan' for w in result.warnings)


def test_arrival_in_new_town_without_a_parent_location():
    world = initial()['world_state']
    place = dict(id='station', name='Вокзал', parent_id=None, evidence='Она вышла на вокзале.')
    result = interpret(world, dict(locations=[place], scene_steps=[
        dict(kind='movement', actor_ids=['b'], endpoint='station')]))
    assert result.state['locations']['station']['parent_id'] is None
    assert result.state['characters']['b']['location_id'] == 'station'


def test_hidden_history_cannot_spend_the_budget_or_leave_director_ids():
    snap = initial()
    snap['world_state']['meta']['turn_id'] = 40
    event = dict(id='door',text='Затвор сломан.',turn_id=2,witnesses=['a'],participants=['b'],evidence='x'*12000)
    hidden = [dict(event,id=f'hidden{i}',witnesses=['b'],turn_id=40,evidence='') for i in range(24)]
    history = dict(events=[event,*hidden])
    messages = prompt(snap,history,'Проверяю затвор.',target_context_budget=100)
    assert [e['id'] for e in block(messages,'Недавняя история / GM-only')] == ['door']
    assert block(messages,'Director / GM-only')['recent_event_ids'] == ['door']
    assert len(event['evidence']) == 12000


@pytest.mark.parametrize('present',[['a','b'],['a']])
def test_recent_knowledge_and_observed_actor_keep_their_owners(present):
    snap = initial()
    state = snap['world_state']
    state['camera'].update(mode='observer',pov_actor_id='b',subject_id='b',present_character_ids=present)
    for cid in ('a','b'):
        state['facts'][cid] = Fact(id=cid,text='Новая улика '+cid,visibility='secret').model_dump()
        state['knowledge'][cid+':'+cid] = Knowledge(actor_id=cid,fact_id=cid,source_turn=0).model_dump()
    messages = prompt(snap,{})
    assert [k['actor_id'] for k in block(messages,'Знания POV')] == ['b']
    assert [k['actor_id'] for k in block(messages,'Знания действующих персонажей / GM-only')] == ['a']
    assert messages.selection['knowledge']['POV'] == 1
    assert block(messages,'ContextScope / GM-only')['present_actor_ids'] == present


def test_named_followup_to_chapter_includes_speaker_without_granting_presence():
    from backend.runtime_v3.scope import RelevanceResolver
    snap = initial()
    state = snap['world_state']
    state['camera']['present_character_ids'] = ['a']
    next(c for c in snap['character_cards'] if c['id']=='b')['name']='Мира Власова'
    state['characters']['b']['display_name']='Мира Власова'
    state['facts']['key']=Fact(id='key',text='Ключ от сарая.',visibility='secret',character_ids=['a','b']).model_dump()
    state['knowledge']['b:key']=Knowledge(actor_id='b',fact_id='key').model_dump()
    views=[dict(kind='long_term',assistant_text='Мира вошла с термосом.')]
    query='Мира, где ключ?'
    scope=RelevanceResolver().resolve(snap,query,views,version=11)
    assert scope.present_actor_ids=={'a'} and scope.active_actor_ids=={'b'}
    assert scope.knowledge_ids==['b:key'] and 'a:key' not in state['knowledge']
    assert not RelevanceResolver().resolve(snap,'Где ключ?',views,version=11).active_actor_ids


def test_distinctive_word_in_long_question_recalls_shared_event_among_routine_news():
    snap=initial()
    state=snap['world_state']
    state['meta']['turn_id']=100
    state['camera']['present_character_ids']=['a','b']
    for i in range(60):
        fid='memory_'+str(i)
        state['facts'][fid]=Fact(id=fid,visibility='secret',character_ids=['a','b'],
            text='У реки ребёнок сделал первые шаги.' if i==59 else f'Летом разбирали бумаги, листок {i}.').model_dump()
        for cid in ('a','b'):
            state['knowledge'][cid+':'+fid]=Knowledge(actor_id=cid,fact_id=fid,source_turn=9 if i==59 else 99).model_dump()
    messages=prompt(snap,{},'Оставим этот листок, уберём бумаги. Помнишь, мы летом были у реки?')
    facts=block(messages,'Текущее состояние / GM-only')['facts']
    assert len(facts)<=24 and set(facts['memory_59']['known_by'])=={'a','b'}


def test_family_story_recalls_first_known_account_alongside_recent_retellings():
    snap=initial()
    state=snap['world_state']
    state['meta']['turn_id']=100
    for i in range(50):
        fid=f'family_{i}'
        text = ('Аня сама нарисовала паром, и Мира убрала рисунок в папку.' if i==0
                else f'Показали рисунок друзьям, запись {i}.')
        state['facts'][fid]=Fact(id=fid,visibility='secret',text=text).model_dump()
        state['knowledge']['a:'+fid]=Knowledge(actor_id='a',fact_id=fid,status='known',source_turn=1 if i==0 else 99).model_dump()
    query = 'Хочу показать друзьям самый первый рисунок из семейной папки.'
    facts=block(prompt(snap,{},query),'Текущее состояние / GM-only')['facts']
    assert 'family_0' in facts and 1 < len(facts) <= 24
    del state['knowledge']['a:family_0']
    assert 'family_0' not in block(prompt(snap,{},query),'Текущее состояние / GM-only')['facts']


def test_a_recalled_answer_keeps_the_rest_heard_by_the_same_listener():
    snap=initial()
    state=snap['world_state']
    state['meta']['turn_id']=100
    for i in range(40):
        fid=f'information-fact_{i}'
        text = ['Синий карандаш лежал рядом с рисунком.', 'Механик слушал мотор.',
                'За дверью говорили о тайнике.'][i] if i<3 else f'Карандаш номер {i}.'
        state['facts'][fid]=Fact(id=fid,visibility='secret',text=text).model_dump()
        actor='c' if i==2 else 'a'
        state['knowledge'][actor+':'+fid]=Knowledge(actor_id=actor,fact_id=fid,status='known',
            source_event_id='talk' if i<3 else 'event'+str(i),source_turn=5 if i<3 else 99).model_dump()
    facts=block(prompt(snap,{},'Помнишь синий карандаш?'),'Текущее состояние / GM-only')['facts']
    assert 'information-fact_1' in facts and 'information-fact_2' not in facts and len(facts)<=24


def test_hidden_facts_do_not_displace_a_witnessed_topic():
    snap = initial()
    state = snap['world_state']
    for i in range(30):
        state['facts'][str(i)] = Fact(id=str(i),text='Маяк зажёгся.',visibility='secret').model_dump()
    state['facts']['visible'] = Fact(id='visible',text='Маяк погас.',visibility='secret').model_dump()
    state['knowledge']['a:visible'] = Knowledge(actor_id='a',fact_id='visible').model_dump()
    messages = prompt(snap,{},'Проверяю маяк.')
    assert list(block(messages,'Текущее состояние / GM-only')['facts']) == ['visible']
    assert block(messages,'Знания POV')[0]['fact_id'] == 'visible'


def test_older_job_keeps_its_known_outcome_among_many_later_jobs():
    from backend.runtime_v3.models import NarrativeRole
    snap = initial()
    state = snap['world_state']
    state['meta']['world_time'] = 100
    for i in range(12):
        fid = f'job{i}'
        state['facts'][fid] = Fact(id=fid,text='Запись о работе.').model_dump()
        state['knowledge']['a:'+fid] = Knowledge(actor_id='a',fact_id=fid).model_dump()
        state['roles'][fid] = NarrativeRole(id=fid,actor_id='b',kind='employment',
            title='Архивариус' if not i else 'Консультант',status='closed',
            since=i,until=i+1,outcome='ended',fact_id=fid,closure_fact_id=fid).model_dump()
    current = block(prompt(snap,{},'Он всё ещё архивариус?'),'Текущее состояние / GM-only')
    roles = current['residence_role_knowledge']['a']['roles']
    assert len(roles)==8 and roles[0]['label']=='Архивариус' and roles[0]['status']=='closed'
    assert not current['residence_role_knowledge']['b']['roles']


def test_archived_source_is_read_only_from_the_selected_history(tmp_path):
    repo = Repository(tmp_path/'memory.sqlite')
    snap = initial()
    result = interpret(snap['world_state'],dict(scene_steps=[information(
        dict(fact=dict(text='Запасной выход открыт.'),perceived_by=['a']),text='Записка привратника.')]))
    snap['world_state'] = result.state
    snap['world_state']['meta']['turn_id'] = 100
    original = result.history['events'][0]
    with repo.connect() as db:
        head = append_history(db,None,result.history)
        sibling = append_history(db,None,dict(events=[dict(original,text='Другая ветка.')]))
        for _ in range(70): head = append_history(db,head,{})
        history, warnings = read_history(db,head)
    assert not warnings and not history['events']
    assert event_reader(repo,sibling)([original['id']])[0]['text'] == 'Другая ветка.'
    history['_event_query'] = event_reader(repo,head)
    assert history['_event_query']([original['id']])[0]['text'] == 'Записка привратника.'
    messages = prompt(snap,history,'Проверяю запасной выход.')
    assert 'Другая ветка.' not in str(messages)
    projected, = block(messages,'Недавняя история / GM-only')
    assert projected['id'] == original['id'] and projected['text'] == 'Запасной выход открыт.'
    assert 'Записка привратника.' not in str(messages)
    assert messages.selection['sections']['history_events'] == dict(selected=1,included=1,total=1)


def test_persisted_thread_and_contact_reach_the_next_prompt_and_rollback(game):
    repo, sid = game
    before = repo.get_snapshot(sid)['world_state']
    actor = before['camera']['controlled_actor_id']
    friend = next(cid for cid in before['characters'] if cid != actor)
    changes = dict(thread_changes=[dict(id='parcel',description='Возврат посылки',
                    character_ids=[actor,friend],perceived_by=[actor])],
                   scene_steps=[dict(kind='interaction',actor_id=friend,target_ids=[actor],
                                     outcome='completed',text='Вручил посылку.')])
    first = play(repo,sid,'Ему вернули посылку.',json.dumps(changes))
    assert first['status']=='saved',first['error']
    repo = Repository(repo.path)
    assert repo.get_snapshot(sid)['world_state']['threads']['parcel']['discovered_by'] == [actor]
    following = play(repo,sid,'Они вышли.', '{}')
    assert following['status']=='saved',following['error']
    messages = json.loads(following['context_json'])
    events = block(messages,'Недавняя история / GM-only')
    assert any(e.get('interaction_outcome')=='completed' and e['text']=='Вручил посылку.' for e in events)
    repo.rollback_last(sid)
    repo.rollback_last(sid)
    assert repo.get_snapshot(sid)['world_state'] == before
