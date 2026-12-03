"""LTA/4 uses real job, History, variant, budget and prompt paths with a local author."""
import json

import pytest

import engine
from backend.repositories import advance_chronicle
from backend.repositories.preparation import Repository
from backend.runtime_v3.calendar import current_time
from backend.runtime_v3.long_term_calendar import chapter_timeline, target_minute
from backend.services.provider_attempt import identity
from devtools.narrative_test_world import load_fixture
from test_long_term_advance import fixture
from test_narrative_test_world import CONFIG
from test_sequential_long_term import quiet_provider


@pytest.mark.extraction_current
@pytest.mark.parametrize('first_reply', ['budget', 'transport', 'missing_menu', 'plain'])
def test_retry_chapter_as_variant_of_same_turn(tmp_path, monkeypatch, first_reply):
    repo = Repository(tmp_path/'chapter.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    before = repo.get_snapshot(sid)
    choice_rows = [dict(text=f'Изучить лист {i}', speech=None) for i in range(6)]
    prompts = []
    def provider(**kwargs):
        if identity()['stage'] != 'long_term_arrival':
            yield from quiet_provider(**kwargs)
            return
        prompts.append(list(kwargs['messages']))
        if len(prompts) == 1 and first_reply == 'transport':
            raise RuntimeError('test provider unavailable')
        if len(prompts) == 1 and first_reply == 'missing_menu':
            yield json.dumps(dict(scene='Листы лежат на столе.', chapter_title=['bad']))
        elif len(prompts) == 1 and first_reply == 'plain':
            yield 'Листы лежат на столе.'
        else:
            yield json.dumps(dict(scene='Листы разложены на столе.', actions=choice_rows, chapter_title='Старые карты'))
    monkeypatch.setattr(engine, 'chat_stream', provider)
    def commit(kind, **config):
        jid = repo.begin_job(sid, '', kind, dict(CONFIG, **config))
        engine.run_job(repo.path, jid, engine.Worker())
        assert repo.get_job(jid)['status'] == 'saved', repo.get_job(jid)['error']
        return jid, repo.list_turns(sid)[-1]

    first, source = commit('long_term', long_term_advance=dict(amount=1, unit='months',
                          max_llm_calls=0 if first_reply=='budget' else 48))
    changes = json.loads(source['changes_json'])
    assert changes['retry_chapter']
    assert 'chapter_number' not in changes
    if first_reply != 'budget':
        assert repo.get_snapshot(sid)['last_long_term_advance']['pending_stages'] == ['arrival']
    save = repo.get_snapshot(sid)
    head = save['history_head']
    count = len(repo.list_turns(sid))
    with pytest.raises(ValueError):
        repo.begin_job(sid, '', 'regenerate', dict(CONFIG, _retry_chapter_variant='sibling'))
    retry, turn = commit('regenerate', _retry_chapter_variant=source['active_variant_id'], _retry_scene_limit=2, target_turn_id=source['id'])
    assert [r['stage'] for r in reversed(repo.request_log(job_id=retry))] == ['long_term_arrival', 'long_term_arrival_check']
    assert len(prompts) == (1 if first_reply == 'budget' else 2)
    assert prompts[0] == prompts[-1]
    wire = json.loads(next(m['content'].split('\n',1)[1] for m in prompts[-1] if m['content'].startswith('Текущий ввод\n')))
    assert wire['player_input'] == '' and 'chapter_title' in wire['response_format']
    assert current_time(save['world_state'])['date'] in wire['chapter_opening']['arrival']
    assert turn['id'] == source['id'] and len(repo.list_turns(sid)) == count
    assert turn['user_text'] == '' and len(json.loads(turn['choices_json'])) == 6
    new = repo.get_snapshot(sid)
    assert new['world_state'] == save['world_state']
    assert new['chapter_number'] == 2 and new['last_long_term_advance']['previous_calls'] == len(repo.request_log(job_id=first))
    with repo.connect() as db:
        parent = lambda h: db.execute('SELECT parent_id FROM world_history_v3 WHERE id=?',(h,)).fetchone()[0]
        assert parent(new['history_head']) == parent(head)
    book = advance_chronicle.read(repo, sid, turn['id'], turn['active_variant_id'])
    original_diagnostic = advance_chronicle.diagnostic_report(repo, sid, first)
    assert original_diagnostic['variant_id'] == source['active_variant_id']
    assert original_diagnostic['report']['llm_calls'] == save['last_long_term_advance']['llm_calls']
    assert original_diagnostic['report'].get('pending_stages') == save['last_long_term_advance'].get('pending_stages')
    retry_diagnostic = advance_chronicle.diagnostic_report(repo, sid, retry)
    assert retry_diagnostic['variant_id'] == turn['active_variant_id']
    assert retry_diagnostic['report']['llm_calls'] == 2
    assert book['chapter']['title'] == 'Старые карты' and book['chapter']['number'] == 2
    repo.select_variant(sid, turn['id'], source['active_variant_id'], repo.get_save(sid)['revision'])
    assert repo.get_snapshot(sid) == save
    repo.rollback_last(sid, advance_variant=source['active_variant_id'])
    assert repo.get_snapshot(sid)['world_state'] == before['world_state']


@pytest.mark.parametrize('years', [1,5,20,100,200])
def test_title_clock_uses_runtime_calendar_and_bounded_divisions(years):
    state = fixture()['world_state']
    profile=state['meta']['calendar']['profile']
    profile.update(system='custom', month_lengths=[35]*13, month_names=[str(i) for i in range(12)]+['Пепла'])
    state['meta']['calendar']['start_date']='0001-13-35'
    start=state['meta']['world_time']
    end=target_minute(state,years,'years')
    ruler=chapter_timeline(state,start,end)
    assert ruler['samples'][0]['label']=='35 Пепла 1'
    assert ruler['samples'][-1]==dict(label=f'35 Пепла {1+years}', elapsed=f'{years} г.')
    assert 2<=len(ruler['samples'])<=161 and 2<=len(ruler['ticks'])<=26
    assert ruler['days']==35*13*years


def test_fourth_contract_measures_weeks_in_the_world_calendar():
    from backend.runtime_v3.long_term import run
    before = fixture()
    before['world_state']['meta']['calendar']['profile'].update(system='custom', month_lengths=[30], month_names=['Иней'],
                                                               weekday_names=['Свет','Дождь','Снег','Ветер','Заря'])
    for contract, days in ((3,21),(4,15)):
        _, _, report = run(before, dict(amount=3,unit='weeks',max_llm_calls=0),
                           config=dict(CONFIG,_lta_contract=contract,_extraction_contract=11))
        assert report['actual_target']-report['start'] == days*1440


@pytest.mark.extraction_current
def test_rollback_all_segments_after_resume(tmp_path, monkeypatch):
    repo = Repository(tmp_path/'segments.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    before = repo.get_snapshot(sid)
    count = len(repo.list_turns(sid))
    monkeypatch.setattr(engine, 'chat_stream', quiet_provider)
    request = dict(amount=5, unit='years', autonomy='full', max_llm_calls=2)
    for limit in [2,64]:
        jid = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(request,max_llm_calls=limit)))
        engine.run_job(repo.path,jid,engine.Worker())
        assert repo.get_job(jid)['status']=='saved'
        request = repo.get_save(sid)['state']['last_long_term_advance'].get('continuation')
    assert not request and repo.get_snapshot(sid)['chapter_number'] == 2
    assert len(repo.list_turns(sid)) == count + 2
    last = repo.list_turns(sid)[-1]
    repo.rollback_last(sid, repo.get_save(sid)['revision'], advance_variant=last['active_variant_id'])
    restored = repo.get_snapshot(sid)
    assert restored['history_head']==before['history_head'] and restored['world_state']==before['world_state']
    assert len(repo.list_turns(sid))==count and 'chapter_number' not in restored


