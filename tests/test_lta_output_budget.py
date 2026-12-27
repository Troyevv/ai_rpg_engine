"""Offline controls for the first interval length incident and stage-only recovery."""
import json
from copy import deepcopy
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

import llm
from backend.api.schemas import ModelConfig
from backend.runtime_v3.long_term import run
from backend.runtime_v3.long_term_agency import continuation_id
from backend.runtime_v3.selectors import ui_view
from backend.runtime_v3.simulation import BackgroundGenerationError, optional_generate
from backend.services.token_budget import interval_output, plan_request, prepare
from backend.services.usage import tracked_stream
from test_engine import db
from test_long_term_advance import fixture
from test_long_term_agency import CONFIG


INTERVAL = dict(CONFIG, _lta_contract=4, _lta_interval=True, _lta_recovery=True)
NARRATIVE = 'long_term_narrative'
EXTRACT = 'long_term_extraction'
PREFIX = '{"plan":[{"line":"Работа"}],"episodes":[{"day":112,"actor_ids":["a","'
QUIET = '{"plan":[{"line":"Работа"}],"episodes":[],"quiet_reason":"Занятия продолжались по расписанию."}'
QUIET_DELTA = '{"coverage":"quiet","episodes":[]}'


def auto():
    # Explicit manual preferences from the report stay inactive in auto mode.
    settings = ModelConfig(model='deepseek-flash', provider='deepseek', budget_mode='auto',
                           context_length=32768, max_tokens=2000, update_tokens=4096).model_dump()
    return prepare(dict(settings, _lta_interval=True), 'long_term')


def test_plan_and_actual_wire_budget_for_reported_interval(db, monkeypatch):
    repo, _, sid = db
    config = auto()
    jid = repo.begin_job(sid, '', 'start', config)
    messages = [dict(role='user', content='Верни JSON с планом и эпизодами.')]
    sent = []
    def create(**payload):
        sent.append(payload)
        historical = payload['max_tokens'] == 2000
        chunks = [SimpleNamespace(choices=[SimpleNamespace(finish_reason='length' if historical else 'stop',
                  delta=SimpleNamespace(content=PREFIX if historical else QUIET))]),
                  SimpleNamespace(choices=[], usage={'prompt_tokens':14078, 'completion_tokens':2000 if historical else 44})]
        return MockStream(chunks)
    client = Mock()
    client.chat.completions.create = create
    monkeypatch.setattr(llm, 'OpenAI', lambda **kwargs: client)
    target = interval_output(config, 225463, 3, 2)
    assert target == 6720 and config['max_tokens'] == 2000
    assert interval_output(config, 1440, 1, 0) < target
    assert interval_output(dict(config, budget_mode='manual'), 225463, 3, 2) == 2000
    clipped = dict(config, _budget_caps=dict(config['_budget_caps'], max_output=3500))
    assert interval_output(clipped, 225463, 3, 2) == 3500
    for limit in [2000, target]:
        with pytest.raises(llm.OutputLimitReached) if limit == 2000 else nullcontext():
            list(tracked_stream(repo, llm.chat_stream, jid, NARRATIVE, config, messages, model=config['model'],
                                provider='deepseek', max_tokens=limit, require_complete=True, api_key='fixture'))
        with repo.connect() as conn:
            row = conn.execute('SELECT * FROM llm_requests WHERE job_id=? ORDER BY rowid DESC LIMIT 1', (jid,)).fetchone()
        assert json.loads(row['config_json'])['max_tokens'] == sent[-1]['max_tokens'] == limit
        assert json.loads(row['diagnostics_json'])['budget_plan']['output_allowance'] == limit
        assert row['finish_reason'] == ('length' if limit == 2000 else 'stop')
        assert row['response_text'] == (PREFIX if limit == 2000 else QUIET)
        assert (row['input_tokens'],row['output_tokens']) == (14078, 2000 if limit == 2000 else 44)
    assert plan_request(config, 'narrative', messages, config['max_tokens'])['visible_target'] == 1000


class MockStream:
    def __init__(self, chunks, failure=None):
        self.chunks, self.failure = chunks, failure
    def __iter__(self):
        yield from self.chunks
        if self.failure:
            raise self.failure
    def close(self):
        pass


