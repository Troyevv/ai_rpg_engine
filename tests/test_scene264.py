"""Extraction/11 controls use the ordinary persistence and planning paths."""
import json
from copy import deepcopy
from unittest.mock import patch

import pytest

import engine
from backend.repositories.preparation import Repository
from backend.runtime_v3.calendar import commitment_view
from backend.runtime_v3.consequences import resolve_consequences
from backend.runtime_v3.long_term import plan
from backend.runtime_v3.models import ScheduledEvent
from backend.runtime_v3.player_actions import resolver_options
from backend.runtime_v3.resolver import StateResolver
from backend.runtime_v3.time_skip import TimeSkipRequest, plan_skip
from backend.services.provider_attempt import identity
from test_published_narrative263 import CONFIG, game
from test_life_social import state, snapshot

pytestmark = pytest.mark.extraction_current


def apply(world, proposal, turn=1):
    return StateResolver(world, 'Закончилась встреча.', 'Идём вместе.', turn_id=turn,
                         **resolver_options(world, 'Идём вместе.', contract_version=11)).resolve(proposal)


def interpret(world, proposal):
    return resolve_consequences(proposal, world, 'Закончилась встреча.', 1, [],
                                lambda raw: apply(world, raw), version=11)[1]


def test_initiative_hints_belong_to_the_author_without_an_action_quota():
    from backend.runtime_v3.context import build_context
    from backend.runtime_v3.initiative import recorded_plan
    from test_narrative_choices import initial

    args = (initial(), [], 'Жду.', 'turn', 65536, 4096)
    narrative = build_context(*args)
    hints = recorded_plan(narrative)
    assert hints == narrative.selection['initiative']
    assert hints['optional'] and hints['actors']
    assert 'Introduce new characters, places and events' in narrative[0]['content']
    assert '#68/#69' not in narrative[0]['content']
    assert 'budget' not in hints and 'extra_llm_calls' not in hints
    legacy = recorded_plan(build_context(*args, extraction_contract=10))
    assert legacy['budget'] == 3
    extraction = build_context(*args, extraction_text='Соседка вошла.', initiative_decision=legacy)
    assert 'scene_agency' not in str(extraction)
    assert extraction.selection['initiative'] == legacy


@pytest.mark.parametrize('clock', [dict(elapsed_minutes=3), dict(end_time=dict(day_offset=0, time='05:03'))])
def test_unrelated_error_keeps_relative_route_clock_and_step_ids(clock):
    from test_scene_steps255 import fixture
    world, _ = fixture()
    world['meta']['world_time'] = 300
    steps = [dict(kind='movement', actor_ids=['a'], endpoint=place, minute=minute)
             for place, minute in [('park', 0), ('home', 3)]]
    good = interpret(world, dict(scene_steps=steps, scene=clock))
    damaged = interpret(world, dict(scene_steps=[*steps, dict(kind='movement', actor_ids=['missing'], endpoint='park')],
                                    scene=clock))
    assert [event['minute'] for event in damaged.history['events']] == [300, 303]
    assert damaged.history['movements'] == good.history['movements']
    assert damaged.state == good.state
    assert 'scene_actor_unknown' in {w['code'] for w in damaged.warnings}


def test_multiday_route_with_occurrences_and_relative_arrival_uses_one_clock():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    world['meta']['world_time'] = 522391
    steps = [dict(kind='occurrence', actor_ids=['a'], text='Проверил крепления.', minute=m)
             for m in (0, 1, 2880)]
    steps.append(dict(kind='movement', actor_ids=['a'], endpoint='park', minute=4229))
    result = interpret(world, dict(scene_steps=steps, scene=dict(elapsed_minutes=4229)))
    assert [e['minute'] for e in result.history['events']] == [522391, 522392, 525271, 526620]
    assert result.state['characters']['a']['location_id'] == 'park'


def test_background_extraction_distinguishes_new_stops_from_existing_locations():
    from backend.runtime_v3.context import build_context
    from test_narrative_choices import initial
    args = (initial(), [], '', 'background', 65536, 4096)
    for version in (10, 11):
        context = build_context(*args, extraction_text='Вышла на другой станции.', extraction_contract=version)
        assert ('добавь его в locations' in context[0]['content']) == (version == 11)


def test_farewell_and_departure_keep_redundant_origin_out_of_the_destination():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    steps = [dict(kind='interaction', actor_id='a', target_ids=['b'], text='Позвал в гости.',
                  outcome='completed', location_id='home'),
             dict(kind='movement', actor_ids=['b'], assertion='departure', endpoint=None, location_id='home')]
    result = interpret(world, dict(scene_steps=steps))
    assert len(result.history['events']) == 2
    assert result.state['characters']['b']['location_id'] is None
    assert [w['code'] for w in result.warnings].count('redundant_step_location') == 2
    steps[1]['location_id'] = 'park'
    conflict = interpret(world, dict(scene_steps=steps))
    assert conflict.state['characters']['b']['location_id'] == 'home'
    assert 'scene_schema_invalid' in {w['code'] for w in conflict.warnings}


