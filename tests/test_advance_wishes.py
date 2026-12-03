import pytest

from backend.runtime_v3 import advance_chronicle
from backend.runtime_v3.long_term import run
from lta_wishes_fixture import household, WISH, reply
from test_long_term_advance import fixture
from test_long_term_agency import CONFIG


def simulate(mode='authored', autonomy='full', limit=12, before=None, **options):
    before = before or household(fixture())
    calls = []
    def generate(stage, messages, *args, **kwargs):
        calls.append(stage)
        return [reply(stage, messages)]
    after, history, report = run(before, dict(amount=1, unit='years', max_llm_calls=limit, wishes=WISH,
        autonomy=autonomy, wish_mode=mode, **options), generate=generate,
        config=dict(CONFIG, _lta_contract=4, _wish_tracking=True))
    return before, after, history, report, calls


@pytest.mark.parametrize('mode', ['authored','desired'])
def test_partner_and_shared_home_require_separate_accepted_outcomes(mode):
    before, after, history, report, calls = simulate(mode)
    w1, w2 = report['wish_threads']
    assert w1['actors'] == ['ilya','sonya'] and w2['actors'] == ['ilya','sonya','murph']
    assert w1['complete'] and w2['complete'], (report['diagnostics'], w1, w2)
    assert w2['attempts'] > w1['attempts'] == 1
    state = after['world_state']
    assert any({r['source_id'],r['target_id']} == {'ilya','sonya'} and r['kind']=='partner' and r['status']=='active'
               for r in state['objective_relations'].values())
    assert {r['actor_id'] for r in state['residences'].values() if r['location_id']=='flat' and r['status']=='active'} == {'ilya','sonya','murph'}
    book = advance_chronicle.build(before, after, [history])
    assert [w['status'] for w in book['wishes']] == ['fulfilled','fulfilled'], book['wishes']
    assert not any(w['status']!='unfulfilled' for w in advance_chronicle.build(before, after, [history], current_facts=set())['wishes'])
    previous_home_facts = {'home-ilya','home-murph'}
    redacted = advance_chronicle.build(before, after, [history], current_facts=previous_home_facts)
    assert redacted['wishes'][1]['status'] == 'unfulfilled'
    assert report['llm_calls'] == len(calls) <= 12
    assert set(calls) == {'long_term_narrative','long_term_extraction'}
    # General fact visibility cannot override social-domain disclosure rules.
    moved = next(r for r in state['residences'].values() if r['actor_id']=='sonya')
    fid = moved['fact_id']
    state['facts'][fid]['visibility'] = 'public'
    del state['knowledge']['ilya:'+fid]
    assert advance_chronicle.build(before, after, [history])['wishes'][1]['status'] == 'unfulfilled'


@pytest.mark.parametrize('mode', ['predictable', 'balanced', 'unpredictable', 'fateful'])
@pytest.mark.parametrize('autonomy', ['player_controlled', 'natural', 'full'])
def test_three_year_authored_periods_respect_policy_and_player_decision(mode, autonomy):
    snapshot = household(fixture())
    calls = []

    def generate(stage, messages, *args, **kwargs):
        calls.append(stage)
        return [reply(stage, messages)]

    after, history, report = run(snapshot, dict(amount=3, unit='years', autonomy=autonomy,
        event_mode=mode, wish_mode='authored', wishes=WISH, max_llm_calls=32), generate=generate,
        config=dict(CONFIG, _lta_contract=4, _lta_recovery=True, _wish_tracking=True))
    wishes = advance_chronicle.build(snapshot, after, [history])['wishes']
    assert report['llm_calls'] == len(calls) <= 32
    assert report['request']['event_mode'] == mode
    if autonomy == 'full':
        assert report['actual_target'] == report['requested_target']
        assert [w['status'] for w in wishes] == ['fulfilled', 'fulfilled']
    else:
        assert report['interruption']['kind'] == 'hero_decision'
        assert report['actual_target'] < report['requested_target']
        assert after['world_state']['objective_relations'] == snapshot['world_state']['objective_relations']
        assert all(w['status'] != 'fulfilled' for w in wishes)