@pytest.mark.parametrize('failure,code', [
    (httpx.ReadError('disconnected'), 'network'), (httpx.ReadTimeout('no data'), 'timeout'),
    (None, 'incomplete_response'),
])
def test_chat_stream_cause_survives_adapter(monkeypatch, failure, code):
    client = Mock()
    client.chat.completions.create.return_value = MockStream([], failure)
    monkeypatch.setattr(llm, 'OpenAI', lambda **kw:client)
    def provider(stage):
        return llm.chat_stream('deepseek-flash', [], provider='deepseek', api_key='fixture', require_complete=True)
    with pytest.raises(BackgroundGenerationError) as error:
        list(optional_generate(provider)(NARRATIVE))
    assert (error.value.code, error.value.stage) == (code, NARRATIVE)


@pytest.mark.parametrize('reply,code', [(PREFIX, 'incomplete_response'), ('{"episodes":123}', 'invalid_structure')])
def test_partial_plan_never_becomes_history(reply, code):
    before = fixture()
    after, _, report = run(before, dict(amount=3, unit='years', max_llm_calls=2), config=INTERVAL,
                           generate=lambda *args, **kw:[reply])
    assert report['failure'] == {'stage':NARRATIVE,'code':code}
    assert not report['periods'] and report['actual_target'] == report['start']
    assert 'interval_draft' not in report and after['world_state']['meta']['world_time'] == report['start']


def test_narrative_length_reschedules_shorter_interval_without_repeating_period():
    before = fixture()
    periods = []
    def provider(stage, messages, *args, **kw):
        if stage == EXTRACT:
            return [QUIET_DELTA]
        current = next(m['content'] for m in messages if m['content'].startswith('Текущий ввод\n'))
        window = json.loads(json.loads(current.split('\n', 1)[1])['player_input'].splitlines()[0])
        periods.append((window['start']['world_time'], window['minutes']))
        if len(periods) == 2:
            raise llm.OutputLimitReached()
        return [QUIET]
    request = dict(amount=3, unit='years', max_llm_calls=4)
    after, _, report = run(before, request, generate=provider, config=INTERVAL)
    assert len(report['periods']) == 1 and report['failure']['code'] == 'output_limit'
    after = json.loads(json.dumps(after))
    resume = continuation_id(after, report)
    _, _, next_report = run(after, dict(request, resume_id=resume, max_llm_calls=2), generate=provider, config=INTERVAL)
    assert periods[0][0] < periods[1][0] == periods[2][0] == report['actual_target']
    assert periods[2][1] == periods[1][1] // 2 and len(next_report['periods']) == 1


def test_extraction_timeout_restores_only_extraction_across_checkpoint_and_continuation():
    before = fixture()
    request = dict(amount=2, unit='weeks', max_llm_calls=2)
    saved = []
    def checkpoint(snapshot, report):
        saved.append(deepcopy(dict(snapshot=snapshot, report=report)))
    def provider(stage, *args, **kw):
        if stage == EXTRACT:
            raise TimeoutError()
        return [QUIET]
    after, _, report = run(before, request, generate=provider, config=INTERVAL, stage_checkpoint=checkpoint)
    assert report['failure'] == dict(stage=EXTRACT,code='timeout')
    assert not report['periods'] and saved[-1]['report']['interval_draft']['narrative']['quiet_reason']
    assert 'interval_draft' not in ui_view(after)['last_long_term_advance']
    def restored(stage, *args, **kw):
        assert stage == EXTRACT
        return [QUIET_DELTA]
    # A restarted worker counts the paid Narrative receipt against the same job.
    _, _, restarted = run(before, request, generate=restored, recovered=saved[-1], spent=1, config=INTERVAL)
    assert restarted['actual_target'] == restarted['requested_target'] and restarted['llm_calls'] == 2
    resume = continuation_id(after, report)
    _, _, extended = run(after, dict(request, resume_id=resume, max_llm_calls=1), generate=restored, config=INTERVAL)
    assert extended['actual_target'] == extended['requested_target'] and extended['llm_calls'] == 1
    assert 'interval_draft' not in extended