def test_invalid_scene_and_step_do_not_renumber_the_remaining_events():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    steps = [dict(kind=['movement']), dict(kind='movement', actor_ids=['a'], endpoint='park')]
    result = interpret(world, dict(scene=None, scene_steps=steps))
    reference = interpret(world, dict(scene_steps=[None, steps[1]]))
    assert result.state['characters']['a']['location_id'] == 'park'
    assert result.history['events'] == reference.history['events']
    assert {row['section'] for row in result.warnings} == {'scene', 'scene_steps'}


def test_explicit_correction_only_updates_the_date_reported_by_extraction():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    person = world['characters']['b']
    person.update(birth_date='1982-06-03', birth_date_provenance=dict(source='extraction'))
    correction = dict(id='b',birth_date='2002-06-03',corrects_birth_date='1982-06-03',
                      evidence='В паспорте была ошибка, в свидетельстве указан 2002 год.')
    def update(**kw):
        return interpret(world, dict(character_changes=[dict(correction,**kw)])).state['characters']['b']
    assert update()['birth_date'] == '2002-06-03'
    assert update(corrects_birth_date='1981-06-03')['birth_date'] == '1982-06-03'
    person['birth_date_provenance'] = dict(source='npc_review')
    assert update()['birth_date'] == '1982-06-03'


def test_repeated_fact_projection_uses_only_explicit_claim_recipients():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    fact = dict(id='sister', text='Вера — старшая сестра Анны.')
    proposal = dict(facts=[dict(**fact, visibility='secret', character_ids=['a','b'],
                                knowledge={'a':dict(status='known', revision=1)})],
                    scene_steps=[dict(kind='information', source_actor_id='a', text=fact['text'],
                                      claims=[dict(fact=fact, perceived_by=['b'], assertion='testimony')])])
    original = deepcopy(proposal)
    result = interpret(world, proposal)
    assert proposal == original
    assert list(result.state['knowledge']) == ['b:sister'], result.warnings
    assert result.state['facts']['sister']['visibility'] == 'secret'
    assert any(w.get('code') == 'fact_projection_ignored' for w in result.warnings)


def test_one_bad_listener_preserves_the_utterance_and_named_recipients():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    claim = dict(fact=dict(text='В четверг выходной.'), perceived_by=['b', 'missing', 'b', 'a'],
                 expected_revisions={'missing': 0, 'b': 0}, assertion='rumor')
    payload = dict(scene_steps=[dict(kind='information', claims=[claim])])
    original = deepcopy(payload)
    result = interpret(world, payload)
    assert payload == original
    assert len(result.state['facts']) == len(result.history['events']) == 1
    assert [(k['actor_id'], k['status']) for k in result.state['knowledge'].values()] == [
        ('b', 'suspected'), ('a', 'suspected')]
    assert result.history['events'][0]['information_source']['claims'][0]['perceived_by'] == ['b', 'a']
    assert any(w.get('action') == 'omit_invalid_recipients' for w in result.warnings)
    claim['perceived_by'] = ['missing']
    assert not interpret(world, payload).state['facts']


def test_partial_extraction_reaches_the_next_scene_after_reload(game):
    from test_published_narrative263 import play
    repo, sid = game
    before = repo.get_snapshot(sid)['world_state']
    actor = before['camera']['controlled_actor_id']
    news = 'Библиотека откроется после ремонта в четверг.'
    prose = 'Галина указала на объявление. До четверга двери библиотеки закрыты.'
    response = dict(scene=dict(elapsed_minutes=2), scene_steps=[
        dict(kind=['unknown']),
        dict(kind='information', claims=[dict(fact=dict(text=news), perceived_by=[actor, 'missing'])])])
    first = play(repo, sid, prose, json.dumps(response))
    assert first['status'] == 'saved', first['error']
    fresh = Repository(repo.path)
    after = fresh.get_snapshot(sid)['world_state']
    assert after['meta']['world_time'] == before['meta']['world_time'] + 2
    fid, = [fid for fid, fact in after['facts'].items() if fact['text'] == news]
    assert [r['actor_id'] for r in after['knowledge'].values() if r['fact_id'] == fid] == [actor]
    following = play(fresh, sid, 'Они свернули за угол.', '{}')
    assert following['status'] == 'saved', following['error']
    messages = json.loads(following['context_json'])
    assert prose in [m['content'] for m in messages if m['role'] == 'assistant']
    assert news in str(messages)
    fresh.rollback_last(sid)
    fresh.rollback_last(sid)
    assert fresh.get_snapshot(sid)['world_state'] == before


@pytest.mark.parametrize('visible, observed', [(None, 'b'), (['a', 'c'], 'c')])
def test_observation_without_an_ending_never_moves_the_observed_actor(visible, observed):
    from test_scene_steps255 import fixture
    world, _ = fixture()
    scene = dict(observed_character_ids=[observed])
    if visible:
        scene['visible_character_ids'] = visible
    result = interpret(world, dict(scene=scene))
    assert result.state['camera']['present_character_ids'] == ['a']
    assert result.state['camera']['observed_character_ids'] == [observed]
    assert not result.history['movements']
    assert result.state['characters'][observed]['location_id'] == world['characters'][observed]['location_id']