@pytest.mark.parametrize('options,reason', [
    (dict(autonomy='player_controlled'), 'решения игрока'),
    (dict(forbidden=['family','relationships']), 'ограничения'),
    (dict(limit=0), 'бюджета'),
])
def test_authored_wish_preserves_player_authority_and_budget(options, reason):
    before, after, history, report, _ = simulate(**options)
    statuses = advance_chronicle.build(before, after, [history])['wishes']
    assert all(w['status']=='unfulfilled' for w in statuses)
    assert reason in statuses[0]['reason']
    assert before['world_state']['objective_relations'] == after['world_state']['objective_relations']


@pytest.mark.parametrize('status', ['partial', 'unfulfilled'])
def test_npc_wish_can_progress_without_hero_authority_or_leaking_private_scene(status):
    import json
    before = household(fixture())
    wish = 'Соня и Мёрф выступают на ярмарке.'
    scene = 'Соня и Мёрф отложили выступление до следующей ярмарки.'
    def generate(stage, messages, *args, **kwargs):
        from backend.services.structured_extraction import request_schema
        assert wish in str(messages)
        if stage == 'long_term_narrative':
            return [scene]
        assert 'hero_agency' not in request_schema(messages)['required']
        assert 'wish_outcomes' in request_schema(messages)['required']
        return [json.dumps(dict(scene_steps=[dict(kind='occurrence',id='meeting',actor_ids=['sonya','murph'],witnesses=['sonya'],text=scene)],
            wish_outcomes=[dict(wish_id='w1', status=status, obstacle='deferred', evidence=[dict(kind='event',value='meeting')])]))]
    after, history, report = run(before, dict(amount=1,unit='years',max_llm_calls=2,wishes=wish,wish_mode='authored'),
        generate=generate, config=dict(CONFIG,_lta_contract=4,_wish_tracking=True))
    thread = report['wish_threads'][0]
    assert thread['attempts']==1 and not thread['complete']
    proof = thread['proofs'][0] if status=='partial' else thread['obstacle']
    assert proof['event'] in {e['id'] for e in history['events']}
    public = advance_chronicle.build(before, after, [history])['wishes'][0]
    assert public['status']=='unfulfilled' and scene not in public['reason']
    # A report scoped to a witness can explain the delay or the partial outcome.
    from backend.runtime_v3.advance_wishes import public_results
    allowed = {e['id']:e for e in history['events'] if 'sonya' in e['witnesses']}
    witnessed = public_results(report, after['world_state'], set(), allowed)[0]
    assert witnessed['status']==status and scene in witnessed['reason']


def test_visiting_the_same_location_is_not_living_together():
    before = household(fixture())
    del before['world_state']['residences']['murph']
    before, after, history, report, _ = simulate(before=before)
    assert after['world_state']['characters']['murph']['location_id'] == 'flat'
    wish = report['wish_threads'][1]
    assert wish['proofs'] and not wish['complete']
    public = advance_chronicle.build(before, after, [history])['wishes'][1]
    assert public['status'] == 'partial'


