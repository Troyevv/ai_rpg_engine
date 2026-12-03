"""HTTP adapter. Authoritative state lives in repositories, never in a connection."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import engine
import llm
from character_links import linked_markdown
from backend.api.schemas import (World, Named, Generation, Turn, Retry, Revision, AbandonJob, Scene,
                                 Models, ModelIdentity, Load, Preferences, Markdown, Credential, VariantSelection, Actor, DocumentChange, Camera, Motivation, RelationshipEdit, Presentation)
from backend.repositories.preparation import Repository
from backend.runtime_v3.surfaces import visible_turn_text
from backend.services.preparation import Preparation
from backend.services.scene import scene_metadata
from backend.services.coordinator import LOCAL_MODEL_LOCK
from backend.services.credentials import Credentials

ROOT = Path(__file__).resolve().parents[2]
ACTIVE = ('generating', 'extracting', 'validating')


def create_app(db_path=None, recover=True):
    from backend.build_info import server_build
    from backend.runtime_v3.narrative_frame import SPEECH_CONTRACT_ID
    running_build = server_build()
    repo = Repository(db_path)
    preparation = Preparation(repo)
    credentials = Credentials(repo)
    from backend.api.chat import install as install_chat

    @asynccontextmanager
    async def lifespan(app):
        if recover:
            app.state.chat.recover()
            with repo.connect() as db:
                db.execute("UPDATE portrait_proposals SET status='interrupted' WHERE status='running'")
                stale = [r['id'] for r in db.execute("SELECT id FROM preparation_jobs WHERE status='generating'")]
                interrupted = [r[0] for r in db.execute("SELECT id FROM game_jobs WHERE status IN ('generating','extracting','validating')")]
                db.execute("UPDATE game_jobs SET status='stopped',error='Сервер перезапущен. Можно повторить запрос.' WHERE json_extract(config_json,'$._published_scene') IS NULL AND status IN ('generating','extracting','validating')")
                db.execute("UPDATE llm_requests SET status='interrupted' WHERE status='running'")
            for jid in interrupted:
                repo.recover_interrupted_scene(jid)
            for jid in stale:
                preparation.stop(jid)
        yield
        app.state.chat.shutdown()
        with repo.connect() as db:
            games = [r['id'] for r in db.execute("SELECT id FROM game_jobs WHERE status IN ('generating','extracting','validating')")]
            drafts = [r['id'] for r in db.execute("SELECT id FROM preparation_jobs WHERE status='generating'")]
        for jid in games:
            engine.stop(repo, jid)
        for jid in drafts:
            preparation.stop(jid)

    app = FastAPI(title='AI RPG Engine', version='2.0.0', lifespan=lifespan)
    install_chat(app, repo, credentials)
    from backend.api.protagonist import install as install_protagonist
    install_protagonist(app,repo,credentials)
    from backend.api.narrative_policy import install as install_narrative_policy
    install_narrative_policy(app,repo)
    from backend.api.portraits import register as register_portraits
    register_portraits(app,repo)
    from backend.api.portrait_proposals import install as install_portrait_proposals
    install_portrait_proposals(app,repo,credentials)
    from backend.api.remote import install as install_remote
    install_remote(app,repo)
    from backend.api.npc_review import install as install_npc_review
    install_npc_review(app, repo, credentials)
    app.state.repository = repo
    app.state.preparation = preparation

    @app.middleware('http')
    async def same_origin(request, call_next):
        origin = request.headers.get('origin')
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and origin and urlsplit(origin).netloc != request.headers.get('host'):
            return JSONResponse({'detail': 'Запрос с другого origin отклонён.'}, status_code=403)
        return await call_next(request)

    @app.exception_handler(ValueError)
    async def value_error(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409)

    @app.exception_handler(sqlite3.Error)
    async def database_error(request, exc):
        return JSONResponse({'detail': 'Не удалось записать данные. Повтори запрос после завершения текущей операции.'}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Pydantic's default response echoes input, which may include API keys.
        # Preflight needs field-level feedback before any workspace is created.
        # Return only validator messages/paths, never input, ctx or the request body.
        if request.url.path == '/api/world-creation/validate':
            return JSONResponse({'detail': [
                {'loc': list(e['loc']), 'msg': e['msg'], 'type': e['type']}
                for e in exc.errors()
            ]}, status_code=422)
        return JSONResponse({'detail': 'Некорректный запрос', 'fields': [list(e['loc']) for e in exc.errors()]}, status_code=422)

    @app.get('/api/health')
    def health():
        return {'service': 'ai-rpg-engine', 'version': '2.0.0', 'status': 'ready',
                'backend_build': running_build, 'choice_contract': SPEECH_CONTRACT_ID}

    @app.post('/api/_shutdown')
    def shutdown(request: Request):
        expected = os.getenv('RPG_CONTROL_TOKEN')
        if not expected or not secrets.compare_digest(request.headers.get('x-control-token', ''), expected):
            raise HTTPException(403, 'Недоступно')
        with repo.connect() as db:
            games = [r['id'] for r in db.execute("SELECT id FROM game_jobs WHERE status IN ('generating','extracting','validating')")]
            drafts = [r['id'] for r in db.execute("SELECT id FROM preparation_jobs WHERE status='generating'")]
        for jid in games:
            engine.stop(repo, jid)
        for jid in drafts:
            preparation.stop(jid)
        if hasattr(app.state, 'shutdown'):
            app.state.shutdown()
        return {'ok': True}

    @app.get('/api/worlds')
    def worlds(deleted: bool = False):
        if not deleted:
            return repo.list_worlds()
        with repo.connect() as db:
            return [dict(r) for r in db.execute('SELECT id,name,version,created_at FROM worlds WHERE deleted=1 ORDER BY id DESC')]

    @app.post('/api/worlds')
    def create_world(body: World):
        return repo.get_world(repo.save_world(body.name, body.markdown.lstrip('\ufeff')))

    @app.get('/api/worlds/{wid}')
    def world(wid: int):
        w = repo.get_world(wid)
        w['scene_meta'] = scene_metadata(w['state'])
        w['presentation'] = repo.get_presentation(wid)
        return w

    @app.get('/api/worlds/{wid}/presentation')
    def presentation(wid: int):
        return repo.get_presentation(wid)

    @app.put('/api/worlds/{wid}/presentation')
    def set_presentation(wid: int, body: Presentation):
        return repo.set_presentation(wid, body.theme_id)

    @app.get('/api/worlds/{wid}/saves')
    def saves(wid: int):
        repo.get_world(wid)
        return repo.list_saves(wid)

    @app.post('/api/worlds/{wid}/saves')
    def create_save(wid: int, body: Named):
        return repo.get_save(repo.create_save(wid, body.name))

    def job(jid):
        if jid.startswith('prep_'):
            value = repo.preparation_job(jid)
            value['live'] = preparation.live(jid)
        else:
            value = repo.get_job(jid)
            value['live'] = engine.live(jid)
        value['repairs'] = json.loads(value.get('repair_diagnostics_json') or '[]')
        value['warnings'] = json.loads(value.get('warnings_json','[]'))
        result = repo.public_job(value)
        if result.get('narrative'):
            result['narrative'] = visible_turn_text(value.get('kind'), result['narrative'])
        route = result.get('presentation', {})
        if route.get('surface') in ('phone', 'call') and value.get('save_id'):
            owner = repo.get_snapshot(value['save_id'])['world_state']['camera']['controlled_actor_id']
            if route.get('actor_id') != owner:
                result = {**result, 'narrative': '', 'user_text': '', 'error': '', 'warnings': [],
                          'presentation': {'surface': route['surface'], 'actor_id': None, 'call_id': None}}
        return result

    @app.get('/api/saves/{sid}/story-secret-spoilers')
    def story_secret_spoilers(sid: int, revision: int, character_id: str | None = None):
        # Same explicit-author trust boundary as author-state, minimal scope.
        return JSONResponse(repo.story_secret_spoilers(sid, revision, character_id),
                            headers={'Cache-Control': 'no-store'})

    @app.get('/api/saves/{sid}/author-state')
    def author_state(sid: int):
        # Author view, NOT an authorization boundary: like world/draft/document
        # APIs this belongs to the trusted single-user server operator. Never
        # embed it in gameplay responses. See docs/story-secrets.md.
        snapshot = repo.get_snapshot(sid)
        return {'snapshot': snapshot}

    @app.get('/api/saves/{sid}')
    def save(sid: int):
        with repo.read_snapshot():
            return save_view(sid)

    def save_view(sid):
        value = repo.get_save(sid)
        value['scene_meta'] = scene_metadata(value['state'])
        value['turns'] = [{**t, 'choices': json.loads(t['choices_json']), 'changes': json.loads(t['changes_json']),
                           'timing': json.loads(t['timing_json']) if t['timing_json'] else None} for t in repo.list_turns(sid)]
        owner = value['state'].get('controlled_actor_id')
        projected=[]
        for t in value['turns']:
            report_actor=t.pop('chronicle_observer', None)
            report_owner=t.pop('chronicle_owner', None)
            if t['kind']=='long_term':
                t['assistant_text'] = visible_turn_text(t['kind'], t['assistant_text'])
                t['chronicle_available']=report_owner==owner and report_actor==(value['state']['camera'].get('pov_actor_id') or owner)
            route=t['presentation']
            if route['surface']=='physical' or route.get('actor_id')==owner:
                projected.append(t)
            elif route.get('physical_text') and (visible_physical := [e['physical_text'] for e in route.get('physical_events',[]) if owner in e.get('witnesses',[])]):
                projected.append({**t,'user_text':'','assistant_text':'\n\n'.join(visible_physical),
                    'choices':[],'choices_json':'[]','changes':{},'changes_json':'{}',
                    'timing':None,'timing_json':None,'presentation':{'surface':'physical'},'read_only_projection':True})
        value['turns']=projected
        from backend.runtime_v3.surfaces import visible_changes
        canonical=repo.get_snapshot(sid).get('world_state')
        value['physical_choice_source']=repo.physical_choice_source(sid,value['turns'],canonical) if canonical else None
        for t in value['turns']:
            t['changes']=visible_changes(t['changes'],canonical,owner) if canonical else t['changes']
            t['changes_json']=json.dumps(t['changes'],ensure_ascii=False)
            t['variants'] = [] if t.get('read_only_projection') else repo.variants(t['node_id'])
        latest = repo.latest_job(sid, value['revision'])
        value['job'] = job(latest['id']) if latest else None
        return value

    @app.get('/api/saves/{sid}/turns/{tid}/choice-diagnostics')
    def choice_diagnostics(sid: int, tid: int, variant: str):
        from backend.services.choice_diagnostics import inspect_choices
        with repo.connect() as db:
            result = inspect_choices(db, sid, tid, variant)
        if result is None:
            raise HTTPException(409, 'Источник вариантов изменился. Обнови историю.')
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @app.patch('/api/saves/{sid}/scene')
    def scene(sid: int, body: Scene):
        repo.update_scene_meta(sid, body.model_dump(exclude={'revision'}), body.revision)
        return save(sid)

    @app.patch('/api/saves/{sid}/characters/{actor_id}/motivation')
    def motivation(sid: int, actor_id: str, body: Motivation):
        repo.update_motivation(sid, actor_id, body.revision, body.goals, body.intentions)
        return save(sid)

    @app.get('/api/relationships/dimensions')
    def relation_dimensions():
        from backend.services.relation_dimensions import RELATION_DIMENSIONS
        return list(RELATION_DIMENSIONS)

    @app.patch('/api/saves/{sid}/characters/{actor_id}/relationships')
    def relationship(sid: int, actor_id: str, body: RelationshipEdit):
        repo.update_relationship(sid, actor_id, body.model_dump())
        return save(sid)

    @app.post('/api/saves/{sid}/turns')
    def turn(sid: int, body: Turn):
        settings = body.config.model_dump()
        if body.interaction_channel is not None:
            settings['interaction_channel'] = body.interaction_channel
        if body.observer_direction:
            settings['observer_direction'] = True
        if body.time_skip:
            if body.kind != 'turn': raise ValueError('Time Skip допустим только для нового хода.')
            settings['time_skip'] = body.time_skip.model_dump()
        settings['expected_revision'] = body.revision
        if body.recovery_source_job_id:
            if body.kind != 'turn' or body.text or body.time_skip:
                raise ValueError('Восстановление использует исходный ввод и Narrative обычного хода.')
            settings['_recovery_source_job_id'] = body.recovery_source_job_id
        settings['target_turn_id'] = body.target_turn_id
        settings['rollback_following'] = body.rollback_following
        jid = engine.submit(repo, sid, body.text, body.kind, settings, api_key=credentials.resolve(body.config.provider, body.key()))
        return job(jid)

    from backend.api.long_term import install as install_long_term
    install_long_term(app, repo, credentials, job)
    from backend.api.remote import install_jobs as install_phone_jobs
    install_phone_jobs(app, repo, credentials, job)
    from backend.api.smartphone import install as install_smartphone
    install_smartphone(app, repo, credentials, job)

    @app.post('/api/saves/{sid}/rollback')
    def rollback(sid: int, body: Revision):
        repo.rollback_last(sid, body.revision)
        return save(sid)

    @app.get('/api/jobs/{jid}')
    def get_job(jid: str):
        return job(jid)

    @app.post('/api/jobs/{jid}/stop')
    def stop(jid: str):
        if jid.startswith('prep_'):
            preparation.stop(jid)
        else:
            repo.get_job(jid)
            engine.stop(repo, jid)
        return job(jid)

    @app.post('/api/saves/{sid}/jobs/{jid}/abandon')
    def abandon(sid: int, jid: str, body: AbandonJob):
        if engine.live(jid):
            raise ValueError('Дождись завершения обработки хода.')
        repo.abandon_job(sid, jid, body.revision, body.attempt_epoch)
        return job(jid)

    @app.post('/api/jobs/{jid}/save-scene')
    def save_completed_scene(jid: str, body: AbandonJob):
        repo.save_completed_scene(jid,body.revision,body.attempt_epoch)
        return job(jid)

    @app.post('/api/jobs/{jid}/retry')
    def retry(jid: str, body: Retry):
        correction = body.correct_prose or body.correct_chronology
        original = repo.get_job(jid)
        settings = json.loads(original['config_json'])
        provider = settings.get('provider', 'local') if correction else body.config.provider
        key = None if engine.calendar_only_lta(original['kind'], settings) else credentials.resolve(provider, body.key())
        new_id = engine.retry(repo, jid, body.config.model_dump(), api_key=key,
            correct_chronology=correction, revision=body.revision, attempt_epoch=body.attempt_epoch)
        return job(new_id)

    @app.get('/api/jobs/{jid}/events')
    async def events(jid: str, request: Request):
        await asyncio.to_thread(job, jid)
        async def stream():
            previous, tick = None, 0
            while not await request.is_disconnected():
                current = await asyncio.to_thread(job, jid)
                payload = json.dumps(current, ensure_ascii=False)
                if payload != previous:
                    yield f'event: snapshot\ndata: {payload}\n\n'
                    previous = payload
                if current['status'] not in ACTIVE:
                    return
                tick += 1
                if tick % 50 == 0:
                    yield ': heartbeat\n\n'
                await asyncio.sleep(0.2)
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    @app.get('/api/workspaces')
    def workspaces(deleted: bool = False):
        return repo.list_workspaces(deleted)

    @app.post('/api/workspaces')
    def create_workspace(body: Named):
        return repo.create_workspace(body.name)

    @app.get('/api/workspaces/{wid}')
    def workspace(wid: str):
        return repo.workspace(wid)

    @app.post('/api/workspaces/{wid}/generate')
    def generate(wid: str, body: Generation):
        if body.kind == 'idea' and not body.text.strip():
            raise ValueError('Опиши идею или изменения.')
        jid = preparation.submit(wid, body.kind, body.text, body.config.model_dump(), body.revision, credentials.resolve(body.config.provider, body.key()))
        return job(jid)

    @app.post('/api/workspaces/{wid}/reset')
    def reset(wid: str, body: Revision):
        repo.reset_workspace(wid, body.revision)
        return repo.workspace(wid)

    @app.post('/api/workspaces/{wid}/world')
    def save_preparation(wid: str, body: Named):
        w = repo.workspace(wid)
        if w['deleted'] or (w['job'] and w['job']['status'] == 'generating') or not w['summary_complete']:
            raise ValueError('Заверши генерацию выжимки перед сохранением мира.')
        return repo.get_world(repo.save_world(body.name, w['summary']))

    @app.get('/api/prompts')
    def prompts():
        return repo.prompt_snapshot()

    @app.get('/api/documents/{kind}/{owner}')
    def document(kind: str,owner: str):
        return repo.document_history(kind,owner)

    @app.post('/api/documents/{kind}/{owner}')
    def change_document(kind: str,owner: str,body: DocumentChange):
        return repo.change_document(kind,owner,body.content,body.expected_head,body.source_id)

    @app.delete('/api/workspaces/{wid}')
    def remove_workspace(wid: str,body: Revision):
        repo.remove_workspace(wid,body.revision)
        return {'ok':True}

    @app.post('/api/workspaces/{wid}/restore')
    def restore_workspace(wid: str,body: Revision):
        repo.remove_workspace(wid,body.revision,False)
        return repo.workspace(wid)

    @app.delete('/api/worlds/{wid}')
    def remove_world(wid: int):
        repo.remove_world(wid)
        return {'ok':True}

    @app.post('/api/worlds/{wid}/restore')
    def restore_world(wid: int):
        repo.remove_world(wid,False)
        return repo.get_world(wid)

    @app.post('/api/saves/{sid}/actor')
    def actor(sid: int,body: Actor):
        settings={**body.config.model_dump(),'expected_revision':body.revision,'actor_id':body.actor_id,'source_turn_id':body.source_turn_id}
        jid=engine.submit(repo,sid,'','pov',settings,api_key=credentials.resolve(body.config.provider,body.key()))
        return job(jid)

    @app.post('/api/saves/{sid}/camera')
    def camera(sid: int, body: Camera):
        if body.actor_id is not None and body.scene_id is not None:
            raise ValueError('Выбери персонажа или сцену камеры, не оба сразу.')
        settings={**body.config.model_dump(),'expected_revision':body.revision,
                  'camera_actor_id':body.actor_id,'camera_scene_id':body.scene_id,'camera_direct':True}
        jid=engine.submit(repo,sid,body.direction,'background',settings,api_key=credentials.resolve(body.config.provider,body.key()))
        return job(jid)

    @app.get('/api/saves/{sid}/timeline')
    def world_timeline(sid: int, visibility: str='player'):
        if visibility not in ('player','actor'):
            raise ValueError('Неизвестный фильтр журнала.')
        from backend.services.world import timeline
        return timeline(repo.get_save(sid)['state'],visibility)

    @app.get('/api/saves/{sid}/genealogy')
    def genealogy_projection(sid: int, root_id: str | None = None, depth: int = 3, limit: int = 100):
        from backend.runtime_v3.kinship import genealogy
        return genealogy(repo.get_snapshot(sid),root_id,depth=depth,limit=limit)

    @app.get('/api/saves/{sid}/milestones')
    def milestones_projection(sid: int, actor_id: str | None = None, category: str | None = None,
            start_minute: int | None = None, end_minute: int | None = None,
            start_date: str | None = None, end_date: str | None = None, limit: int = 32, offset: int = 0):
        from backend.runtime_v3.milestones import visible_query
        snapshot = repo.get_snapshot(sid)
        from backend.runtime_v3.calendar import date_parts, profile_of
        for date in (start_date,end_date):
            if date is not None: date_parts(date,profile_of(snapshot['world_state']))
        return visible_query(repo,snapshot,actor_ids=[actor_id] if actor_id else None,category=category,
            start_minute=start_minute,end_minute=end_minute,start_date=start_date,end_date=end_date,
            limit=limit,offset=offset)

    @app.get('/api/saves/{sid}/genealogy-roots')
    def genealogy_roots(sid: int):
        from backend.runtime_v3.kinship import genealogy_roots
        return genealogy_roots(repo.get_snapshot(sid))

    @app.get('/api/saves/{sid}/calendar')
    def calendar_projection(sid: int, start_date: str | None = None, end_date: str | None = None, minute: int | None = None, display_language: str = 'ru_RU'):
        from backend.runtime_v3.calendar import calendar_range, current_time, calendar_label
        snapshot = repo.get_snapshot(sid)
        state = snapshot['world_state']
        if (start_date is None) != (end_date is None):
            raise ValueError('Нужны обе границы диапазона календаря.')
        if start_date is not None:
            from backend.runtime_v3.player_calendar import player_calendar
            from backend.runtime_v3.repository import read_history
            with repo.connect() as db: history,_=read_history(db,snapshot.get('history_head'))
            return player_calendar(state, start_date, end_date, {c['id']:c['name'] for c in snapshot.get('character_cards',[])},history,display_language=display_language)
        now = state['meta']['world_time']
        if minute is not None and not max(0,now-10080) <= minute <= now+10080:
            raise ValueError('Предпросмотр времени ограничен семью сутками.')
        current=current_time(state,minute)
        regional=[];notices=[]
        profile=(state['meta'].get('calendar') or {}).get('profile') or {}
        if current['date'] and profile.get('regional') and profile.get('system','gregorian')=='gregorian':
            from backend.services.calendar_presets import occurrences,CoverageError
            from datetime import date,timedelta
            try:
                end=min(date.max,date.fromisoformat(current['date'])+timedelta(days=min(30,(date.max-date.fromisoformat(current['date'])).days)))
                regional=occurrences(profile['regional'],current['date'],end.isoformat(),display_language=display_language)
            except CoverageError as exc:notices.append(str(exc))
        return dict(current=current, label=calendar_label(state,minute),regional=regional,notices=notices)

    @app.get('/api/saves/{sid}/scene-records/{record_id}')
    def scene_record(sid: int, record_id: str):
        value=repo.get_save(sid)['state']['world']['scene_records'].get(record_id)
        if value is None:
            raise ValueError('Запись сцены не найдена в текущей истории.')
        return {'mode':'playback','sequence':value['source_sequence'],'narrative':value['narrative'],
                'user_text':'','scene':value['scene_meta'],'pov_actor_id':value['pov_actor_id']}

    @app.get('/api/saves/{sid}/playback/{tid}')
    def playback(sid: int, tid: int):
        # Read-only historical camera: no job, clock, revision or canonical state mutation.
        repo.get_save(sid)
        with repo.connect() as db:
            row=db.execute('SELECT * FROM turns WHERE id=? AND save_id=?',(tid,sid)).fetchone()
            if row is None:
                raise ValueError('Записанная сцена не найдена в текущей истории.')
            from backend.runtime_v3.selectors import ui_view
            state=ui_view(json.loads(row['after_json']))
            return {'mode':'playback','turn_id':tid,'sequence':row['sequence'],
                    'narrative':visible_turn_text(row['kind'], row['assistant_text']),'user_text':row['user_text'],
                    'scene':scene_metadata(state),'pov_actor_id':row['pov_actor_id'],
                    'camera':state.get('camera'), 'world_clock':state.get('world_clock')}

    @app.get('/api/credentials')
    def credential_status():
        return credentials.status()

    @app.put('/api/credentials/deepseek')
    def store_key(body: Credential):
        if not body.key() or not body.key().strip():
            raise ValueError('Введи непустой API-ключ.')
        credentials.put('deepseek',body.key())
        return credentials.status()

    @app.delete('/api/credentials/deepseek')
    def delete_key():
        credentials.delete('deepseek')
        return credentials.status()

    @app.post('/api/capabilities')
    def model_limits(body: ModelIdentity):
        from backend.services.model_capabilities import discover
        return discover(body.provider,body.model,credentials)

    @app.get('/api/capabilities')
    def capabilities():
        return {key: {'thinking_models':spec.thinking_models} for key,spec in llm.PROVIDERS.items()}

    @app.get('/api/saves/{sid}/accounting')
    def accounting(sid: int):
        value = repo.accounting(sid)
        if repo.uses_private_transport(sid):
            def public_request(row):
                result = {k:v for k,v in row.items() if k not in ('messages','response_text','diagnostics')}
                result.update(messages=[], response_text=None, diagnostics={'estimated_tokens':row.get('diagnostics',{}).get('estimated_tokens',0), 'parts':[]})
                return result
            value['requests'] = [public_request(r) for r in value['requests']]
            for turn in value['turns']:
                turn['requests'] = [public_request(r) for r in turn['requests']]
                turn['repairs'] = []
                turn['warnings'] = []
                turn['derivations'] = []
        return value

    @app.post('/api/saves/{sid}/sessions')
    def new_session(sid: int):
        return {'id':repo.start_session(sid)}

    @app.get('/api/workspaces/{wid}/requests')
    def workspace_requests(wid: str):
        repo.workspace(wid)
        return repo.request_log(workspace_id=wid)

    @app.post('/api/saves/{sid}/turns/{tid}/variant')
    def select_variant(sid: int, tid: int, body: VariantSelection):
        repo.select_variant(sid,tid,body.variant_id,body.revision,body.rollback_following)
        return save(sid)

    @app.get('/api/saves/{sid}/archive')
    def archive(sid: int):
        repo.get_save(sid)
        with repo.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM archived_turns WHERE save_id=? ORDER BY id', (sid,))]
        if repo.uses_private_transport(sid):
            rows = [{**{k:v for k,v in row.items() if k in ('id','save_id','created_at','reason')},
                     'payload':json.dumps({k:v for k,v in json.loads(row['payload']).items() if k in ('sequence','user_text','assistant_text')},ensure_ascii=False)} for row in rows]
        return rows

    @app.get('/api/settings/{profile}')
    def settings(profile: str):
        return repo.get_settings(profile)

    @app.put('/api/settings/{profile}')
    def set_settings(profile: str, body: Preferences):
        repo.save_settings(profile, body.model_dump())
        return body

    @app.post('/api/models/list')
    def models(body: Models):
        try:
            if body.provider == 'compatible':
                spec=llm.PROVIDERS['compatible']
                if not spec.base_url:raise ValueError('Не задан COMPATIBLE_BASE_URL')
                key=credentials.resolve('compatible',body.key()) or os.getenv(spec.key_env,'')
                with llm.OpenAI(base_url=spec.base_url,api_key=key,timeout=30.0,max_retries=0) as client:
                    return {'models':sorted(m.id for m in client.models.list().data),'loaded':[]}
            if body.provider == 'deepseek':
                return {'models': llm.get_deepseek_models(credentials.resolve('deepseek',body.key())), 'loaded': []}
            return {'models': llm.get_available_models(), 'loaded': llm.get_loaded_models()}
        except Exception:
            raise HTTPException(502, 'Не удалось получить модели. Проверь провайдера, подключение и API-ключ.') from None

    @app.post('/api/models/load')
    def load(body: Load):
        if not LOCAL_MODEL_LOCK.acquire(blocking=False):
            raise HTTPException(409, 'Локальная модель занята генерацией.')
        try:
            llm.unload_all_models()
            llm.load_model(**body.model_dump())
            return {'loaded': llm.get_loaded_models()}
        except Exception:
            raise HTTPException(502, 'Не удалось загрузить модель в LM Studio.') from None
        finally:
            LOCAL_MODEL_LOCK.release()

    @app.post('/api/models/unload')
    def unload():
        if not LOCAL_MODEL_LOCK.acquire(blocking=False):
            raise HTTPException(409, 'Локальная модель занята генерацией.')
        try:
            return {'unloaded': llm.unload_all_models()}
        except Exception:
            raise HTTPException(502, 'Не удалось выгрузить модель.') from None
        finally:
            LOCAL_MODEL_LOCK.release()

    @app.post('/api/markdown')
    def markdown(body: Markdown):
        state = repo.get_save(body.save_id)['state'] if body.save_id else repo.get_world(body.world_id)['state'] if body.world_id else {}
        return {'html': linked_markdown(body.text, state.get('characters', []) if body.link_names else [])}

    from backend.api.drafts import install
    install(app,repo,preparation,credentials,job)

    dist = ROOT / 'frontend' / 'dist'
    if (dist / 'assets').is_dir():
        app.mount('/assets', StaticFiles(directory=dist / 'assets'), name='assets')

    if (dist / 'fonts').is_dir():
        app.mount('/fonts', StaticFiles(directory=dist / 'fonts'), name='fonts')

    @app.get('/sw.js', include_in_schema=False)
    def service_worker():
        if not (dist/'sw.js').is_file():raise HTTPException(404)
        return FileResponse(dist/'sw.js',media_type='text/javascript',headers={'Cache-Control':'no-cache','Service-Worker-Allowed':'/'})

    @app.get('/manifest.webmanifest', include_in_schema=False)
    def manifest():
        return FileResponse(dist/'manifest.webmanifest',media_type='application/manifest+json',headers={'Cache-Control':'no-cache'})

    @app.get('/offline.html', include_in_schema=False)
    def offline():
        return FileResponse(dist/'offline.html',headers={'Cache-Control':'no-cache'})

    if (dist/'icons').is_dir():
        app.mount('/icons',StaticFiles(directory=dist/'icons'),name='icons')

    @app.get('/api/local-ca', include_in_schema=False)
    def local_ca():
        cert=ROOT/'.runtime'/'tls'/'rootCA.cer'
        if not (ROOT/'.runtime'/'https.json').is_file() or not cert.is_file():raise HTTPException(404)
        return FileResponse(cert,media_type='application/x-x509-ca-cert',filename='AI-RPG-Local-CA.cer',headers={'Cache-Control':'no-store'})

    @app.get('/{path:path}', include_in_schema=False)
    def frontend(path: str):
        if path.startswith('api/'):
            raise HTTPException(404, 'Маршрут не найден')
        if not (dist / 'index.html').is_file():
            raise HTTPException(503, 'Собери frontend: npm ci && npm run build в frontend/')
        return FileResponse(dist / 'index.html', headers={'Cache-Control': 'no-cache'})

    return app
