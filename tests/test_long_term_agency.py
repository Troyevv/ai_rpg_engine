"""Scenarios for the same hero under LTA/3. All author and Extraction replies are local."""
from copy import deepcopy
import json

import pytest

from backend.runtime_v3.long_term import AdvanceRequest, run
from backend.runtime_v3.models import Organization, NarrativeRole
from backend.runtime_v3.selectors import ui_view
from test_long_term_advance import fixture
from test_sequential_long_term import CURRENT
from test_appearance import change as tattoo
from backend.runtime_v3.portraits import visual_age
from backend.services.draft_portraits import default_descriptor

CONFIG = dict(CURRENT, _lta_contract=3)
MODES = ('player_controlled', 'natural', 'full')
NOTE = 'Герой рассматривает предложение музея.'
ASSESSMENT = dict(domains=[], choice='routine', conflicts_with_limits=False)


def simulate(mode, proposal, *, before=None, assessment=ASSESSMENT, contract=3, **options):
    before = before or fixture()
    req = dict(amount=1, unit='years', autonomy=mode, max_llm_calls=2,
               wishes='Попробовать реставрацию', **options)

    def generate(stage, messages, *args, context_key, **kwargs):
        assert req['wishes'] in str(messages)
        if stage == 'long_term_narrative':
            return [NOTE]
        from backend.services.structured_extraction import request_schema
        assert 'hero_agency' in request_schema(messages)['required']
        wire = deepcopy(proposal)
        for step in wire.get('scene_steps', []):
            step['advance_candidate_ids'] = context_key[1:]
        if assessment is not None:
            wire['hero_agency'] = assessment
        return [json.dumps(wire, ensure_ascii=False)]

    return run(before, req, config=dict(CONFIG,_lta_contract=contract), generate=generate)


def occurrence(cid='a'):
    return dict(kind='occurrence', id='experience', actor_ids=[cid], text=NOTE)


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('event_mode', ('predictable', 'balanced', 'unpredictable', 'fateful'))
@pytest.mark.parametrize('contract', [3, 4])
def test_same_world_all_settings(mode, event_mode, contract):
    before = fixture()
    proposal = dict(scene_steps=[occurrence()], role_changes=[
        dict(actor_id='a', kind='employment', title='Реставратор', perceived_by=['a'])])
    after, history, report = simulate(mode, proposal, before=before, event_mode=event_mode, contract=contract)
    assert report['request']['event_mode'] == event_mode and report['delegation']['mode'] == mode
    assert report['delegation']['actor_id'] == after['world_state']['camera']['controlled_actor_id'] == 'a'
    assert (report['interruption'] is not None) == (mode == 'player_controlled')
    assert bool(after['world_state']['roles']) == bool(history['events']) == (mode != 'player_controlled')
    if mode == 'player_controlled':
        assert not history['turns'] and report['awaiting_decision']
    else:
        assert {k['actor_id'] for k in after['world_state']['knowledge'].values()} == {'a'}
    assert not before['world_state']['roles']


@pytest.mark.parametrize('mode', MODES)
def test_no_move_even_if_extraction_understates_choice(mode):
    before = fixture()
    before['world_state']['locations']['port'] = dict(before['world_state']['locations']['home'], id='port', name='Порт')
    wire = dict(scene_steps=[occurrence()], residence_changes=[dict(actor_ids=['a','b'], location_id='port')])
    after, history, report = simulate(mode, wire, before=before, forbidden=['relocation'])
    assert not after['world_state']['residences'] and not history['turns'] and not history['events']
    assert report['diagnostics'][0]['code'] == 'lta_explicit_limit'


@pytest.mark.parametrize('assessment,code', [(None, 'lta_assessment_missing'),
    (dict(ASSESSMENT, conflicts_with_limits=True), 'lta_explicit_limit')])
