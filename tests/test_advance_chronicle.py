"""LTA 03 reads the selected SQLite lineage without writing Knowledge or calling a provider."""
from copy import deepcopy
import json

import pytest

from backend.repositories import advance_chronicle, portraits
from backend.runtime_v3.advance_chronicle import build
from backend.runtime_v3.models import Character, Fact
from backend.runtime_v3.long_term import run
from backend.services.draft_portraits import default_descriptor
from backend.services.portrait_assets import decode_image
from test_long_term_agency import CONFIG, simulate, occurrence
from test_long_term_advance import fixture
from test_portraits import image


def test_chronicle_keeps_witnessed_intermediate_transitions_and_omits_private_sources():
    before = fixture()
    after, batch, report = simulate('full', dict(scene_steps=[occurrence()], role_changes=[
        dict(actor_id='a', kind='education', title='Практика реставратора', perceived_by=['a'])]), before=before)
    world = after['world_state']
    role, = world['roles'].values()
    opened = next(c for c in batch['state_changes'] if c.get('kind') == 'roles')
    closed = deepcopy(role)
    closed.update(status='closed', closure_fact_id=role['fact_id'])
    # The actor has already left the role at the final boundary. Both accepted
    # transitions still belong in the chronology.
    world['roles'][role['id']] = closed
    batch['state_changes'].append(dict(opened, before=role, after=closed, minute=opened['minute']+1))
    hidden = 'СКРЫТОЕ СОДЕРЖАНИЕ'
    world['characters']['private-npc'] = Character(id='private-npc').model_dump()
    after['character_cards'].append(dict(id='private-npc', name=hidden, fields={}))
    world['facts']['secret'] = Fact(id='secret', text=hidden, visibility='secret', story_secret=True).model_dump()
    batch['events'] += [dict(id='private', text=hidden, participants=['private-npc'], witnesses=['b']),
                        dict(id='sealed', text=hidden, participants=['a'], witnesses=['a'], fact_ids=['secret'])]
    batch['state_changes'].append(dict(kind='developmental_stage', entity='private-npc', before='child', after='adult'))
    report['accepted'].append(dict(summaries=[hidden], event_ids=['private']))
    report['unresolved'].append(dict(id=hidden, reason='rejected'))
    expected_knowledge = deepcopy(world['knowledge'])
    result = build(before, after, [batch])
    assert result['rejected']
    assert hidden not in str(result) and 'private-npc' not in str(result)
    transitions = [e for e in result['timeline'] if e['category'] == 'Образование']
    assert [(e['before'], e['after']) for e in transitions] == [(None, 'Действует'), ('Действует', 'Завершено')]
    assert transitions[0]['minute'] < transitions[1]['minute']
    assert not any(c['category'] == 'Образование' for p in result['people'] for c in p['changes'])
    assert expected_knowledge == world['knowledge']


@pytest.mark.parametrize('controlled', ['a', None])
def test_observing_an_npc_never_grants_their_private_knowledge_or_dossier(controlled):
    before = fixture()
    after, batch, _ = run(before, dict(amount=1, unit='years', max_llm_calls=0), config=CONFIG)
    hidden = 'Личное знание наблюдаемого NPC'
    for snapshot in (before, after):
        snapshot['world_state']['camera'].update(controlled_actor_id=controlled, pov_actor_id='b')
    world = after['world_state']
    world['facts']['secret'] = Fact(id='secret', text=hidden, story_secret=True, visibility='secret').model_dump()
    world['knowledge']['b:secret'] = dict(actor_id='b', fact_id='secret', status='known')
    world['characters']['b']['physical_state'] = hidden
    batch['events'] += [
        dict(id='visible', text='Открытая встреча', minute=10, witnesses=['b'], participants=['b']),
        dict(id='private', text=hidden, minute=11, witnesses=['b'], participants=['b'], fact_ids=['secret'])]
    result = build(before, after, [batch])
    assert hidden not in str(result)
    assert any(e['label'] == 'Открытая встреча' for e in result['timeline'])
    assert any(p['id'] == 'b' for p in result['people'])


@pytest.mark.parametrize('mode,years', [('auto', 8), ('manual', 8), ('none', 1), ('auto', 1)])
def test_compare_snapshot_art_including_age_changes_within_one_band(mode, years):
    before = fixture()
    actor = before['world_state']['characters']['a']
    actor.update(birth_date='2014-01-01', developmental_stage='child')
    if mode != 'none':
        actor['procedural_portrait'] = default_descriptor('a', 'child', actor, age_style='child')
        if mode == 'manual':
            actor['procedural_portrait'].update(visual_age_mode='manual', visual_age='elderly')
    if years == 1:
        actor['birth_date'] = '2016-01-01'
    after, history, _ = run(before, dict(amount=years, unit='years', max_llm_calls=0), config=CONFIG)
    person = next(p for p in build(before, after, [history])['people'] if p['id'] == 'a')
    assert person['hero']
    assert person['after']['age'] - person['before']['age'] == years
    left, right = (person[k]['procedural_portrait'] for k in ('before','after'))
    if mode == 'auto' and years == 8:
        assert right == dict(left, stage='adult', visual_age='young_adult')
    else:
        assert left == right
        assert 'Портрет' not in {c['label'] for c in person['changes']}


