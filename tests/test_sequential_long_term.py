"""LTA/2 acceptance. Providers are scripted. SQLite and the Resolver are real."""
from copy import deepcopy
import json

import pytest

from backend.runtime_v3.calendar import current_time
from backend.runtime_v3.long_term import AdvanceRequest, plan, run
from backend.runtime_v3.long_term_calendar import target_minute
from backend.runtime_v3.models import Character
from backend.runtime_v3.portraits import life_period, visual_age
from backend.services.draft_portraits import default_descriptor
from test_long_term_advance import fixture
from test_narrative_test_world import CONFIG

CURRENT = dict(CONFIG, _extraction_contract=11, _lta_contract=2)


@pytest.mark.parametrize('age,years', [(1,1),(12,1),(17,1),(34,1),(59,1),(12,8),(20,1)])
@pytest.mark.parametrize('version', [1,3,4])
def test_age_is_written_on_the_lta_snapshot(age, years, version):
    before = fixture()
    state = before['world_state']
    actor = state['characters']['a']
    actor['birth_date'] = f'{2026-age}-01-01'
    stage = life_period(state, 'a')[1]
    actor['developmental_stage'] = stage
    old = default_descriptor('a', stage, actor, age_style=visual_age(state,'a'), version=version,
                             art_style="anime" if version==4 else "legacy")
    actor['procedural_portrait'] = deepcopy(old)
    after, history, report = run(before, dict(amount=years, unit='years', max_llm_calls=0), config=CURRENT)
    world = after['world_state']
    new_age = visual_age(world, 'a')
    new = world['characters']['a']['procedural_portrait']
    expected = dict(old)
    if new_age != visual_age(state, 'a'):
        expected.update(stage=life_period(world, 'a')[1], visual_age=new_age)
    assert new == expected and actor['procedural_portrait'] == old
    assert world['characters']['a']['developmental_stage'] == life_period(world,'a')[1]
    assert sum(c.get('kind') == 'portrait_visual_age' for c in history['state_changes']) == int(new != old)
    assert report['llm_calls'] == 0


@pytest.mark.parametrize('case', ['manual','uploaded','missing','unknown','nonhuman'])
def test_age_preserves_artistic_choices_and_unknowns(case):
    before = fixture()
    actor = before['world_state']['characters']['c']
    actor.update(birth_date='2014-01-01', developmental_stage='child')
    art = default_descriptor('c','child',actor,age_style='child')
    if case == 'manual':
        art.update(visual_age='elderly', visual_age_mode='manual')
    if case == 'uploaded':
        actor['portraits'] = [dict(id='a'*32, asset_id='b'*32, stage='adult', width=256, height=256,
                                    label='Портрет', crop=dict(x=.5,y=.5,zoom=1), min_age=None,
                                    max_age=None, order=1, deleted=False)]
    if case == 'unknown':
        actor.update(birth_date=None, developmental_stage='unknown')
    if case == 'nonhuman':
        art['form'] = 'neutral'
    actor['procedural_portrait'] = art if case not in ('uploaded','missing') else None
    after = run(before, dict(amount=8,unit='years',max_llm_calls=0),config=CURRENT)[0]
    new = after['world_state']['characters']['c']
    assert new['procedural_portrait'] == actor['procedural_portrait']
    assert new['portraits'] == actor['portraits']


def quiet(stage, *args, **kwargs):
    return ['{}' if stage == 'long_term_extraction' else 'Спокойный период.']


