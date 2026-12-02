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
    assert [w['status'] for w in first['wishes']] == ['fulfilled','unfulfilled']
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