def test_free_text_limit_and_unreviewed_scene_fail_closed(assessment, code):
    _, history, report = simulate('full', dict(scene_steps=[occurrence()]), assessment=assessment,
                                  limits='Не оставлять уход за садом')
    assert not history['events'] and not history['turns']
    assert report['diagnostics'][0]['code'] == code


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('consent', [False, True])
def test_family_requires_scope_and_partners_own_response(mode, consent):
    steps = [occurrence()]
    if consent:
        steps.append(dict(kind='interaction', id='answer', actor_id='b', target_ids=['a'],
                          outcome='completed', text='Б согласился на помолвку.'))
    wire = dict(scene_steps=steps, social_relation_changes=[
        dict(kind='engaged', source_id='a', target_id='b', perceived_by=['a','b'])])
    after, history, report = simulate(mode, wire, assessment=dict(ASSESSMENT, assent_steps=['answer']))
    assert bool(after['world_state']['objective_relations']) == (mode == 'full' and consent), report
    if mode != 'full':
        assert report['interruption']['kind'] == 'hero_decision'
        assert report['decisions'][-1]['domains'] == ['family']
    elif not consent:
        assert report['diagnostics'][0]['code'] == 'lta_npc_assent_missing'
        assert not history['turns']
    assert not after['world_state']['relationships']


@pytest.mark.parametrize('risk', [False, True])
def test_external_employer_can_close_without_hero_deciding_to_quit(risk):
    before = fixture()
    world = before['world_state']
    world['meta']['narrative_risk'].update(preset='custom', career_loss=risk)
    world['organizations']['museum'] = Organization(id='museum', name='Музей', status='active').model_dump()
    world['roles']['job'] = NarrativeRole(id='job', actor_id='a', title='Смотритель', kind='employment',
                                         organization_id='museum').model_dump()
    after, _, report = simulate('player_controlled', dict(organization_changes=[dict(id='museum', status='closed', assertion='established')]),
                                before=before, assessment=dict(ASSESSMENT, choice='external'), forbidden=['career'])
    assert (after['world_state']['roles']['job']['status'] == 'closed') == risk, report
    assert not report['interruption']


@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('manual', [True, False])
def test_age_12_to_20_independent_of_delegation(mode, manual):
    before = fixture()
    actor = before['world_state']['characters']['a']
    actor.update(birth_date='2014-01-01', developmental_stage='child')
    art = default_descriptor('a', 'child', actor, age_style='child', version=3)
    if manual:
        art.update(visual_age_mode='manual', visual_age='elderly')
    actor['procedural_portrait'] = art
    after, _, report = run(before, dict(amount=8, unit='years', max_llm_calls=0, autonomy=mode), config=CONFIG)
    world = after['world_state']
    assert world['characters']['a']['developmental_stage'] == 'adult'
    assert world['characters']['a']['procedural_portrait'] == (
        art if manual else dict(art, stage='adult', visual_age=visual_age(world, 'a')))
    assert report['llm_calls'] == 0 and not report['resumable']
    assert world['camera']['controlled_actor_id'] == 'a'


@pytest.mark.parametrize('mode', MODES)
def test_voluntary_permanent_appearance_and_return_to_player(mode):
    from backend.runtime_v3.resolver import StateResolver
    from test_appearance import payload
    change = tattoo('a')
    step = dict(occurrence(), id='visual', fact_ids=['appearance_fact'])
    wire = dict(scene_steps=[step], appearance_deltas=[change],
                facts=[dict(id='appearance_fact', text=change['text'], character_ids=['a'])])
    after, _, report = simulate(mode, wire)
    world = after['world_state']
    assert bool(world['characters']['a']['appearance']['items']) == (mode == 'full'), report
    next_change = dict(change, item_id='other')
    wire = payload(world, next_change)
    if 'appearance_fact' in world['facts']:
        wire['facts'] = []
    ordinary = StateResolver(world, NOTE, '').resolve(wire)
    assert 'other' not in ordinary.state['characters']['a']['appearance']['items']


def test_old_partial_cannot_gain_authority_from_a_new_resume_request():
    old, _, report = run(fixture(), dict(amount=2, unit='years', max_llm_calls=1), config=CURRENT)
    for key in ('autonomy', 'wishes', 'limits', 'forbidden'):
        report['request'].pop(key, None)
    assert AdvanceRequest.model_validate(report['request']).autonomy == 'player_controlled'
    with pytest.raises(ValueError, match='изменился'):
        run(old, dict(report['request'], resume_id=report['execution_id'], autonomy='full'), config=CONFIG)