def test_hidden_visual_fields_and_trait_replacement_leave_no_row():
    before = fixture()
    world = before['world_state']
    world['characters']['b']['birth_date'] = '2014-01-01'
    world['meta']['visual_field_facts'] = {'b':{'Возраст':['gate'], 'Внешность':['gate']}}
    world['facts']['gate'] = Fact(id='gate', text='частная биография', visibility='secret').model_dump()
    after, history, _ = run(before, dict(amount=8, unit='years', max_llm_calls=0), config=CONFIG)
    private = 'Недоступная привычка'
    item = dict(field='habits', text=private, source_ids=['offscreen'], witnesses=['b'])
    after['world_state']['characters']['b']['personality'] = dict(items={'habit':item})
    history['state_changes'].append(dict(kind='personality_delta', entity='b', before={'habit':None}, after={'habit':item}))
    report = build(before, after, [history])
    assert all(p['id'] != 'b' for p in report['people'])
    assert all('b' not in e['actors'] for e in report['timeline'])
    assert private not in str(report)


@pytest.mark.extraction_current
def test_sqlite_variant_assets_regeneration_legacy_reload_and_rollback(tmp_path, monkeypatch):
    import engine
    from fastapi.testclient import TestClient
    from backend.api.app import create_app
    from devtools.narrative_test_world import load_fixture, ACTOR_ID
    from test_narrative_test_world import CONFIG as GAME
    app = create_app(tmp_path/'chronicle.sqlite', recover=False)
    repo = app.state.repository
    client = TestClient(app)
    sid = load_fixture(repo, 'long-term')['save']
    cid = ACTOR_ID
    before = repo.get_snapshot(sid)
    before['world_state']['characters'][cid].update(birth_date='2000-01-01', developmental_stage='adult')
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?', (json.dumps(before),sid))
    data = decode_image(image(), 'image/png')
    ref = portraits.edit(repo, sid, cid, repo.get_save(sid)['revision'], image=data)['portrait']
    def forbidden(**kwargs):
        pytest.fail('A calendar-only job or report read called a provider.')
    monkeypatch.setattr(engine, 'chat_stream', forbidden)
    def commit(kind):
        jid = repo.begin_job(sid, '', kind, dict(GAME, long_term_advance=dict(amount=8, unit='years', max_llm_calls=0)))
        engine.run_job(repo.path, jid, engine.Worker())
        assert repo.get_job(jid)['status'] == 'saved', repo.get_job(jid)['error']
        assert repo.request_log(job_id=jid) == []
        t = repo.list_turns(sid)[-1]
        url = f"/api/saves/{sid}/turns/{t['id']}/chronicle/{t['active_variant_id']}"
        return t, url
    turn, url = commit('long_term')
    result = client.get(url)
    assert result.status_code == 200
    assert 'no-store' in result.headers['cache-control']
    person = next(p for p in result.json()['people'] if p['id'] == cid)
    assert person['before']['portrait']['asset_id'] == ref['asset_id']
    asset = f"{url}/{cid}/before/{ref['asset_id']}"
    assert client.get(asset).content == data[0]
    sibling, other = commit('regenerate')
    assert client.get(url).status_code == client.get(asset).status_code == 404
    assert client.get(other).json() == result.json()
    repo.select_variant(sid, turn['id'], turn['active_variant_id'], repo.get_save(sid)['revision'])
    assert client.get(other).status_code == 404
    portraits.edit(repo, sid, cid, repo.get_save(sid)['revision'], portrait_id=ref['id'], remove=True)
    assert client.get(asset).content == data[0]
    assert client.get(f"{url}/nobody/before/{ref['asset_id']}").status_code == 404
    # Simulate a stored variant predating report materialization on the same head.
    with repo.connect() as db:
        head = db.execute("SELECT json_extract(after_json,'$.history_head') FROM turns WHERE id=?", (turn['id'],)).fetchone()[0]
        db.execute("UPDATE world_history_v3 SET payload_json=json_remove(payload_json,'$.advance_chronicle') WHERE id=?", (head,))
        old_summary = 'Длительный переход: весна.\nРазрешено групп: 17. Нерешённых причин: 21.'
        db.execute('UPDATE turns SET assistant_text=? WHERE id=?', (old_summary, turn['id']))
    assert client.get(url).json() == result.json()
    assert client.get(f'/api/saves/{sid}').json()['turns'][-1]['assistant_text'] == 'Длительный переход: весна.'
    assert client.get(f"/api/saves/{sid}/playback/{turn['id']}").json()['narrative'] == 'Длительный переход: весна.'
    # Observing the same POV after relinquishing control cannot retain private
    # character or image access from the formerly controlled perspective.
    with repo.connect() as db:
        saved = db.execute('SELECT state_json FROM saves WHERE id=?', (sid,)).fetchone()[0]
        observed = json.loads(saved)
        observed['world_state']['camera'].update(controlled_actor_id=None, pov_actor_id=cid, mode='observer')
        db.execute('UPDATE saves SET state_json=? WHERE id=?', (json.dumps(observed), sid))
    assert not client.get(f'/api/saves/{sid}').json()['turns'][-1]['chronicle_available']
    assert client.get(url).status_code == client.get(asset).status_code == 404
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?', (saved, sid))
    repo.rollback_last(sid)
    assert client.get(url).status_code == client.get(asset).status_code == 404