def test_length_in_extraction_splits_global_episode_ranges_and_resumes_only_missing_range():
    request = dict(amount=2, unit='weeks', max_llm_calls=3)
    calls = []
    def provide(stage, messages, *args, **kwargs):
        calls.append(stage)
        if stage == NARRATIVE:
            return [json.dumps(dict(plan=['Work'], episodes=[
                dict(day=d, offset_minutes=12, actor_ids=['b'], text='Work continues.') for d in (1, 2)]))]
        scope = messages[-1]['content']
        if '1–1' in scope or '2–2' in scope:
            number = 1 if '1–1' in scope else 2
            return [json.dumps(dict(coverage='interval', episodes=[dict(episode=number, delta={})]))]
        raise llm.OutputLimitReached()
    after, _, report = run(fixture(), request, config=INTERVAL, generate=provide)
    assert report['llm_calls'] == 3 and not report['periods']
    assert report['interval_draft']['ranges'] == [[2,2]]
    _, _, final = run(after, dict(request, resume_id=continuation_id(after, report), max_llm_calls=1),
                      config=INTERVAL, generate=provide)
    assert calls == [NARRATIVE, EXTRACT, EXTRACT, EXTRACT]
    assert final['actual_target'] == final['requested_target']
    assert [e['minute']-report['start'] for e in final['periods'][0]['episodes']] == [1452, 2892]