@pytest.mark.extraction_current
def test_restart_after_chapter_receipt_does_not_buy_the_scene_again(tmp_path, monkeypatch):
    from backend.repositories.runtime import RuntimeStorage
    repo = Repository(tmp_path/'receipt.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    before = repo.get_snapshot(sid)
    monkeypatch.setattr(engine, 'chat_stream', quiet_provider)
    jid = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(amount=1,unit='months')))
    write = RuntimeStorage.save_lta_checkpoint
    def crash(storage, job, snapshot, *args, **kwargs):
        if snapshot.get('_public_arrival'):
            raise OSError('lost acknowledgement')
        return write(storage,job,snapshot,*args,**kwargs)
    with monkeypatch.context() as m:
        m.setattr(RuntimeStorage,'save_lta_checkpoint',crash)
        engine.run_job(repo.path,jid,engine.Worker())
    assert repo.get_job(jid)['status']=='error' and repo.get_snapshot(sid)==before
    count = len(repo.request_log(job_id=jid))
    repo.retry_job(jid)
    monkeypatch.setattr(engine,'chat_stream',lambda **kw: pytest.fail('duplicated request'))
    engine.run_job(repo.path,jid,engine.Worker(epoch=1))
    assert repo.get_job(jid)['status']=='saved' and len(repo.request_log(job_id=jid))==count
    assert repo.list_turns(sid)[-1]['assistant_text']=='Тихое утро.'