def test_radio_contact_is_not_a_physical_arrival():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    result = interpret(world, dict(scene=dict(visible_character_ids=['a', 'c'],
        remote_interactions=[dict(actor_id='c', channel='radio')])))
    assert result.state['camera']['present_character_ids'] == ['a']
    assert result.state['camera']['remote_interactions'][0]['actor_id'] == 'c'
    assert result.state['characters']['c']['location_id'] == 'park'
    assert not result.history['movements']


def test_shared_arrival_after_leaving_a_room_restores_the_travelling_party():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    result = interpret(world, dict(scene_steps=[
        dict(kind='movement', actor_ids=['b'], assertion='local_exit'),
        dict(kind='movement', actor_ids=['a','b'], endpoint='park')]))
    assert result.state['camera']['present_character_ids'] == ['a','b']
    assert len(result.history['movements']) == 2


def test_new_witness_is_resolved_with_the_occurrence_after_an_unrelated_error():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    step = dict(kind='occurrence', actor_ids=['a'], witnesses=['lada'], text='Погас свет.')
    result = interpret(world, dict(scene_steps=[step, None], promotions=[dict(id='lada', name='Лада')]))
    assert result.state['characters']['lada']['id'] == 'lada'
    event, = result.history['events']
    assert event['witnesses'] == ['lada']
    assert [w['code'] for w in result.warnings] == ['scene_schema_invalid']


def test_scheduled_inspection_can_start_before_its_end_is_known():
    from backend.runtime_v3.calendar import scheduled_boundary
    world=state()
    now=world['meta']['world_time']
    world['scheduled_events']['audit']=ScheduledEvent(
        id='audit',description='Проверка',character_ids=['a'],temporal=dict(day_offset=0,time='00:00')).model_dump()
    def update(world,assertion):
        return interpret(world,dict(scheduled_event_changes=[
            dict(id='audit',assertion=assertion,evidence='Инспектор открыл журнал.')])).state
    active=update(world,'started')
    event=active['scheduled_events']['audit']
    assert event['started_minute']==now and event['status']=='pending'
    assert scheduled_boundary(active,event) is None
    assert update(active,'ended')['scheduled_events']['audit']['status']=='resolved'


def test_large_npc_dimension_does_not_remove_context_or_independent_change():
    world=state()
    world['relationships'].pop('b:a',None)
    row=dict(source_id='b',target_id='a',context='Не понял условного сигнала.',
             dimensions=dict(fear=55,trust=3),evidence='Переспросил.')
    result=interpret(world,dict(relationship_changes=[row]))
    saved=result.state['relationships']['b:a']
    assert saved['context']==row['context'] and saved['dimensions']=={'trust':3}
    assert any(r['code']=='relationship_step_exceeded' for r in result.warnings)


def test_unresolved_appointment_is_context_across_all_clocks():
    world = state()
    world['meta']['world_time'] = 1080
    world['scheduled_events']['tea'] = ScheduledEvent(
        id='tea', description='Чай', character_ids=['a'], interrupts=False, due_minute=1080).model_dump()
    request = TimeSkipRequest(1080, 1860, source='sleep')
    assert plan_skip(world, request, version=11)['actual_target'] == 1860
    interval = plan(snapshot(world), dict(amount=2, unit='weeks'), version=11)
    assert interval.actual_target == interval.requested_target
    from backend.runtime_v3.long_term import run
    advanced, _, report = run(snapshot(world), dict(amount=2,unit='weeks'), config={'_extraction_contract':11})
    assert advanced['world_state']['meta']['world_time'] == interval.requested_target
    assert advanced['world_state']['scheduled_events']['tea'] == world['scheduled_events']['tea']
    assert report['llm_calls'] == 0
    after = apply(world, {'scene': {'end_time': {'day_offset': 1, 'time': '07:00'}}}).state
    assert after['meta']['world_time'] == 1860
    tea = after['scheduled_events']['tea']
    assert tea == world['scheduled_events']['tea']
    assert commitment_view(after, tea)['temporal_projection']['relevance'] == 'overdue'