@pytest.mark.parametrize('amount,unit', [(1,'months'),(1,'years'),(5,'years'),(20,'years')])
def test_periods_rotate_across_large_cast_and_bound_history(amount,unit):
    before = fixture()
    world = before['world_state']
    for n in range(120):
        cid = f'npc-{n}'
        world['characters'][cid] = Character(id=cid,life_status='alive').model_dump()
        before['character_cards'].append(dict(id=cid,name=cid,fields={}))
    calls = []
    def generate(stage,*args,**kwargs):
        calls.append(stage)
        return quiet(stage)
    after, batch, report = run(before,dict(amount=amount,unit=unit),config=CURRENT,generate=generate)
    assert report['actual_target'] == target_minute(world,amount,unit)
    assert report['llm_calls'] == len(calls) <= report['estimated_calls'] < 64
    periods = report['periods']
    assert len({p['id'] for p in periods}) == len(periods)
    assert all(a['end']==b['start'] for a,b in zip(periods,periods[1:]))
    assert len(report['visits']) >= len(periods)-1
    assert after['world_state']['knowledge'] == world['knowledge']
    assert not batch['events'] and len(batch['turns']) == len(periods)
    print(amount,unit, 'requests', len(calls), 'periods', len(periods), 'history bytes',
          len(json.dumps(batch,ensure_ascii=False).encode()))


@pytest.mark.parametrize('mode', ['predictable','balanced','unpredictable','fateful'])
def test_event_mode_reaches_planner_author_and_extraction_without_authority(mode):
    from backend.runtime_v3.pacing import PERIOD_DIRECTIONS
    from pydantic import ValidationError
    before = fixture()
    req = dict(amount=1,unit='months',max_llm_calls=2,event_mode=mode)
    policy = plan(before,req,version=11,visits={}).policy
    assert policy['event_mode'] == mode and policy['ordinary_scene_valid']
    assert policy['risk'] == plan(before, req, version=11).policy['risk']
    def provider(stage,messages,*args,context_key,**kwargs):
        assert PERIOD_DIRECTIONS[mode] in str(messages)
        if stage == 'long_term_extraction':
            return [json.dumps(dict(scene_steps=[dict(kind='occurrence',actor_ids=['a'],text='Дал обещание.',
                                advance_candidate_ids=context_key[1:])]))]
        return ['Дал обещание.']
    after, batch, report = run(before,req,config=CURRENT,generate=provider)
    assert report['request']['event_mode']==mode and report['diagnostics']
    assert not batch['events'] and after['world_state']['characters']['a']==before['world_state']['characters']['a']
    assert AdvanceRequest(amount=1,unit='months').event_mode=='balanced'
    with pytest.raises(ValidationError):
        AdvanceRequest.model_validate(dict(req,event_mode='bad'))


def test_custom_calendar_resume_never_recalculates_original_goal():
    before=fixture()
    before['world_state']['meta']['calendar']['profile'].update(system='custom',month_lengths=[20,25],month_names=['A','B'])
    req=dict(amount=5,unit='years',max_llm_calls=2,event_mode='unpredictable')
    partial, _, first = run(before,req,generate=quiet,config=CURRENT)
    assert first['resumable'] and first['actual_target'] < first['requested_target']
    second = dict(req,max_llm_calls=64,resume_id=first['execution_id'])
    after, _, end = run(partial,second,generate=quiet,config=CURRENT)
    assert end['periods'][0]['start'] == first['actual_target']
    assert end['actual_target']==first['requested_target']==225*1440
    assert not {p['id'] for p in first['periods']} & {p['id'] for p in end['periods']}
    assert current_time(after['world_state'])['date']=='2031-01-01'
    with pytest.raises(ValueError):
        run(after,second,config=CURRENT)


def quiet_provider(**kwargs):
    from backend.services.provider_attempt import identity
    stage = identity()['stage']
    if stage == 'long_term_arrival_check':
        yield json.dumps(dict(location_id=None,present_ids=[],time_consistent=True,contradiction=False))
        return
    yield {'long_term_narrative': json.dumps(dict(plan=[], episodes=[], quiet_reason='Мастерская продолжала обычную работу.')),
           'long_term_extraction': json.dumps(dict(coverage='quiet',episodes=[])), 'social_activity': '{"actions":[]}',
           'long_term_arrival': json.dumps(dict(scene='Тихое утро.', actions=[dict(text=f'Осмотреть предмет {n}', speech=None) for n in range(6)]))}.get(stage, '{}')