@pytest.mark.extraction_current
def test_continue_after_budget_preserves_wishes_and_does_not_replay_partnership(tmp_path, monkeypatch):
    import json
    import engine
    from backend.repositories.preparation import Repository
    from backend.repositories.advance_chronicle import read
    from backend.services.provider_attempt import identity
    from devtools.narrative_test_world import load_fixture
    from test_narrative_test_world import CONFIG as GAME
    repo = Repository(tmp_path/'wishes.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    snapshot = household(repo.get_snapshot(sid))
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?', (json.dumps(snapshot),sid))
    def provider(**options):
        yield reply(identity()['stage'], options['messages'])
    monkeypatch.setattr(engine, 'chat_stream', provider)
    def commit(request):
        jid = repo.begin_job(sid, '', 'long_term', dict(GAME, long_term_advance=request))
        engine.run_job(repo.path, jid, engine.Worker())
        assert repo.get_job(jid)['status'] == 'saved', repo.get_job(jid)['error']
        turn = repo.list_turns(sid)[-1]
        return read(repo,sid,turn['id'],turn['active_variant_id'])
    first = commit(dict(amount=1,unit='years',max_llm_calls=2,autonomy='full',wish_mode='authored',wishes=WISH))
    assert [w['status'] for w in first['wishes']] == ['fulfilled','pending']
    continuation = repo.get_save(sid)['state']['last_long_term_advance']['continuation']
    assert continuation['wish_mode'] == 'authored'
    with pytest.raises(ValueError):
        repo.begin_job(sid, '', 'long_term', dict(GAME,long_term_advance=dict(continuation,wish_mode='desired')))
    final = commit(dict(continuation,max_llm_calls=48))
    assert [w['status'] for w in final['wishes']] == ['fulfilled','fulfilled']
    stored = Repository(repo.path).get_snapshot(sid)['last_long_term_advance']
    assert stored['wish_threads'][0]['attempts'] == 1 and stored['previous_calls'] == 2


def test_later_period_can_confirm_a_rolled_forward_change_without_repeating_it():
    import json
    from backend.services.structured_extraction import request_schema
    before = household(fixture())
    extraction_calls = 0
    def generate(stage, messages, *args, **kwargs):
        nonlocal extraction_calls
        if stage == 'long_term_narrative':
            return ['Соня согласилась встречаться с Ильёй.']
        extraction_calls += 1
        assert 'wish_outcomes' in request_schema(messages)['required']
        if extraction_calls == 1:
            wire = json.loads(reply(stage, messages))
            wire['wish_outcomes'] = []
        else:
            wire = dict(hero_agency=dict(domains=[],choice='routine',conflicts_with_limits=False),
                wish_outcomes=[dict(wish_id='w1',status='fulfilled',
                    evidence=[dict(kind='relation',actor='ilya',target='sonya',value='partner')])])
        return [json.dumps(wire)]
    after, _, report = run(before,dict(amount=1,unit='years',max_llm_calls=4,autonomy='full',
        wishes=WISH.split('. ')[0]+'.',wish_mode='authored'),generate=generate,
        config=dict(CONFIG,_lta_contract=4,_wish_tracking=True))
    assert extraction_calls == 2 and report['wish_threads'][0]['complete']
    assert len(after['world_state']['objective_relations']) == 1


@pytest.mark.extraction_current
@pytest.mark.parametrize('fault,reason', [('missing_agency','lta_assessment_missing'),
                                         ('bad_json','long_term_outcome_invalid'),
                                         ('wrong_home','residence_transition_invalid')])
def test_three_year_recovery_with_off_topic_scene_and_bad_extraction(tmp_path, monkeypatch, fault, reason):
    """First period replays the reported off-topic result, with anonymized names/IDs."""
    import engine
    import json
    from backend.repositories.preparation import Repository
    from backend.repositories.advance_chronicle import read
    from backend.services.provider_attempt import identity
    from backend.runtime_v3.calendar import current_time
    from devtools.narrative_test_world import load_fixture
    from test_narrative_test_world import CONFIG as GAME

    repo = Repository(tmp_path/'advance.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    snapshot = household(repo.get_snapshot(sid))
    state = snapshot['world_state']
    minute = state['meta']['world_time']//1440*1440+21*60+6
    state['meta'].update(world_time=minute)
    state['meta']['calendar'].update(start_date='2026-07-10', start_minute=minute)
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?',(json.dumps(snapshot),sid))
    first_period = True
    damaged = False
    repaired = False
    relation = dict(kind='relation', actor='ilya', target='sonya', value='partner')
    home = dict(kind='household', actor='sonya', target='flat', co_residents=['ilya','murph'])
    duty = 'Дежурная закрыла смену вместо отсутствующего сотрудника и ушла.'
    def provider(**options):
        nonlocal first_period, damaged, repaired
        stage = identity()['stage']
        messages = options['messages']
        if stage == 'long_term_arrival_check':
            yield reply(stage,messages)
            return
        current = json.loads(next(m['content'].split('\n',1)[1] for m in messages if m['content'].startswith('Текущий ввод\n')))
        direction = current['player_input']
        w1 = '"wish_id": "w1"' in direction
        w2 = '"wish_id": "w2"' in direction
        if first_period and stage=='long_term_narrative':
            assert w1 and w2
            yield json.dumps(dict(plan=[dict(line='Семья')],episodes=[dict(day=1, actor_ids=['ilya'],text=duty)]))
            return
        if first_period:
            first_period = False
            # Same semantic response as the July report: staffing and a family
            # thread, external agency, no relationship, home or wish receipt.
            delta = dict(scene=dict(situation=duty,elapsed_minutes=0,ending=dict(location_id='flat',present_ids=[])),
                character_changes=[dict(id='qa_vera',situation=duty,emotion='усталость',evidence=duty)],
                thread_changes=[dict(id='family',state=duty,relevance=.8,evidence=duty)],
                hero_agency=dict(domains=[],choice='external',conflicts_with_limits=False,assent_steps=[]),wish_outcomes=[])
            yield json.dumps(dict(episodes=[dict(episode=1,delta=delta)],coverage='isolated_scene'))
            return
        source=reply(stage,messages)
        if stage=='long_term_narrative' and (w1 or w2):
            yield json.dumps(dict(json.loads(source),wish_targets=[dict(wish_id='w1',evidence=[relation]),dict(wish_id='w2',evidence=[home])]))
        elif stage in ('long_term_extraction','long_term_repair') and (w1 or w2):
            wire=json.loads(source)['episodes'][0]['delta']
            wire['wish_outcomes']=[]  # No model claim; actual records must satisfy the intended target.
            if not damaged and ((w2 and not w1) if fault=='wrong_home' else w1):
                damaged=True
                if fault=='bad_json':
                    yield '{"scene_steps": ['
                    return
                if fault=='missing_agency':
                    wire.pop('hero_agency')
                else:
                    wire['residence_changes'][0]['location_id']='unknown-apartment'
            elif stage=='long_term_repair':
                feedback = str(messages)
                assert ('Expecting' if fault=='bad_json' else reason) in feedback
                if fault=='wrong_home':
                    assert 'Runtime v3: unknown residence location' in feedback
                repaired=True
            response = json.dumps(dict(episodes=[dict(episode=1,delta=wire)],coverage='interval'))
            if fault == 'bad_json' and stage == 'long_term_repair':
                # The provider completed normally but missed the final episode's closing brace.
                response = response.replace('}}], "coverage":', '}], "coverage":')
                with pytest.raises(json.JSONDecodeError):
                    json.loads(response)
            yield response
        else:
            yield source
    monkeypatch.setattr(engine,'chat_stream',provider)
    from backend.repositories.runtime import RuntimeStorage
    publish = RuntimeStorage.save_lta_progress
    progress = []

    def observe(storage, job, snapshot):
        publish(storage, job, snapshot)
        progress.append(dict(snapshot))

    monkeypatch.setattr(RuntimeStorage, 'save_lta_progress', observe)
    def play(request):
        jid=repo.begin_job(sid,'','long_term',dict(GAME,long_term_advance=request))
        engine.run_job(repo.path,jid,engine.Worker())
        assert repo.get_job(jid)['status']=='saved',repo.get_job(jid)['error']
        return jid
    play(dict(amount=3,unit='years',autonomy='full',wish_mode='authored',wishes=WISH,max_llm_calls=2))
    seen = [p['stage'] for p in progress]
    assert seen[-1] == 'error' and 'chapter' not in seen and 'scene' not in seen
    assert progress[-1]['calls'] == 2
    assert all(a['sequence'] < b['sequence'] for a, b in zip(progress, progress[1:]))
    progress.clear()
    repo=Repository(repo.path)
    partial=repo.get_snapshot(sid)['last_long_term_advance']
    assert partial['actual_target'] < partial['requested_target']
    assert all(not w['complete'] for w in partial['wish_threads'])
    with pytest.raises(ValueError,match='переход'):
        repo.begin_job(sid,'Осмотреть кухню','turn',dict(GAME))
    resume=repo.get_save(sid)['state']['last_long_term_advance']['continuation']
    jid=play(dict(resume,max_llm_calls=32))
    assert damaged and repaired
    seen = [p['stage'] for p in progress]
    assert seen.count('authored') >= 2 and seen.count('extract') >= 2
    assert 'validate' in seen and seen.count('repair') == 1
    assert seen.index('chapter') < seen.index('scene') < seen.index('chronicle') < seen.index('complete')
    assert progress[-1]['confirmed'] == 2 and progress[-1]['minute'] == progress[-1]['target']
    repo=Repository(repo.path)
    new=repo.get_snapshot(sid)
    report=new['last_long_term_advance']
    turn=repo.list_turns(sid)[-1]
    if fault == 'bad_json':
        assert any(d['code']=='extraction_object_terminator_restored' and d['request_id']
                   for d in report['diagnostics'])
    assert report['periods'][0]['start']==partial['actual_target']
    assert current_time(new['world_state'])['date']=='2029-07-10' and current_time(new['world_state'])['time']=='21:06'
    assert all(w['complete'] for w in report['wish_threads'])
    assert any(r['kind']=='partner' and r['status']=='active' for r in new['world_state']['objective_relations'].values())
    assert {r['actor_id'] for r in new['world_state']['residences'].values()
            if r['location_id']=='flat' and r['status']=='active'}=={'ilya','sonya','murph'}
    assert [r['status'] for r in read(repo,sid,turn['id'],turn['active_variant_id'])['wishes']]==['fulfilled','fulfilled']
    assert len(json.loads(turn['choices_json']))==6 and 'Соня вешает' in turn['assistant_text']
    stages=[r['stage'] for r in repo.request_log(job_id=jid)]
    assert stages.count('long_term_repair')==1 and stages.count('long_term_arrival')==1 and len(stages)<=32


def test_specific_stops_without_consuming_optional_budget_or_uncommitted_time():
    import json
    from backend.runtime_v3.calendar import current_time
    before=household(fixture())
    request=dict(amount=3,unit='years',wish_mode='authored',autonomy='full',wishes=WISH,max_llm_calls=32)
    config=dict(CONFIG,_lta_contract=4,_wish_tracking=True,_lta_recovery=True)
    def silent(stage,*args,**kwargs):
        yield ('Дежурная закрыла смену.' if stage=='long_term_narrative' else json.dumps(dict(
            hero_agency=dict(domains=[],choice='external',conflicts_with_limits=False), wish_outcomes=[])))
    _, _, stalled=run(before,request,config=config,generate=silent)
    assert stalled['stop_reason']=='story_review' and stalled['resumable']
    assert stalled['llm_calls']==4 and len(stalled['periods'])==2
    def offline(*args,**kwargs):
        raise OSError('offline')
    after, _, interrupted=run(before,request,config=config,generate=offline)
    assert interrupted['stop_reason']=='provider_error' and interrupted['resumable']
    assert interrupted['llm_calls']==1 and not interrupted['periods']
    assert current_time(after['world_state'])==current_time(before['world_state'])


def test_wish_aliases_do_not_choose_a_namesake():
    from backend.runtime_v3.advance_wishes import threads
    before=household(fixture())
    sonya=next(c for c in before['character_cards'] if c['id']=='sonya')
    sonya.update(name='Софья Антонова', aliases=['Софи'])
    before['world_state']['characters']['sonya']['display_name']='Софья'
    for name in ('Соней','Софья Антонова','Софи'):
        assert threads(before,'Илья разговаривает с '+name)[0]['actors']==['ilya','sonya']
    second=next(c for c in before['character_cards'] if c['id']=='murph')
    second['name']='София Мирова'
    assert 'sonya' not in threads(before,'Соня дома.')[0]['actors']
    assert threads(before,'Илья пришёл к Мерф.')[0]['actors']==['ilya','murph']