def test_profile_and_goals_keep_accepted_experience_across_hero_periods():
    before = fixture()
    # There is no requirement that a cast contain NPCs.
    for cid in ('b', 'c'):
        del before['world_state']['characters'][cid]
    before['character_cards'] = before['character_cards'][:1]
    calls = []
    def generate(stage, messages, *args, context_key, **kwargs):
        if stage == 'long_term_narrative':
            calls.append(str(messages))
            return [NOTE]
        wire = dict(hero_agency=ASSESSMENT, scene_steps=[dict(occurrence(), witnesses=['a'], advance_candidate_ids=context_key[1:])],
                    development_evidence=[dict(actor_id='a', source_event_id='experience', meaning='Освоил новый инструмент.',
                                               theme='craft', develops=dict(field='habits', text='Бережёт инструменты.'))])
        if len(calls) == 1:
            wire['character_changes'] = [dict(id='a', goals=['Открыть мастерскую'])]
        return [json.dumps(wire, ensure_ascii=False)]
    after, history, report = run(before, dict(amount=5, unit='years', autonomy='full', max_llm_calls=6),
                           config=CONFIG, generate=generate)
    profile = after['world_state']['characters']['a']['personality']
    habit, = profile['items'].values()
    assert habit['text'] == 'Бережёт инструменты.' and len(habit['source_ids']) == 3, report
    assert {e['source_period'] for e in profile['evidence'].values()} == {p['id'] for p in report['periods']}
    assert 'Открыть мастерскую' in calls[1]
    assert ui_view(after)['characters'][0]['fields']['Привычки'] == 'Бережёт инструменты.'
    from backend.runtime_v3.advance_chronicle import build
    chronicle = build(before, after, [history])
    hero, = chronicle['people']
    assert any(c['label'] == 'Привычки' and c['after'] == habit['text'] for c in hero['changes'])
    assert any(c['label'] == 'Цели' and c['after'] == 'Открыть мастерскую' for c in hero['changes'])
    assert any(e['label'] == 'Привычки' and e['after'] == habit['text'] and e['basis'] for e in chronicle['timeline'])


@pytest.mark.parametrize('evidence', [False, True])
def test_wishes_do_not_create_reciprocal_feelings(evidence):
    step = dict(id='help', kind='interaction', actor_id='a', target_ids=['b'], outcome='completed', text=NOTE)
    wire = dict(scene_steps=[step], relationship_changes=[
        dict(source_id='a', target_id='b', assertion='grounded_feelings', rationale='Помощь',
             dimensions=dict(trust=4), source_event_ids=['help'] if evidence else []),
        dict(source_id='b', target_id='a', dimensions=dict(trust=5))])
    after, _, report = simulate('full', wire)
    assert ('a:b' in after['world_state']['relationships']) == evidence, report
    assert 'b:a' not in after['world_state']['relationships']


def test_full_autonomy_birth_at_known_due_date_preserves_parentage_and_knowledge():
    from test_reproduction import conceive, snap
    from backend.runtime_v3.models import Knowledge
    before = snap(conceive().state)
    world = before['world_state']
    process, = world['pregnancies'].values()
    fid = process['fact_id']
    world['knowledge']['a:'+fid] = Knowledge(actor_id='a', fact_id=fid, status='known').model_dump()
    outcome = dict(scene_steps=[dict(occurrence(), witnesses=['a'])],
                   births=[dict(pregnancy_id=process['id'], source_event_id='experience', assertion='birth_completed')])
    after, _, report = simulate('full', outcome, before=before,
                                assessment=dict(ASSESSMENT, choice='external'))
    birth = after['world_state']['pregnancies'][process['id']]
    assert birth['status'] == 'born' and birth['birth_minute'] == process['due_minute'], report
    assert birth['parent_ids'] == process['parent_ids'] and not report['interruption']
    assert all(k['actor_id'] != 'c' for k in after['world_state']['knowledge'].values())