def _run_until_process_loss(db_path, job_id):
    import os
    from unittest.mock import patch
    import engine
    from backend.repositories.runtime import RuntimeStorage

    persist = RuntimeStorage.save_lta_checkpoint

    def lose_worker(storage, *args, **kwargs):
        persist(storage, *args, **kwargs)
        if kwargs.get('period_changes') is not None:
            os._exit(23)  # No exception handler or shutdown hook gets to run.

    with patch.object(engine, 'chat_stream', quiet_provider), patch.object(RuntimeStorage, 'save_lta_checkpoint', lose_worker):
        engine.run_job(db_path, job_id, engine.Worker())


@pytest.mark.extraction_current
def test_server_startup_recovers_after_abrupt_worker_exit(tmp_path, monkeypatch):
    import multiprocessing
    import engine
    from fastapi.testclient import TestClient
    from backend.api.app import create_app
    from backend.repositories.preparation import Repository
    from devtools.narrative_test_world import load_fixture

    path = tmp_path / 'restart.sqlite'
    repo = Repository(path)
    sid = load_fixture(repo, 'long-term')['save']
    req = dict(amount=5, unit='years', max_llm_calls=4)
    jid = repo.begin_job(sid, '', 'long_term', dict(CONFIG, long_term_advance=req))
    process = multiprocessing.get_context('spawn').Process(target=_run_until_process_loss, args=(path, jid))
    process.start()
    try:
        process.join(45)
        assert process.exitcode == 23
    finally:
        if process.is_alive():
            process.kill()
            process.join()

    previous = json.loads(repo.get_job(jid)['lta_checkpoint_json'])['report']['periods']
    assert len(previous) == 1
    monkeypatch.setattr(engine, 'chat_stream', quiet_provider)
    app = create_app(path)
    with TestClient(app):
        recovered = app.state.repository
        assert recovered.get_job(jid)['status'] == 'stopped'
        recovered.retry_job(jid)
        engine.run_job(path, jid, engine.Worker(epoch=1))
        assert recovered.get_job(jid)['status'] == 'saved'
        report = recovered.get_snapshot(sid)['last_long_term_advance']
        assert report['periods'][:1] == previous
        assert len(report['periods']) == len({p['id'] for p in report['periods']}) == 2
        assert report['llm_calls'] == len(recovered.request_log(job_id=jid)) == 4