def test_history_interval_uses_exact_boundary_beyond_tail(tmp_path):
    from backend.repositories.preparation import Repository
    from backend.runtime_v3.repository import append_history
    repo = Repository(tmp_path/'history.sqlite')
    with repo.connect() as db:
        root = append_history(db, None, dict(events=[dict(id='earlier')]))
        head = root
        for i in range(70):
            head = append_history(db, head, dict(events=[dict(id=i)]))
        packets, partial = advance_chronicle.interval(db, root, head)
        assert not partial and [b['events'][0]['id'] for b in packets] == list(range(70))
        assert advance_chronicle.interval(db, 'wrong-boundary', head) == ([], True)


@pytest.mark.extraction_current
def test_semantic_regeneration_selects_its_own_receipts(tmp_path, monkeypatch):
    import engine
    from backend.repositories.preparation import Repository
    from devtools.narrative_test_world import load_fixture
    from test_narrative_test_world import CONFIG as GAME
    from backend.services.provider_attempt import identity as attempt
    from test_long_term_agency import ASSESSMENT
    repo = Repository(tmp_path/'branches.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    label = 'Практика в музее'
    def provider(**kwargs):
        if attempt()['stage'] == 'long_term_extraction':
            delta = dict(hero_agency=ASSESSMENT, role_changes=[dict(
                actor_id='qa_kirill', title=label, kind='education', perceived_by=['qa_kirill'])])
            yield json.dumps(dict(coverage='interval',episodes=[dict(episode=1,delta=delta)]))
        else:
            yield json.dumps(dict(plan=[dict(line=label)],episodes=[dict(day=1,actor_ids=['qa_kirill'],text=label)]))
    monkeypatch.setattr(engine, 'chat_stream', provider)
    def commit(kind):
        jid = repo.begin_job(sid, '', kind, dict(GAME, long_term_advance=dict(amount=5, unit='years',
                                                                              autonomy='full', max_llm_calls=2)))
        engine.run_job(repo.path, jid, engine.Worker())
        assert repo.get_job(jid)['status'] == 'saved', repo.get_job(jid)['error']
        turn = repo.list_turns(sid)[-1]
        return turn, advance_chronicle.read(repo, sid, turn['id'], turn['active_variant_id'])
    original, first = commit('long_term')
    label = 'Практика в театре'
    alternative, second = commit('regenerate')
    assert 'Практика в музее' in str(first) and label not in str(first)
    assert label in str(second) and 'Практика в музее' not in str(second)
    assert repo.get_snapshot(sid)['last_long_term_advance']['story_plan'][0]['line'] == label
    with pytest.raises(LookupError):
        advance_chronicle.read(repo, sid, original['id'], original['active_variant_id'])
    repo.select_variant(sid, original['id'], original['active_variant_id'], repo.get_save(sid)['revision'])
    assert advance_chronicle.read(repo, sid, original['id'], original['active_variant_id']) == first
    assert repo.get_snapshot(sid)['last_long_term_advance']['story_plan'][0]['line'] == 'Практика в музее'
    with pytest.raises(LookupError):
        advance_chronicle.read(repo, sid, alternative['id'], alternative['active_variant_id'])


def test_empty_period_and_private_or_unread_phone_content():
    before = fixture()
    before['world_state']['meta']['communication'].update(presentation='phone', social=True)
    after = deepcopy(before)
    after['last_long_term_advance'] = dict(requested_target=0, status='quiet')
    assert build(before, after, [])['people'] == build(before, after, [])['timeline'] == []
    state = after['world_state']
    # A public feed notification is available before reading the post. Neither
    # the body nor another owner's private correspondence belongs in the report.
    from backend.runtime_v3.smartphone import publish
    publish(state, 'b', 'post', 'post', text='Непрочитанная публикация')
    state['remote_events']['private'] = dict(id='private', channel='TEXT_MESSAGE', sender_id='b', read_by=['c'], world_time=0,
                                            content='Переписка без героя')
    historically_known = deepcopy(state['knowledge'])
    result = build(before, after, [])
    assert [e['label'] for e in result['timeline']] == ['Новая публикация в ленте']
    assert 'Непрочитанная публикация' not in str(result) and 'Переписка без героя' not in str(result)
    assert state['knowledge'] == historically_known