def test_one_endpoint_across_publication_extraction_and_reload(game):
    repo, sid = game
    snap = repo.get_snapshot(sid)
    before = snap['world_state']
    start = (before['meta']['world_time'] // 1440 + 1) * 1440 + 553
    before['meta']['world_time'] = start
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?', (json.dumps(snap), sid))
    camera = before['camera']
    origin = camera['location_id']
    dest = next(loc for loc in before['locations'] if loc != origin)
    cast = camera['present_character_ids']
    prose = 'В семь вечера они дошли до сквера.'
    jid = repo.begin_job(sid, 'Идём вместе.', 'turn', CONFIG)

    def stream(**kw):
        stage = identity()['stage']
        if stage == 'remote_initiative':
            yield '{"action":null}'
        elif stage == 'world_simulation':
            yield 'На улице было тихо.'
        elif stage == 'world_simulation_delta':
            yield '{}'
        elif stage == 'narrative':
            yield json.dumps(dict(scene=prose, actions=[], ending=dict(elapsed_minutes=480)))
        elif stage == 'extraction':
            fresh = Repository(repo.path)
            turn = fresh.list_turns(sid)[-1]
            assert turn['assistant_text'] == prose
            assert json.loads(turn['changes_json'])['interpretation'] == 'pending'
            assert fresh.get_snapshot(sid)['world_state']['meta']['world_time'] == start
            yield json.dumps(dict(scene=dict(end_time=dict(day_offset=0,time='19:00'),
                                             ending=dict(location_id=origin,present_ids=cast)),
                                  scene_steps=[dict(kind='movement',actor_ids=cast,endpoint=dest)]))
        else:
            raise AssertionError(stage)

    with patch('engine.chat_stream', side_effect=stream):
        engine.run_job(repo.path, jid, engine.Worker(epoch=0, api_key='offline'))
    assert repo.get_job(jid)['status'] == 'saved', repo.get_job(jid)['error']
    after = Repository(repo.path).get_snapshot(sid)['world_state']
    assert after['meta']['world_time'] == start + 587
    assert after['camera']['location_id'] == dest
    assert all(after['characters'][cid]['location_id'] == dest for cid in cast)
    changes = json.loads(repo.list_turns(sid)[-1]['changes_json'])
    assert 'ending_disagrees_with_route' in {r['code'] for r in changes['interpretation_warnings']}


def test_possession_introduction_uses_completed_occurrence_without_redundant_fact():
    step = dict(id='packed',kind='occurrence',actor_ids=['a','b'],witnesses=['b'],
                text='Вещи из шкафчика забрала Мира.',location_id='home')
    item = dict(item_id='bag',operation='introduce',name='Вещи из шкафчика',kind='пакет',
                updates=dict(holder_id='b',status='available'),expected_revision=0,
                assertion='completed_outcome',significance='continuity_required',transition='established',
                source_event_id='packed',fact_id='collected',evidence=step['text'])
    result = interpret(state(),dict(scene_steps=[step],possession_deltas=[item]))
    bag = result.state['possessions']['bag']
    assert bag['holder_id']=='b' and bag['owner_id'] is None
    assert set(result.state['knowledge']) == {'b:collected'}
    assert result.state['facts']['collected']['text']==step['text']
    invalid = interpret(state(),dict(scene_steps=[step],possession_deltas=[dict(item,source_event_id='absent')]))
    assert not invalid.state['possessions'] and 'collected' not in invalid.state['facts']


def test_death_closes_active_address_and_job_only_for_informed_observers():
    from backend.runtime_v3.residence import visible_social_state
    job = dict(actor_id='b',kind='employment',title='Механик',perceived_by=['a','b','c'])
    house = dict(actor_id='b',location_id='home',perceived_by=['a','b','c'])
    world = apply(state(),dict(role_changes=[job],residence_changes=[house])).state
    result = apply(world,dict(life_changes=[dict(id='b',life_status='dead',perceived_by=['a'])]),2)
    for section in ('residences','roles'):
        row, = result.state[section].values()
        assert row['status']=='closed' and row['outcome']=='death'
        assert visible_social_state(result.state,'a')[section][0]['status']=='closed'
        assert visible_social_state(result.state,'c')[section][0]['status']=='active'


def test_new_employment_with_null_organization_keeps_the_job_and_closes_previous():
    record = dict(actor_id='b', kind='employment', title='Механик', perceived_by=['a','b'])
    first = apply(state(), dict(role_changes=[dict(record,id='old')])).state
    result = apply(first, dict(role_changes=[
        dict(record, id='new', title='Судовой механик', replaces='current', organization_id=None)]),2)
    assert result.state['roles']['old']['status'] == 'closed'
    assert result.state['roles']['new']['organization_id'] is None
    assert result.state['roles']['new']['status'] == 'active'


def test_observers_follow_replaced_and_concurrent_phases():
    from backend.runtime_v3.residence import visible_social_state
    world = state()

    def job(title, **extra):
        return dict(kind='employment', actor_id='b', title=title, perceived_by=['b'], **extra)
    world = apply(world, dict(role_changes=[job('Архивариус')])).state
    result = apply(world, dict(role_changes=[job('Хранитель', replaces='current')],
                               residence_changes=[dict(actor_ids=['a','b'], location_id='home',
                                                       perceived_by=['a','missing'])]), 2)
    assert 'invalid_phase_recipient' in {w['code'] for w in result.warnings}
    world = apply(result.state, dict(role_changes=[job('Лектор')]), 3).state
    known = visible_social_state(world, 'b')
    assert {(r['label'],r['status']) for r in known['roles']} == {
        ('Архивариус','closed'), ('Хранитель','active'), ('Лектор','active')}
    assert not known['residences']
    assert {r['actor_id'] for r in visible_social_state(world,'a')['residences']} == {'a','b'}
    assert visible_social_state(world,'c') == {'residences':[], 'roles':[]}


@pytest.mark.parametrize('ending,accepted', [('Идём вместе.',True),('Идём домой.',False)])
def test_elliptical_marriage_quote_matches_both_ends_of_the_action(ending, accepted):
    from backend.runtime_v3.life import _relation_choice
    from types import SimpleNamespace
    actor = SimpleNamespace(scene_version=11, mode='turn', player_input='Да! Расписываюсь. Идём вместе.')
    assert _relation_choice(actor,dict(kind='spouse',player_evidence='Да! ... '+ending)) is accepted


def test_engagement_and_marriage_cannot_overwrite_the_previous_phase():
    pair = dict(source_id='b', target_id='c', perceived_by=['b','c'])
    first = apply(state(), dict(social_relation_changes=[dict(pair,kind='partner',id='pair')])).state
    result = apply(first, dict(social_relation_changes=[dict(pair,kind='engaged',id='pair')]), 2)
    phases = result.state['objective_relations']
    assert phases['pair'] == first['objective_relations']['pair']
    engagement, = [r for r in phases.values() if r['kind']=='engaged']
    assert engagement['fact_id'] != phases['pair']['fact_id']
    assert any(w['code']=='relation_phase_id_reused' for w in result.warnings)
    married = apply(result.state, dict(social_relation_changes=[dict(pair,kind='spouse',id=engagement['id'])]), 3)
    phases = married.state['objective_relations']
    assert phases[engagement['id']]['outcome'] == 'superseded'
    assert any(r['kind']=='spouse' and r['status']=='active' for r in phases.values())


def test_relation_observer_sees_established_divorce_only():
    from backend.runtime_v3.kinship import visible_relations
    world = state()
    pair = dict(source_id='b', target_id='c')
    world = apply(world, dict(social_relation_changes=[dict(**pair, kind='spouse', perceived_by=['d'])])).state
    world = apply(world, {}, 2).state
    assert next(iter(world['objective_relations'].values()))['status'] == 'active'
    world = apply(world, dict(social_relation_changes=[dict(**pair, kind='divorce', perceived_by=['d'])]), 3).state
    marriage, = world['objective_relations'].values()
    assert marriage['status'] == 'closed'
    assert {row['fact_id'] for row in world['knowledge'].values() if row['actor_id']=='d'} == {
        marriage['fact_id'],marriage['closure_fact_id']}
    assert not visible_relations(world,'a')


def test_assembled_prompts_and_actor_owned_experience():
    from backend.runtime_v3.context import build_context
    from backend.runtime_v3.narrative_frame import AUTHOR_FORMAT, RECORDED_FORMAT
    from backend.services.structured_extraction import request_schema
    from test_narrative_choices import initial
    snap = initial()
    style = 'Короткие диалоги, мягкий юмор.'
    prompts = {'game_system_prompt.md': {'content': style}}
    for turn in range(1,4):
        snap['world_state'] = apply(snap['world_state'], dict(development_evidence=[
            dict(actor_id='b', meaning='Выслушал ученика.', theme='listen', perceived_by=['a'],
                 develops=dict(field='habits',text='Даёт собеседнику договорить.'))]), turn).state
    args = (snap, [], 'Молчу.', 'turn', 65536, 4096)
    narrative = build_context(*args, prompts=prompts)
    extraction = build_context(*args, prompts=prompts, extraction_text='Тимур выслушал ученика.')
    assert AUTHOR_FORMAT in narrative[0]['content'] and style in str(narrative)
    assert 'accepted Runtime involuntary consequences' not in str(narrative)
    assert 'need canonical Condition/Life State' not in str(narrative)
    assert 'End prose/choices' not in str(extraction)
    assert 'Даёт собеседнику договорить.' in str(narrative)
    evidence = next(m for m in narrative if m['content'].startswith('Наблюдавшийся опыт'))
    owners = json.loads(evidence['content'].split('\n',1)[1])
    assert list(owners) == ['b'] and len(owners['b']) == 3
    schema = request_schema(extraction)['properties']
    assert 'end_time' in schema['scene']['properties']
    assert 'closure_fact_id' not in schema['role_changes']['items']['properties']
    assert 'perceived_by' in schema['role_changes']['items']['properties']
    recorded = build_context(*args, extraction_contract=10, prompts=prompts)
    assert json.loads(recorded[-1]['content'].split('\n',1)[1])['response_format'].startswith(RECORDED_FORMAT)
    assert prompts['game_system_prompt.md']['content'] == style


def test_full_experience_survives_for_both_sides_of_a_conversation():
    world = state()
    accounts = {'a':'Предложил помощь. ' * 22, 'b':'Договорилась о встречах. ' * 31}
    for turn in (1,2,3):
        rows = [dict(actor_id=actor,kind='behavior',theme='поддержка',meaning=meaning,
                     develops=dict(field='habits',text='Обсуждает помощь.'))
                for actor,meaning in accounts.items()]
        result = apply(world,dict(development_evidence=rows),turn)
        world = result.state
    for actor,meaning in accounts.items():
        profile = world['characters'][actor]['personality']
        assert [e['meaning'] for e in profile['evidence'].values()] == [meaning]*3
        item, = profile['items'].values()
        assert len(item['source_ids']) == 3


def test_experience_is_remembered_but_does_not_count_as_player_behavior():
    from backend.runtime_v3.personality import recurring_themes
    world = state()
    experience = dict(actor_id='a',theme='поддержка',kind='experience',meaning='Ему предложили помощь.',
                      develops=dict(field='habits',text='Просит о помощи.'))
    for turn in range(1,4):
        world = apply(world,dict(development_evidence=[experience]),turn).state
    profile = world['characters']['a']['personality']
    assert len(profile['evidence']) == 3 and not profile['items']
    assert not any(e['player_owned'] for e in profile['evidence'].values())
    assert not recurring_themes(profile,controlled=True)
    assert recurring_themes(profile,controlled=False) == [dict(theme='поддержка',episodes=3)]


def test_personality_review_uses_distinct_player_turns_and_returns_change_to_author():
    from backend.runtime_v3.context import build_context
    from test_narrative_choices import initial
    snap = initial()
    row = dict(actor_id='a',theme='поддержка',kind='behavior',meaning='Предлагает пойти вместе.')
    for turn in (1,2):
        snap['world_state'] = apply(snap['world_state'],dict(development_evidence=[row]),turn).state
    messages = build_context(snap,[],'Идём вместе.','turn',131072,4096,extraction_text='Они идут вместе.',
                             extraction_contract=11)
    data = json.loads(next(m['content'].split('\n',1)[1] for m in messages if m['content'].startswith('Текущий ввод')))
    assert data['personality_review']['recurring_themes']['a'] == [dict(theme='поддержка',episodes=2)]
    habit = 'Сам предлагает помощь.'
    change = dict(row, develops=dict(field='habits',text=habit))
    result = apply(snap['world_state'],dict(development_evidence=[change]),3)
    profile = result.state['characters']['a']['personality']
    item, = [v for v in profile['items'].values() if v['text']==habit]
    assert len(item['source_ids']) == 3
    snap['world_state'] = result.state
    narrative = build_context(snap,[],'Идём вместе.','turn',131072,4096,extraction_contract=11)
    assert habit in str(narrative) and 'personality_review' not in str(narrative)
    observations = next(m for m in narrative if m['content'].startswith('Наблюдавшийся опыт'))
    entries = json.loads(observations['content'].split('\n',1)[1])['a']
    assert [row['observed_episodes'] for row in entries if 'observed_episodes' in row] == [3]
    refined = 'Предлагает помощь и спрашивает, что нужно.'
    again = dict(row, develops=dict(field='habits',text=refined))
    after = apply(result.state,dict(development_evidence=[again]),4).state
    update, = [v for v in after['characters']['a']['personality']['items'].values() if v['source_ids']]
    assert update['revision']==2 and update['text']==refined and len(update['source_ids'])==4
    assert item['text']==habit


def test_legacy_regeneration_keeps_version_and_original_context(game, monkeypatch):
    from test_published_narrative263 import play
    repo, sid = game
    with monkeypatch.context() as old:
        old.setattr('backend.runtime_v3.player_actions.EXTRACTION_VERSION', 10)
        first = play(repo, sid, 'Открыто окно.', '{}')
    turn = repo.list_turns(sid)[-1]
    jid = repo.begin_job(sid, '', 'regenerate', dict(CONFIG, target_turn_id=turn['id']))
    regen = repo.get_job(jid)
    assert json.loads(regen['config_json'])['_extraction_contract'] == 10
    assert regen['context_json'] == first['context_json']
    assert json.loads(regen['config_json'])['_prompts'] == json.loads(first['config_json'])['_prompts']


def test_malformed_inline_action_does_not_consume_following_actions():
    from backend.runtime_v3.narrative_frame import read, menu
    raw = '{"scene":"Листок лежит на столе.","actions":[{"text":"Прочитать"},{"text":},{"text":"Отойти"}]}'
    prose, frame = read(raw, complete=True)
    choices, warnings = menu(frame, state())
    assert prose == 'Листок лежит на столе.'
    assert [c['action'] for c in choices] == ['Прочитать','Отойти']
    assert warnings[0]['received'] == 3 and warnings[0]['available'] == 2


def test_manual_skip_anchors_complete_occurrence_axis_even_after_partition():
    world = state()
    start = world['meta']['world_time'] = 1047487
    plan = dict(source='manual', actual_target=start+6207, elapsed_minutes=6207)
    steps = [dict(kind='occurrence', text='Проверили опись.', actor_ids=['b'], minute=m)
             for m in (0, 0, 6207, 6207)]
    proposal = dict(scene=dict(elapsed_minutes=6207), scene_steps=steps + [dict(kind='invalid')])
    def run(skip):
        return resolve_consequences(proposal, world, 'Проверили опись.', 1, [],
            lambda raw: StateResolver(world, 'Проверили опись.', '', turn_id=1, runtime_time_skip=True,
                **resolver_options(world, '', contract_version=11, time_skip=True)).resolve(raw),
            version=11, planned_skip=skip)[1]
    assert [e['minute'] for e in run(plan).history['events']] == [start, start, start+6207, start+6207]
    assert not run(dict(plan, actual_target=start+6300)).history['events']
    assert not run(None).history['events']


def test_manual_skip_uses_target_day_for_completion_and_respects_an_early_stop():
    from backend.runtime_v3.time_skip import anchor_manual_endpoint
    world = state()
    start = world['meta']['world_time'] = 545
    plan = dict(source='manual', actual_target=start+1645, elapsed_minutes=1645)
    for scene in (dict(elapsed_minutes=205), dict(reached_target=True)):
        assert anchor_manual_endpoint(world, plan, scene)
        assert scene == dict(end_time=dict(day_offset=1,time='12:30'),elapsed_minutes=1645)
    assert not anchor_manual_endpoint(world, plan, dict(elapsed_minutes=205,reached_target=False))
    assert not anchor_manual_endpoint(world, plan, dict(elapsed_minutes=205,end_time=dict(day_offset=0,time='12:30')))
    assert not anchor_manual_endpoint(world, plan, dict(elapsed_minutes=195))


def test_invalid_notebook_cannot_remove_the_report_written_in_it():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    proposal = dict(scene_steps=[dict(id='visit', kind='information', source_actor_id=None,
        medium='conversation', channel='physical', claims=[dict(text='Заключение готово.',perceived_by=['a','b'])])],
        possession_deltas=[dict(item_id='note',operation='introduce',kind='блокнот',name='Блокнот',
            transition='established',updates=dict(holder_id='a'),source_event_id='visit')])
    result = interpret(world, proposal)
    assert {row['actor_id'] for row in result.state['knowledge'].values()} == {'a','b'}, result.warnings
    assert any(r.get('section')=='possession_deltas' and r.get('action')=='drop_record' for r in result.warnings)


def test_unnamed_speaker_does_not_erase_a_direct_report_to_two_people():
    from test_scene_steps255 import fixture
    world, _ = fixture()
    proposal = dict(scene_steps=[dict(kind='information', source_actor_id='unregistered_doctor',
        medium='conversation', channel='physical', claims=[dict(text='Заключение готово.',perceived_by=['a','b'])])])
    result = interpret(world, proposal)
    assert {row['actor_id'] for row in result.state['knowledge'].values()} == {'a','b'}, result.warnings
    assert 'unregistered_doctor' not in result.state['characters']
    assert result.history['events'][0]['medium']=='testimony'


def test_manual_skip_recognizes_exact_backwards_target_clock_but_not_early_stop(game):
    from backend.runtime_v3.time_skip import anchor_manual_endpoint
    from backend.runtime_v3.calendar import current_time
    from test_published_narrative263 import play
    repo,sid=game
    world=repo.get_snapshot(sid)['world_state']
    start=world['meta']['world_time']
    end=start+3*1440-60
    clock=current_time(world,end)['time']
    plan=plan_skip(world,TimeSkipRequest(start,end),version=11)
    scene=dict(elapsed_minutes=0,end_time=dict(day_offset=0,time=clock))
    assert not anchor_manual_endpoint(world,dict(plan,source='sleep'),deepcopy(scene))
    assert not anchor_manual_endpoint(world,plan,dict(scene,elapsed_minutes=20))
    assert not anchor_manual_endpoint(world,plan,dict(elapsed_minutes=0))
    with patch('backend.runtime_v3.simulation.simulate',side_effect=lambda before,s,h,*a,**kw:(s,h)):
        job=play(repo,sid,'К назначенному часу пришли в контору.',json.dumps(dict(scene=scene)),
                 time_skip=dict(duration=end-start,reason='До проверки'))
    assert job['status']=='saved',job['error']
    assert repo.get_snapshot(sid)['world_state']['meta']['world_time']==end


def test_free_text_target_is_a_hint_and_structured_skip_keeps_its_bound():
    from backend.runtime_v3.time_skip import interpreted_skip
    world = state()
    start = world['meta']['world_time']
    for source, expected in [('sleep',90), ('manual',60)]:
        request = TimeSkipRequest(start, start+60, source=source)
        planned = plan_skip(world, request, version=11)
        assert interpreted_skip(world, request, planned, 90)['elapsed_minutes'] == expected
        stopped = interpreted_skip(world, request, planned, 20)
        assert stopped['elapsed_minutes'] == 20 and stopped['interrupted']
        assert stopped['interruption_event_id'] is None


def test_shared_final_leg_adds_new_companion_without_moving_observer():
    world = state()
    for lid in ('station','park'):
        world['locations'][lid] = dict(world['locations']['home'], id=lid, name=lid)
    world['characters']['c']['location_id'] = 'station'
    result = apply(world, dict(scene=dict(observed_character_ids=['b']),scene_steps=[
        dict(kind='movement',actor_ids=['a'],endpoint='station'),
        dict(kind='movement',actor_ids=['a','c'],endpoint='park')]))
    assert result.state['camera']['present_character_ids'] == ['a','c']
    assert result.state['camera']['observed_character_ids'] == ['b']
    assert result.state['characters']['b']['location_id'] == 'home'
    assert len(result.history['movements']) == 3


def test_uninterpreted_skip_keeps_prose_without_claiming_target_was_reached(game):
    from test_published_narrative263 import play
    repo, sid = game
    before = repo.get_snapshot(sid)['world_state']['meta']['world_time']
    prose = 'Стук в дверь разбудил его.'
    job = play(repo, sid, prose, '{broken', time_skip=dict(duration=30, reason='Сон'))
    assert job['status'] == 'saved'
    fresh = Repository(repo.path)
    turn = fresh.list_turns(sid)[-1]
    changes = json.loads(turn['changes_json'])
    assert turn['assistant_text'] == prose and changes['interpretation'] == 'partial'
    assert fresh.get_snapshot(sid)['world_state']['meta']['world_time'] == before
    assert not changes['time_skip']


def test_named_role_closure_keeps_its_opening_and_closing_note():
    opening = dict(id='old', actor_id='b', title='Реставратор', kind='employment',
                   context='Испытательный срок', perceived_by=['a'])
    world = apply(state(), {'role_changes':[opening]}).state
    closing = dict(id='old', actor_id='b', kind='employment', status='closed', replaces='current',
                   context='Приказ вступил в силу', perceived_by=['a'])
    result = apply(world, {'role_changes':[closing]}, 2)
    old = result.state['roles']['old']
    assert old['status'] == 'closed' and old['context'] == opening['context']
    assert result.state['knowledge']['a:'+old['closure_fact_id']]['status'] == 'known'
    assert any(closing['context'] in row['evidence'] for row in result.history['state_changes']
               if row['kind'] == 'roles')


def test_live_opening_and_signed_transfer_contracts():
    from backend.runtime_v3.context import build_context
    from backend.services.structured_extraction import request_schema
    from test_narrative_choices import initial

    snap = initial()
    args = (snap, [], '', 'start', 65536, 4096)
    opening = build_context(*args)
    assert 'actions' in json.loads(opening[-1]['content'].split('\n', 1)[1])['response_format']
    assert 'сон до будильника' in opening[0]['content']
    ext = build_context(*args, extraction_text='Приказ подписан сегодня и вступит в силу завтра.')
    fields = request_schema(ext)['properties']['role_changes']['items']['properties']
    assert fields['transition']['enum'] == ['external'] and 'player_evidence' in fields
    assert 'известный подписанту факт' in ext[0]['content']
    legacy = build_context(*args, extraction_contract=10, extraction_text='Подписан приказ.')
    assert 'voluntary' in request_schema(legacy)['properties']['role_changes']['items']['properties']['transition']['enum']


def test_signed_future_transfer_is_known_before_effective_replacement():
    from backend.runtime_v3.residence import visible_social_state

    prior = dict(kind='employment', actor_id='a', title='Реставратор', perceived_by=['a'])
    before = apply(state(), {'role_changes':[prior]}).state
    notice = 'Приказ подписан. С завтрашнего дня Кирилл — хранитель фонда.'
    signed = apply(before, {'scene_steps':[dict(kind='information', medium='discovery',
        claims=[dict(fact=dict(text=notice, visibility='secret'),
                     assertion='observation', perceived_by=['a'])])]}, 2).state
    assert signed['roles'] == before['roles']
    fid, = [row['id'] for row in signed['facts'].values() if row['text'] == notice]
    assert signed['knowledge']['a:'+fid]['status'] == 'known'
    assert 'c:'+fid not in signed['knowledge']

    effective = apply(signed, {'scene':{'end_time':{'day_offset':1,'time':'09:00'}},
        'role_changes':[dict(kind='employment', actor_id='a', title='Хранитель фонда',
                             replaces='current', perceived_by=['a'])]}, 3).state
    assert {r['label']:r['status'] for r in visible_social_state(effective,'a')['roles']} == {
        'Реставратор':'closed', 'Хранитель фонда':'active'}
    assert visible_social_state(effective,'c')['roles'] == []


def test_separate_actions_object_from_live_opening():
    from backend.runtime_v3.narrative_frame import read, menu

    from pathlib import Path
    original = (Path(__file__).parent / 'fixtures/issue264/flash-opening.jsonl').read_text()
    scene, second = original.splitlines()
    expected = json.loads(scene)['scene']
    rows = json.loads(second)['actions']
    for end in (len(scene), len(scene)+1, len(original)-1):
        assert read(original[:end], complete=False) == (expected, {})
    prose, frame = read(original, complete=True)
    assert prose == expected
    choices, diagnostics = menu(frame, state())
    assert len(rows) == 6 and [c['action'] for c in choices] == [x['text'] for x in rows]
    assert diagnostics == []

    restricted = dict(actions=[*rows[:2], dict(text='Вспомнить секрет', facts=['unknown'])])
    _, frame = read(scene + '\n' + json.dumps(restricted), complete=True)
    choices, diagnostics = menu(frame, state())
    assert len(choices) == 2 and diagnostics[0]['received'] == 3
    for tail in (second + ' ещё текст', '{"ending":{"elapsed_minutes":100},"actions":[]}',
                 '1. Открыть письмо', '{"actions":"Открыть письмо"}'):
        assert read(scene + '\n' + tail, complete=True) == (prose, {})


def test_authored_action_and_spoken_words_survive_menu_projection():
    from backend.runtime_v3.narrative_frame import menu, read
    rows = [
        dict(text='Спросить Мёрфи об отце', speech='Мёрф, а каким ты вообще считаешь папу?'),
        dict(text='Подойти к окну и посмотреть на улицу.'),
        dict(text='Прочитать записку: «Осторожно!»'),
        dict(text='Не выдавать чужую тайну', speech='Я всё знаю.', facts=['unknown']),
    ]
    scene, frame = read(json.dumps(dict(scene='Мёрфи поставила чашку.', actions=rows + rows)), complete=True)
    choices, _ = menu(frame, state())
    assert scene == 'Мёрфи поставила чашку.'
    assert choices == [
        dict(action=rows[0]['text'], speech=rows[0]['speech']),
        dict(action=rows[1]['text'], speech=''),
        dict(action=rows[2]['text'], speech=''),
    ]