@pytest.mark.extraction_current
def test_sqlite_retry_regeneration_and_branch_after_period_checkpoint(tmp_path, monkeypatch):
    import engine
    from backend.repositories.preparation import Repository
    from backend.repositories.runtime import RuntimeStorage
    from backend.runtime_v3.repository import read_history
    from devtools.narrative_test_world import load_fixture
    repo = Repository(tmp_path/'periods.sqlite')
    sid = load_fixture(repo,'long-term')['save']
    before = repo.get_snapshot(sid)
    world = before['world_state']
    actor = world['characters']['qa_timur']
    year = int(current_time(world)['date'][:4])
    actor.update(birth_date=f'{year-12:04d}-01-01', developmental_stage='child')
    original_art = default_descriptor('qa_timur','child',actor,age_style='child',version=3)
    actor['procedural_portrait'] = original_art
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?',(json.dumps(before),sid))
    monkeypatch.setattr(engine, 'chat_stream', quiet_provider)
    req = dict(amount=5,unit='years',max_llm_calls=4,event_mode='fateful')
    jid = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=req))
    persist = RuntimeStorage.save_lta_checkpoint
    def crash(self,*args,**kwargs):
        persist(self,*args,**kwargs)
        if kwargs.get('period_changes') is not None:
            raise OSError('fixture: worker lost after checkpoint')
    with monkeypatch.context() as m:
        m.setattr(RuntimeStorage,'save_lta_checkpoint',crash)
        engine.run_job(repo.path,jid,engine.Worker())
    failed = repo.get_job(jid)
    assert failed['status']=='error' and failed['narrative_complete']
    saved_period = json.loads(failed['lta_checkpoint_json'])['report']['periods'][0]
    assert repo.get_snapshot(sid)==before
    repo = Repository(repo.path)
    repo.retry_job(jid)
    engine.run_job(repo.path,jid,engine.Worker(epoch=1))
    assert repo.get_job(jid)['status']=='saved',repo.get_job(jid)['error']
    first = repo.get_snapshot(sid)
    report = first['last_long_term_advance']
    assert first['world_state']['characters']['qa_timur']['procedural_portrait']==dict(
        original_art,stage='adolescent',visual_age='adolescent')
    assert report['periods'][0]==saved_period
    assert len(repo.request_log(job_id=jid)) == report['llm_calls'] == 4
    with repo.connect() as db:
        history,_ = read_history(db,first['history_head'])
    ids=[r['id'] for r in history['state_changes'] if r.get('kind')=='long_term_period']
    assert len(ids)==len(set(ids))==2
    turn=repo.list_turns(sid)[-1]
    regen=repo.begin_job(sid,'','regenerate',CONFIG)
    engine.run_job(repo.path,regen,engine.Worker())
    assert repo.get_job(regen)['status']=='saved',repo.get_job(regen)['error']
    variant=repo.get_snapshot(sid)
    assert variant['last_long_term_advance']['periods']==report['periods']
    assert variant['world_state']==first['world_state']
    assert first['history_head']!=variant['history_head']
    repo.select_variant(sid,turn['id'],turn['active_variant_id'],repo.get_save(sid)['revision'])
    assert repo.get_snapshot(sid)==first
    resume=repo.get_save(sid)['state']['last_long_term_advance']['continuation']
    finish=repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(resume,max_llm_calls=64)))
    engine.run_job(repo.path,finish,engine.Worker())
    assert repo.get_job(finish)['status']=='saved',repo.get_job(finish)['error']
    final=repo.get_snapshot(sid)['last_long_term_advance']
    assert final['actual_target']==report['requested_target'] and not final['resumable']
    assert final['execution_id']==report['execution_id'] and not final['pending_stages']
    assert repo.list_turns(sid)[-1]['assistant_text']=='Тихое утро.'
    repo.rollback_last(sid,repo.get_save(sid)['revision'])
    assert repo.get_snapshot(sid)==first
    repo.rollback_last(sid,repo.get_save(sid)['revision'])
    assert repo.get_snapshot(sid)['world_state']==before['world_state']