def test_opening_prompt_includes_accepted_role_and_respects_pov():
    from backend.runtime_v3.models import Fact, WorldHistoryV3
    from backend.services.long_term_advance import arrival_context
    from test_long_term_agency import simulate, occurrence
    before = fixture()
    after, history, report = simulate('full', dict(scene_steps=[occurrence()], role_changes=[dict(
        actor_id='a', kind='education', title='Практика реставратора', perceived_by=['a'])]), before=before)
    private = 'Адрес тайного склада за заставой'
    world = after['world_state']
    world['facts']['private'] = Fact(id='private', text=private, visibility='secret', character_ids=['b']).model_dump()
    report.update(chapter_contract=True)
    messages = arrival_context(after, before, WorldHistoryV3().to_dict(), report,
                               dict(CONFIG, _extraction_contract=11), history, [], None, 2000)
    assert 'Практика реставратора' in str(messages)
    assert private not in str(messages)


@pytest.mark.extraction_current
def test_contradictory_apartment_is_rejected_and_only_the_chapter_is_corrected(tmp_path, monkeypatch):
    repo = Repository(tmp_path/'grounding.sqlite')
    sid = load_fixture(repo,'long-term')['save']
    before = repo.get_snapshot(sid)
    world = before['world_state']
    from backend.runtime_v3.models import Location
    world['locations']['qa_workshop'] = Location(id='qa_workshop',name='Мастерская').model_dump()
    world['camera'].update(location_id='qa_workshop',present_character_ids=['qa_kirill'])
    world['characters']['qa_kirill']['location_id']='qa_workshop'
    with repo.connect() as db:
        db.execute('UPDATE saves SET state_json=? WHERE id=?',(json.dumps(before),sid))
    offered = []
    def author(**options):
        stage = identity()['stage']
        if stage == 'long_term_arrival_check':
            query = json.loads(options['messages'][-1]['content'])
            wrong = 'квартире' in query['text']
            assert query['canon']['location_id']=='qa_workshop'
            # The simulated reader extracts a conflicting place and cast from prose.
            yield json.dumps(dict(location_id='flat' if wrong else 'qa_workshop',
                                  present_ids=['qa_timur'] if wrong else [],time_consistent=True,contradiction=False))
        elif stage == 'long_term_arrival':
            offered.append(options['messages'])
            text = 'В квартире Тимур помешивает ужин.' if len(offered)==1 else 'В мастерской на столе лежит незаконченная карта.'
            yield json.dumps(dict(scene=text,chapter_title='Поля карты',actions=[dict(text=f'Рассмотреть лист {n}',speech=None) for n in range(6)]))
        else:
            yield from quiet_provider(**options)
    monkeypatch.setattr(engine,'chat_stream',author)
    jid = repo.begin_job(sid,'','long_term',dict(CONFIG,long_term_advance=dict(amount=1,unit='months')))
    engine.run_job(repo.path,jid,engine.Worker())
    assert repo.get_job(jid)['status']=='saved',repo.get_job(jid)['error']
    first = repo.get_snapshot(sid)
    report = first['last_long_term_advance']
    assert report['stop_reason']=='arrival_error' and 'chapter' not in report
    turn = repo.list_turns(sid)[-1]
    assert 'ужин' not in turn['assistant_text']
    # Restart and use the same final snapshot with a fresh explicit two-call allowance.
    repo = Repository(repo.path)
    retry = repo.begin_job(sid,'','regenerate',dict(CONFIG,_retry_chapter_variant=turn['active_variant_id'],_retry_scene_limit=2))
    engine.run_job(repo.path,retry,engine.Worker())
    assert repo.get_job(retry)['status']=='saved',repo.get_job(retry)['error']
    assert {r['stage'] for r in repo.request_log(job_id=retry)}=={'long_term_arrival','long_term_arrival_check'}
    assert 'противоречит' in str(offered[-1])
    assert repo.get_snapshot(sid)['world_state']==first['world_state']
    assert 'В мастерской' in repo.list_turns(sid)[-1]['assistant_text']


@pytest.mark.extraction_current
def test_diagnostic_export_is_scoped_to_job_and_respects_private_transport(tmp_path, monkeypatch):
    repo = Repository(tmp_path/'context.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    request = dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2)
    jid = repo.begin_job(sid, '', 'long_term', dict(CONFIG,long_term_advance=request))
    with pytest.raises(LookupError):
        advance_chronicle.diagnostic_report(repo, sid+1, jid)
    assert advance_chronicle.diagnostic_report(repo, sid, jid)['report'] is None
    monkeypatch.setattr(engine, 'chat_stream', quiet_provider)
    engine.run_job(repo.path, jid, engine.Worker())
    audit = advance_chronicle.diagnostic_report(repo, sid, jid)
    assert audit['report']['periods'] and audit['report']['llm_calls'] == 2
    assert audit['report']['request']['autonomy'] == 'natural'
    assert 'world_state' not in audit
    with repo.connect() as db:
        db.execute("UPDATE llm_requests SET config_json=json_set(config_json,'$.private_artifacts',1) WHERE job_id=?", (jid,))
    assert advance_chronicle.diagnostic_report(repo, sid, jid) is None