def test_slow_sse_with_keepalives_survives_multiple_read_windows(monkeypatch):
    """Scale the SDK read timeout for a real loopback SSE stream without waiting minutes."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from time import sleep
    from openai import OpenAI

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            for _ in range(16):
                self.wfile.write(b': keep-alive\n\n')
                self.wfile.flush()
                sleep(.05)
            chunk = dict(id='slow', object='chat.completion.chunk', created=0, model='fixture',
                         choices=[dict(index=0, delta=dict(content=QUIET), finish_reason='stop')])
            self.wfile.write(('data: ' + json.dumps(chunk) + '\n\ndata: [DONE]\n\n').encode())
        def log_message(self, *args):
            pass

    with HTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = Thread(target=server.handle_request, daemon=True)
        worker.start()
        def client(**kwargs):
            assert kwargs['timeout'] == 60.0 and kwargs['max_retries'] == 0
            return OpenAI(base_url=f'http://127.0.0.1:{server.server_port}/v1', api_key='fixture',
                          timeout=httpx.Timeout(2, read=.35), max_retries=0)
        monkeypatch.setattr(llm, 'OpenAI', client)
        assert ''.join(llm.chat_stream('deepseek-flash', [], provider='deepseek', api_key='fixture', require_complete=True)) == QUIET
        worker.join(2)
        assert not worker.is_alive()


@pytest.mark.extraction_current
@pytest.mark.parametrize('receipt_only', [False, True])
def test_sqlite_worker_retry_after_author_result_only_dispatches_extraction(tmp_path, monkeypatch, receipt_only):
    import engine
    from backend.repositories.preparation import Repository
    from backend.repositories.runtime import RuntimeStorage
    from backend.services.provider_attempt import identity
    from devtools.narrative_test_world import load_fixture
    from test_sequential_long_term import quiet_provider

    repo = Repository(tmp_path / 'interval.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    before = repo.get_snapshot(sid)
    jid = repo.begin_job(sid, '', 'long_term', dict(CONFIG,long_term_advance=dict(amount=2,unit='weeks',max_llm_calls=2)))
    monkeypatch.setattr(engine, 'chat_stream', quiet_provider)
    write = RuntimeStorage.save_lta_checkpoint
    def lost_worker(self, job, snapshot, report, *args, **kwargs):
        if not receipt_only or not report.get('interval_draft'):
            write(self, job, snapshot, report, *args, **kwargs)
        if report.get('interval_draft'):
            raise OSError('lost worker after durable author result')
    with monkeypatch.context() as patch:
        patch.setattr(RuntimeStorage, 'save_lta_checkpoint', lost_worker)
        engine.run_job(repo.path,jid,engine.Worker())
    assert repo.get_job(jid)['status'] == 'error' and repo.get_snapshot(sid) == before
    def retry(**kwargs):
        assert identity()['stage'] == EXTRACT
        yield from quiet_provider(**kwargs)
    repo = Repository(repo.path)
    repo.retry_job(jid)
    monkeypatch.setattr(engine,'chat_stream',retry)
    engine.run_job(repo.path,jid,engine.Worker(epoch=1))
    assert repo.get_job(jid)['status'] == 'saved'
    after = repo.get_snapshot(sid)['last_long_term_advance']
    assert after['llm_calls'] == 2 and len(after['periods']) == 1
    assert after['start'] < after['actual_target'] == after['periods'][0]['end']
    assert after['stop_reason'] == 'budget'
    assert [r['stage'] for r in repo.request_log(job_id=jid)].count(NARRATIVE) == 1


def test_automatic_interval_dispatch_uses_its_window_and_cast():
    from backend.services.token_budget import interval_extraction_output, interval_visible
    from context_builder import estimate

    config = dict(auto(), _extraction_contract=11, _lta_contract=4, _lta_recovery=True)
    limits = {}
    def author(stage, messages, limit, *args, **kwargs):
        limits[stage] = limit
        if stage == NARRATIVE:
            assert f'{interval_visible(config, limit)} токенов' in messages[-1]['content']
        return [QUIET if stage == NARRATIVE else QUIET_DELTA]
    before = fixture()
    request = dict(amount=2, unit='weeks', max_llm_calls=2)
    _, _, report = run(before, request, config=config, generate=author)
    assert len(report['periods']) == 1
    threads = sum(t['status'] in ('active', 'developing') for t in before['world_state']['threads'].values())
    assert limits[NARRATIVE] == interval_output(config, report['actual_target']-report['start'], threads, 0)
    assert limits[NARRATIVE] > config['max_tokens']
    assert limits[EXTRACT] == interval_extraction_output(config, estimate([{'content':'[]'}]), 0)


def test_saved_repair_missing_one_brace_resumes_to_target_with_original_episode_numbers():
    # A previous worker checkpointed the author and an unsuccessful Extraction.
    # A fresh, complete repair ends the final episode's delta but omits the row's brace.
    req = dict(amount=2, unit='weeks', max_llm_calls=2)
    draft = dict(plan=['Training'], episodes=[
        dict(day=day, actor_ids=['b'], text='The apprentice studies.') for day in (1, 2)])
    def first_worker(stage, *args, **kwargs):
        return [json.dumps(draft) if stage == NARRATIVE else '{"coverage":"interval","episodes":false}']
    stop, _, previous = run(fixture(), req, config=INTERVAL, generate=first_worker)
    assert previous['failure']['stage'] == EXTRACT and previous['interval_draft']['feedback']
    rows = [dict(episode=1, delta={}), dict(episode=2, delta=dict(role_changes=[
        dict(actor_id='b', kind='education', title='Apprentice', perceived_by=['b'])]))]
    reply = json.dumps(dict(coverage='interval', episodes=rows, wish_outcomes=[dict(status='fulfilled')]))
    reply = reply.replace('}}], "wish_outcomes"', '}], "wish_outcomes"')
    with pytest.raises(json.JSONDecodeError):
        json.loads(reply)
    def resumed(stage, *args, **kwargs):
        assert stage == 'long_term_repair'
        return [reply]
    after, history, report = run(stop, dict(req, resume_id=continuation_id(stop, previous), max_llm_calls=1),
                                 config=INTERVAL, generate=resumed)
    assert report['llm_calls'] == 1 and report['actual_target'] == report['requested_target']
    assert [x['number'] for x in report['periods'][0]['episodes']] == [1, 2]
    assert any(r['title'] == 'Apprentice' for r in after['world_state']['roles'].values())
    assert history['state_changes'] and any(d['code']=='extraction_object_terminator_restored' for d in report['diagnostics'])


@pytest.mark.parametrize('reply', [
    '{"coverage":"interval","episodes":[{"episode":1,"delta":{"x":',
    '{"episodes":[{"episode":1,"delta":{"x":false,"x":true}] }',
    '{"coverage":"interval","episodes":[{"episode":1,"delta":{"x":]}]}',
    '{"episodes":[{"episode":1,"delta":{}] trailing',
    '{"episodes":[{"episode":1,"delta":{"rows":[{"value":1]}}]}',
    '{"episodes":[],"metadata":[{"value":1]}',
])
def test_ambiguous_or_unfinished_json_cannot_be_normalized(reply):
    from backend.runtime_v3.long_term_interval import extraction_payload
    with pytest.raises(ValueError):
        extraction_payload(reply)


def test_identical_nested_fields_do_not_cost_an_extra_period_extraction():
    from backend.runtime_v3.long_term_interval import extraction_payload
    from backend.runtime_v3.structured_payload import DuplicateKey
    reply = '{"episodes":[{"episode":1,"delta":{"scene":{"situation":"Дома"},"scene":{"situation":"Дома"}}}]}'
    wire, warning = extraction_payload(reply, version=11)
    assert wire['episodes'][0]['delta']['scene']=={'situation':'Дома'}
    assert warning == dict(code='identical_extraction_fields', fields=['scene'])
    with pytest.raises(DuplicateKey):
        extraction_payload(reply,version=10)
    with pytest.raises(DuplicateKey):
        extraction_payload('{"episodes":[{"delta":{"ok":true,"ok":1}}]}', version=11)


def test_complementary_scene_fragments_keep_call_and_endpoint_without_guessing_conflicts():
    from backend.runtime_v3.long_term_interval import extraction_payload
    from backend.runtime_v3.structured_payload import DuplicateKey
    reply = ('{"episodes":[{"episode":1,"delta":{"scene":{"situation":"Звонок"},'
             '"scene":{"remote_interactions":[{"actor_id":"b"}]}}}]}')
    wire, warning = extraction_payload(reply, version=11)
    assert wire['episodes'][0]['delta']['scene']==dict(situation='Звонок', remote_interactions=[dict(actor_id='b')])
    assert warning['code']=='split_episode_scene'
    with pytest.raises(DuplicateKey):
        extraction_payload(reply, version=10)
    with pytest.raises(DuplicateKey):
        extraction_payload(reply.replace('remote_interactions','situation'), version=11)


def test_unrecoverable_batch_splits_and_resumes_with_completed_range_intact():
    request = dict(amount=2, unit='weeks', max_llm_calls=3)
    calls = []
    def provider(stage, messages, *args, **kw):
        if stage == NARRATIVE:
            assert not calls
            calls.append('author')
            return [json.dumps(dict(plan=['Study'], episodes=[dict(day=i, actor_ids=['b'], text='In class.') for i in (1, 2)]))]
        scope = messages[-1]['content']
        if '1–1' in scope or '2–2' in scope:
            n = 1 if '1–1' in scope else 2
            calls.append(n)
            return [json.dumps(dict(coverage='interval', episodes=[dict(episode=n, delta={})]))]
        calls.append('malformed')
        return ['{"episodes":[{"episode":1,"delta":}]}']
    stop, _, previous = run(fixture(), request, config=INTERVAL, generate=provider)
    assert previous['interval_draft']['ranges'] == [[2, 2]]
    assert previous['actual_target'] == previous['start']
    _, _, report = run(stop, dict(request, resume_id=continuation_id(stop, previous), max_llm_calls=1),
                       config=INTERVAL, generate=provider)
    assert calls == ['author', 'malformed', 1, 2]
    assert report['actual_target'] == report['requested_target']
    assert any(d['code']=='extraction_json_range_split' and (d['first'],d['last'])==(1,2) for d in report['diagnostics'])


@pytest.mark.extraction_current
@pytest.mark.parametrize('level,game_level,multiplier', [('off','high',1),('low','off',3),('high','off',4)])
def test_lta_thinking_wire_and_combined_budget(tmp_path, monkeypatch, level, game_level, multiplier):
    import engine
    from backend.repositories.preparation import Repository
    from backend.services.provider_attempt import identity
    from devtools.narrative_test_world import load_fixture
    from test_sequential_long_term import quiet_provider

    repo = Repository(tmp_path/'thinking.sqlite')
    sid = load_fixture(repo, 'long-term')['save']
    config = ModelConfig(model='deepseek-flash',provider='deepseek',budget_mode='auto',thinking=game_level).model_dump()
    request = dict(amount=2, unit='weeks', max_llm_calls=2)
    if level != 'off':
        request['thinking'] = level
    jid = repo.begin_job(sid,'','long_term',dict(config,long_term_advance=request))
    sent = {}
    thinking_tokens = 120 if level != 'off' else 0
    def text_for(stage):
        return ''.join(quiet_provider()) if stage != 'long_term_repair' else QUIET_DELTA
    def chat(**payload):
        stage = identity()['stage']
        sent[identity()['request_id']] = payload['max_tokens']
        assert payload['extra_body']['thinking']['type'] == ('disabled' if level=='off' else 'enabled')
        assert payload.get('reasoning_effort') == (None if level=='off' else level)
        assert ('temperature' in payload) == (level=='off')
        return MockStream([SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop',
            delta=SimpleNamespace(content=text_for(stage), reasoning_content='PRIVATE_REASONING'))],
            usage=dict(prompt_tokens=500,completion_tokens=240,completion_tokens_details=dict(reasoning_tokens=thinking_tokens)))])
    def responses(**payload):
        stage = identity()['stage']
        first_extraction = len(sent) == 1
        sent[identity()['request_id']] = payload['max_output_tokens']
        assert payload['reasoning']['effort'] == ('none' if level=='off' else level)
        assert ('temperature' in payload) == (level=='off')
        body = '{"coverage":"invalid"}' if first_extraction else text_for(stage)
        return MockStream([dict(type='response.output_text.delta',delta=body),
            dict(type='response.completed',response=dict(status='completed',
                 output=[dict(type='reasoning'),dict(type='message',content=[dict(type='output_text',text=body)])],
                 usage=dict(input_tokens=500,output_tokens=240,output_tokens_details=dict(reasoning_tokens=thinking_tokens))))])
    client = Mock()
    client.chat.completions.create.side_effect = chat
    client.responses.create.side_effect = responses
    monkeypatch.setattr(llm,'OpenAI',lambda **kw:client)
    engine.run_job(repo.path,jid,engine.Worker(api_key='offline-test'))
    assert repo.get_job(jid)['status']=='saved',repo.get_job(jid)['error']
    partial = repo.get_snapshot(sid)
    assert partial['last_long_term_advance']['failure']['stage'] == EXTRACT
    resume = continuation_id(partial, partial['last_long_term_advance'])
    # An API client can omit the mode on resume. The leading narrator's mode
    # must not replace the original LTA choice.
    next_request = dict(amount=2, unit='weeks', max_llm_calls=32, resume_id=resume)
    resumed = repo.begin_job(sid,'','long_term',dict(config,long_term_advance=next_request))
    engine.run_job(repo.path,resumed,engine.Worker(api_key='offline-test'))
    assert repo.get_snapshot(sid)['last_long_term_advance']['chapter']
    rows = repo.request_log(job_id=jid) + repo.request_log(job_id=resumed)
    assert {NARRATIVE, EXTRACT, 'long_term_repair','long_term_arrival','long_term_arrival_check'} <= {r['stage'] for r in rows}
    for row in rows:
        stage = row['stage']
        plan = row['diagnostics']['budget_plan']
        assert row['thinking']==level and sent[row['id']]==plan['output_allowance']==row['max_tokens']
        assert row['output_tokens']==240 and row['reasoning_tokens']==thinking_tokens
        assert 'PRIVATE_REASONING' not in row['response_text']
        if stage in (NARRATIVE,EXTRACT,'long_term_repair') and level != 'off':
            assert sent[row['id']]==plan['visible_target'] * multiplier
            assert plan['visible_target'] + plan['reasoning_reserve'] == sent[row['id']]
    variant = repo.begin_job(sid, '', 'regenerate', config)
    assert json.loads(repo.get_job(variant)['config_json'])['thinking'] == level
    assert config['thinking']==game_level


def test_manual_lta_thinking_respects_output_ceiling():
    from backend.services.token_budget import interval_extraction_output
    cfg = prepare(dict(auto(), thinking='high', budget_mode='manual',context_length=32768,
                       max_tokens=5000,update_tokens=6000), 'long_term')
    messages = [dict(role='user',content='JSON')]
    for stage, limit in [(NARRATIVE, interval_output(cfg, 20160, 2, 1)),
                         (EXTRACT, interval_extraction_output(cfg, 8000, 3))]:
        assert plan_request(cfg,stage,messages,limit)['output_allowance'] == (5000 if stage==NARRATIVE else 6000)
    assert plan_request(cfg, 'social_activity', messages, 5500)['output_allowance'] == 5500


def test_thinking_only_length_receipt_counts_reasoning_once(db, monkeypatch):
    from backend.services.usage import cost
    repo, _, sid = db
    config = prepare(dict(auto(), thinking='high'), 'long_term')
    jid = repo.begin_job(sid, '', 'start', config)
    limit = interval_output(config, 1440, 0, 0)
    client = Mock()
    client.chat.completions.create.return_value = MockStream([SimpleNamespace(
        choices=[SimpleNamespace(finish_reason='length', delta=SimpleNamespace(content=None,reasoning_content='private'))],
        usage=dict(prompt_tokens=64,completion_tokens=limit,prompt_cache_hit_tokens=0,
                   completion_tokens_details=dict(reasoning_tokens=limit)))])
    monkeypatch.setattr(llm,'OpenAI',lambda **kw:client)
    with pytest.raises(llm.OutputLimitReached):
        list(tracked_stream(repo,llm.chat_stream,jid,NARRATIVE,config,[dict(role='user',content='JSON')],
                            provider='deepseek',model=config['model'],max_tokens=limit,api_key='offline',require_complete=True))
    row, = repo.request_log(job_id=jid)
    assert row['finish_reason']=='length' and row['response_text']==''
    assert row['output_tokens']==row['reasoning_tokens']==row['max_tokens']==limit
    assert row['cost_usd']==cost(64,limit,0,row['pricing'])