@pytest.mark.parametrize("form", ["human", "neutral"])
def test_periods_use_accepted_work_relationships_and_accumulated_profile(form):
    from backend.services.world import CARD_FIELDS
    before=fixture()
    world=before['world_state']
    del world['characters']['b']
    before['character_cards']=[c for c in before['character_cards'] if c['id']!='b']
    texts=['Сначала c изучал реставрацию.', 'c получил работу реставратора.',
           'c вместе с наставницей Ладой закончил реставрацию.']
    sent=[]
    def provider(stage,messages,*args,context_key,**kwargs):
        if stage=='long_term_narrative':
            sent.append(str(messages))
            return [texts[len(sent)-1]]
        index=len(sent)-1
        members=['c','mentor'] if index==2 else ['c']
        step=dict(id='work',kind='occurrence',text=texts[index],actor_ids=members,
                  advance_candidate_ids=context_key[1:])
        wire=dict(scene_steps=[step],development_evidence=[dict(actor_id='c',source_event_id='work',
                  meaning=texts[index],theme='restoration',develops=dict(field='habits',text='Бережёт инструменты.'))])
        if index==0:
            wire['role_changes']=[dict(actor_id='c',kind='education',title='Курс реставрации',perceived_by=['c'])]
        elif index==1:
            wire['role_changes']=[dict(actor_id='c',kind='employment',title='Реставратор',perceived_by=['c'])]
        else:
            wire['promotions']=[dict(id='mentor',name='Лада',portrait_form=form,fields={'Роль':'Наставница','Характер':'Терпеливая'},
                                     character=dict(developmental_stage='adult'),evidence=texts[index])]
            wire['social_relation_changes']=[dict(kind='friend',source_id='c',target_id='mentor',perceived_by=['c'])]
            wire['bad_optional_section']=True
        return [json.dumps(wire,ensure_ascii=False)]
    after,batch,report=run(before,dict(amount=5,unit='years',max_llm_calls=6,event_mode='balanced'),
                           config=CURRENT,generate=provider)
    state=after['world_state']
    assert len(sent)==3 and report['llm_calls']==6
    assert 'Курс реставрации' in sent[1] and 'Реставратор' in sent[2]
    mentor,=state['characters'].keys()-world['characters'].keys()
    card=next(c for c in after['character_cards'] if c['id']==mentor)
    assert set(card['fields'])==set(CARD_FIELDS) and card['fields']['Роль']=='Наставница'
    portrait = state['characters'][mentor]['procedural_portrait']
    assert (portrait and portrait['form']) == ('human' if form == 'human' else None)
    assert any(r['target_id']==mentor for r in state['objective_relations'].values())
    assert len(batch['events'])==len({e['id'] for e in batch['events']})
    profile=state['characters']['c']['personality']
    habit=next(item for item in profile['items'].values() if item['field']=='habits')
    assert habit['text']=='Бережёт инструменты.' and len(habit['source_ids'])==3
    assert len({e['source_period'] for e in profile['evidence'].values()})==3
    assert {row['id'] for row in report['periods']}=={e['source_period'] for e in profile['evidence'].values()}
    assert not any(row['actor_id']=='a' for row in state['knowledge'].values())
    assert any(d.get('section')=='bad_optional_section' for d in report['diagnostics'])

def test_fateful_cannot_authorize_death_and_keeps_independent_work():
    from backend.runtime_v3.models import ScheduledEvent
    before = fixture()
    state = before['world_state']
    state['meta']['narrative_risk'].update(preset='custom', npc_death=False)
    state['scheduled_events']['training'] = ScheduledEvent(id='training', description='Занятие',
        character_ids=['c'], due_minute=100).model_dump()
    def provider(stage, *args, context_key, **kwargs):
        if stage == 'long_term_narrative':
            return ['В начавшемся семестре c поступил в школу.']
        return [json.dumps(dict(scene_steps=[dict(id='exam',kind='occurrence',actor_ids=['c'],
            text='c поступил в школу.',advance_candidate_ids=context_key[1:])],
            role_changes=[dict(actor_id='c',kind='education',title='Школа',perceived_by=['c'])],
            life_changes=[dict(id='c',life_status='dead')]))]
    after, _, report = run(before,dict(amount=1,unit='months',max_llm_calls=2,event_mode='fateful'),
                           generate=provider,config=CURRENT)
    assert after['world_state']['characters']['c']['life_status']=='alive'
    assert any(role['title']=='Школа' for role in after['world_state']['roles'].values())
    assert any(d.get('code')=='risk_death_denied' for d in report['diagnostics']),report['diagnostics']