@pytest.mark.extraction_current
def test_branch_token_limits_actor_and_retry_are_bound_to_original_request(tmp_path, monkeypatch):
    import engine
    from backend.repositories.preparation import Repository
    from backend.repositories.runtime import RuntimeStorage
    from backend.services.provider_attempt import identity
    from devtools.narrative_test_world import load_fixture
    from test_narrative_test_world import CONFIG as GAME

    repo = Repository(tmp_path / 'agency.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    before = repo.get_snapshot(sid)
    settings = dict(amount=5, unit='years', event_mode='fateful', autonomy='full', max_llm_calls=2,
                    wishes='Освоить реставрацию', limits='Сохранить мастерскую', forbidden=['relocation'])
    def provider(**kw):
        stage = identity()['stage']
        assert settings['wishes'] in str(kw['messages'])
        if stage == 'long_term_extraction':
            delta = dict(hero_agency=ASSESSMENT, role_changes=[dict(actor_id='qa_kirill',
                    kind='education', title='Практика реставратора', perceived_by=['qa_kirill'])])
            yield json.dumps(dict(coverage='interval',episodes=[dict(episode=1,delta=delta)]))
        else:
            yield json.dumps(dict(plan=[dict(line='Ремесло')],episodes=[dict(day=1,actor_ids=['qa_kirill'],text=NOTE)]))
    monkeypatch.setattr(engine, 'chat_stream', provider)
    jid = repo.begin_job(sid, '', 'long_term', dict(GAME, long_term_advance=settings))
    persist = RuntimeStorage.save_lta_checkpoint
    def crash(storage, *args, **kwargs):
        persist(storage, *args, **kwargs)
        if kwargs.get('period_changes') is not None:
            raise OSError('fixture: lose worker after accepted hero period')
    with monkeypatch.context() as m:
        m.setattr(RuntimeStorage, 'save_lta_checkpoint', crash)
        engine.run_job(repo.path, jid, engine.Worker())
    assert repo.get_job(jid)['status'] == 'error' and repo.get_snapshot(sid) == before
    repo.retry_job(jid)
    engine.run_job(repo.path, jid, engine.Worker(epoch=1))
    assert repo.get_job(jid)['status'] == 'saved'
    first = repo.get_snapshot(sid)
    assert len(repo.request_log(job_id=jid)) == 2
    assert any(r['title'] == 'Практика реставратора' for r in first['world_state']['roles'].values())
    continuation = repo.get_save(sid)['state']['last_long_term_advance']['continuation']
    turn = repo.list_turns(sid)[-1]
    regen = repo.begin_job(sid, '', 'regenerate', dict(GAME, long_term_advance=dict(settings, autonomy='natural')))
    engine.run_job(repo.path, regen, engine.Worker())
    assert repo.get_job(regen)['status'] == 'saved'
    sibling = repo.get_snapshot(sid)
    assert sibling['world_state'] == first['world_state'] and sibling['history_head'] != first['history_head']
    assert sibling['last_long_term_advance']['delegation']['branch_root'] == before['history_head']
    with pytest.raises(ValueError, match='изменился'):
        repo.begin_job(sid, '', 'long_term', dict(GAME, long_term_advance=continuation))
    repo.select_variant(sid, turn['id'], turn['active_variant_id'], repo.get_save(sid)['revision'])
    for changed in [dict(forbidden=[]), dict(autonomy='natural'), dict(limits=''), dict(wishes='Другой план')]:
        with pytest.raises(ValueError, match='изменился'):
            repo.begin_job(sid, '', 'long_term', dict(GAME, long_term_advance={**continuation, **changed}))
    revision = lambda: repo.get_save(sid)['revision']
    repo.transition_protagonist(sid, revision(), 'switch-away', 'temporary', actor_id='qa_timur')
    repo.transition_protagonist(sid, revision(), 'switch-back', 'resume')
    assert 'continuation' not in repo.get_save(sid)['state']['last_long_term_advance']
    with pytest.raises(ValueError, match='изменился'):
        repo.begin_job(sid, '', 'long_term', dict(GAME, long_term_advance=continuation))


def test_routine_and_involuntary_updates_do_not_poll_the_player():
    after, _, report = simulate('player_controlled', dict(scene_steps=[occurrence()],
        character_changes=[dict(id='a', physical_state='Отдохнул')]))
    assert not report['interruption']
    assert after['world_state']['characters']['a']['physical_state'] == 'Отдохнул'