@pytest.mark.extraction_current
@pytest.mark.parametrize('after_period', [False, True])
def test_cancel_after_private_checkpoint_fences_stale_worker(tmp_path, monkeypatch, after_period):
    import engine
    from backend.repositories.preparation import Repository
    from backend.repositories.runtime import RuntimeStorage
    from devtools.narrative_test_world import load_fixture
    repo = Repository(tmp_path/'cancel.sqlite')
    sid = load_fixture(repo,'long-term')['save']
    before = repo.get_snapshot(sid)
    jid = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(amount=5,unit='years')))
    handle = engine.Worker(epoch=0)
    monkeypatch.setattr(engine,'chat_stream',quiet_provider)
    persist = RuntimeStorage.save_lta_checkpoint
    def stop(self, job, snapshot, report, frames, **kwargs):
        persist(self, job, snapshot, report, frames, **kwargs)
        if after_period and kwargs.get('period_changes') is None:
            return
        handle.cancelled.set()
        self.job_progress(jid, 'stopped')
    monkeypatch.setattr(RuntimeStorage,'save_lta_checkpoint',stop)
    engine.run_job(repo.path,jid,handle)
    job = repo.get_job(jid)
    assert job['status']=='stopped' and repo.get_snapshot(sid)==before
    saved = json.loads(job['lta_checkpoint_json'])
    assert len(saved['report']['periods']) == int(after_period)
    if not after_period:
        assert saved['report']['interval_draft']['narrative']['quiet_reason']
    with repo.connect() as db:
        count = db.execute('SELECT COUNT(*) FROM world_history_v3').fetchone()[0]
        db.execute('UPDATE saves SET revision=revision+1 WHERE id=?',(sid,))
    with pytest.raises(ValueError,match='изменился'):
        persist(repo, job, saved['snapshot'], saved['report'], [], period_changes={})
    with pytest.raises(ValueError,match='изменился'):
        repo.retry_job(jid)
    with repo.connect() as db:
        assert db.execute('SELECT COUNT(*) FROM world_history_v3').fetchone()[0]==count
    assert repo.get_snapshot(sid)==before


@pytest.mark.extraction_current
def test_phone_and_failed_arrival_share_budget_and_resume_only_arrival(tmp_path, monkeypatch):
    import engine
    from backend.repositories.preparation import Repository
    from backend.services.provider_attempt import identity
    from devtools.narrative_test_world import load_fixture
    repo = Repository(tmp_path/'arrival.sqlite')
    sid = load_fixture(repo,'long-term')['save']
    snapshot = repo.get_snapshot(sid)
    snapshot['world_state']['meta']['communication'].update(presentation='phone',social=True)
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?',(json.dumps(snapshot),sid))
    stages = []
    def fail_arrival(**kwargs):
        stage = identity()['stage']
        stages.append(stage)
        if stage=='long_term_arrival':
            raise RuntimeError('scripted unavailable provider')
        yield from quiet_provider(**kwargs)
    monkeypatch.setattr(engine,'chat_stream',fail_arrival)
    req = dict(amount=1,unit='months',event_mode='predictable')
    jid = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=req))
    engine.run_job(repo.path,jid,engine.Worker())
    assert repo.get_job(jid)['status']=='saved',repo.get_job(jid)['error']
    report = repo.get_snapshot(sid)['last_long_term_advance']
    assert stages[-2:]==['social_activity','long_term_arrival']
    assert report['llm_calls']==len(stages)<=report['estimated_calls']
    assert report['actual_target']==report['requested_target'] and report['stop_reason']=='arrival_error'
    assert report['resumable'] and report['pending_stages']==['arrival']
    monkeypatch.setattr(engine,'chat_stream',quiet_provider)
    continuation = repo.get_save(sid)['state']['last_long_term_advance']['continuation']
    finish = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(continuation,max_llm_calls=1)))
    engine.run_job(repo.path,finish,engine.Worker())
    assert repo.get_job(finish)['status']=='saved',repo.get_job(finish)['error']
    final = repo.get_snapshot(sid)['last_long_term_advance']
    assert final['execution_id']==report['execution_id'] and final['periods']==[]
    assert final['actual_target']==report['requested_target'] and final['resumable']
    assert final['estimated_calls']==2 and final['arrival_draft']
    assert final['previous_calls']==len(stages) and final['llm_calls']==1
    assert [r['stage'] for r in repo.request_log(job_id=finish)]==['long_term_arrival']
    continuation = repo.get_save(sid)['state']['last_long_term_advance']['continuation']
    verify = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(continuation,max_llm_calls=1)))
    engine.run_job(repo.path, verify, engine.Worker())
    assert [r['stage'] for r in repo.request_log(job_id=verify)]==['long_term_arrival_check']
    final = repo.get_snapshot(sid)['last_long_term_advance']
    assert not final['resumable'] and not final['pending_stages']


@pytest.mark.extraction_current
def test_zero_budget_retry_with_paid_provider_requires_no_credentials(tmp_path, monkeypatch):
    import engine
    from backend.repositories.preparation import Repository
    from devtools.narrative_test_world import load_fixture
    repo = Repository(tmp_path/'zero.sqlite')
    sid = load_fixture(repo,'long-term')['save']
    config = dict(CONFIG, provider='deepseek', long_term_advance=dict(amount=1,unit='years',max_llm_calls=0))
    monkeypatch.setattr(engine, 'launch', lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, 'deepseek_key', lambda *args: pytest.fail('unexpected credential lookup'))
    monkeypatch.setattr(engine, 'chat_stream', lambda **kwargs: pytest.fail('unexpected provider call'))
    jid = engine.submit(repo, sid, kind='long_term', config=config)
    repo.job_progress(jid, 'stopped')
    engine.retry(repo, jid, config)
    engine.run_job(repo.path, jid, engine.Worker(epoch=1))
    assert repo.get_job(jid)['status']=='saved' and repo.request_log(job_id=jid)==[]


@pytest.mark.extraction_current
def test_auto_five_year_advance_finishes_after_midnight_boundary_and_extra_extraction(tmp_path, monkeypatch):
    import engine
    from backend.repositories.preparation import Repository
    from backend.runtime_v3.models import ScheduledEvent
    from backend.services.provider_attempt import identity
    from devtools.narrative_test_world import load_fixture

    repo = Repository(tmp_path / 'auto-interval.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    snapshot = repo.get_snapshot(sid)
    state = snapshot['world_state']
    start = state['meta']['world_time'] = 1205
    state['meta']['calendar'].update(start_date='2026-07-10', start_minute=start)
    target = target_minute(state, 5, 'years')
    midnight = target - 1205
    state['scheduled_events']['last_day'] = ScheduledEvent(
        id='last_day', character_ids=['qa_background_000'], description='Срок сдачи проекта',
        due_minute=midnight, commitment=True).model_dump()
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?', (json.dumps(snapshot), sid))

    stages = []
    def provider(**kwargs):
        stage = identity()['stage']
        stages.append(stage)
        if stage == 'long_term_extraction' and stages.count(stage) == 1:
            yield '{"coverage":"unknown"}'
        elif stage == 'long_term_repair':
            yield '{"coverage":"quiet","episodes":[]}'
        else:
            yield from quiet_provider(**kwargs)
    monkeypatch.setattr(engine, 'chat_stream', provider)
    jid = repo.begin_job(sid, '', 'long_term', dict(CONFIG, long_term_advance=dict(amount=5, unit='years')))
    engine.run_job(repo.path, jid, engine.Worker())
    assert repo.get_job(jid)['status'] == 'saved', repo.get_job(jid)['error']
    report = repo.get_snapshot(sid)['last_long_term_advance']
    assert report['periods'][-2]['end'] == midnight
    assert (report['periods'][-1]['start'], report['actual_target']) == (midnight, target)
    assert report['chapter'] and not report['resumable']
    assert stages[-2:] == ['long_term_arrival', 'long_term_arrival_check']
    assert stages.count('long_term_repair') == 1
    assert report['estimated_calls'] < len(stages) == report['llm_calls'] <= report['max_llm_calls'] == 64
