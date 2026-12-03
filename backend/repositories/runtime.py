"""Immutable generation records; turns is the current canonical projection."""
import json
import uuid
from datetime import datetime, timezone


def dump(value):
    return json.dumps(value, ensure_ascii=False)


class RuntimeStorage:
    def init_runtime(self):
        with self.connect() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS actor_switches(id INTEGER PRIMARY KEY,save_id INTEGER NOT NULL,revision INTEGER NOT NULL,before_json TEXT NOT NULL,after_json TEXT NOT NULL,parent_variant_id TEXT);
            CREATE TABLE IF NOT EXISTS play_sessions (
              id TEXT PRIMARY KEY, save_id INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS response_variants (
              id TEXT PRIMARY KEY, node_id TEXT NOT NULL, save_id INTEGER NOT NULL,
              parent_variant_id TEXT, ordinal INTEGER NOT NULL, job_id TEXT,
              payload TEXT NOT NULL, context_json TEXT, memory_before_json TEXT,
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, UNIQUE(node_id,ordinal));
            CREATE TABLE IF NOT EXISTS llm_requests (
              id TEXT PRIMARY KEY, job_id TEXT NOT NULL, save_id INTEGER, workspace_id TEXT,
              session_id TEXT, stage TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
              thinking TEXT NOT NULL, context_json TEXT NOT NULL, diagnostics_json TEXT NOT NULL,
              config_json TEXT NOT NULL, pricing_json TEXT, input_tokens INTEGER, output_tokens INTEGER,
              cached_input_tokens INTEGER, cost_usd TEXT, usage_json TEXT,
              status TEXT NOT NULL DEFAULT 'running', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE INDEX IF NOT EXISTS request_job ON llm_requests(job_id);
            CREATE INDEX IF NOT EXISTS request_save ON llm_requests(save_id, session_id);
            CREATE TABLE IF NOT EXISTS provider_credentials (provider TEXT PRIMARY KEY, encrypted_key BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS memory_versions (
              id TEXT PRIMARY KEY, save_id INTEGER NOT NULL, job_id TEXT NOT NULL,
              through_sequence INTEGER NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            ''')
            db.execute('BEGIN IMMEDIATE')
            for table, columns in {
                'llm_requests': {'response_text':'TEXT','duration':'REAL','finish_reason':'TEXT'},
                'turns': {'pov_actor_id':'TEXT', 'audience_json':"TEXT NOT NULL DEFAULT '[]'", 'node_id': 'TEXT', 'active_variant_id': 'TEXT', 'memory_archived': 'INTEGER NOT NULL DEFAULT 0', 'timing_json':'TEXT'},
                'game_jobs': {'lta_checkpoint_json':'TEXT','private_artifacts_json':"TEXT NOT NULL DEFAULT '[]'", 'repair_diagnostics_json':"TEXT NOT NULL DEFAULT '[]'", 'pov_actor_id':'TEXT', 'audience_json':"TEXT NOT NULL DEFAULT '[]'", 'context_json': 'TEXT', 'memory_before_json': 'TEXT', 'warnings_json': "TEXT NOT NULL DEFAULT '[]'", 'session_id': 'TEXT', 'timing_json':'TEXT'},
            }.items():
                existing = {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
                for name, declaration in columns.items():
                    if name not in existing:
                        db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {declaration}')
            # Idempotent backfill: never rewrite legacy before/after JSON.
            for t in db.execute('SELECT * FROM turns WHERE node_id IS NULL ORDER BY save_id,sequence').fetchall():
                self._variant(db, dict(t), None, None, None)

    def _variant(self, db, turn, job_id, context, memory_before):
        node = turn.get('node_id') or uuid.uuid4().hex
        parent = db.execute('SELECT active_variant_id FROM turns WHERE save_id=? AND sequence<? ORDER BY sequence DESC LIMIT 1',
                            (turn['save_id'], turn['sequence'])).fetchone()
        ordinal = db.execute('SELECT COALESCE(MAX(ordinal),0)+1 FROM response_variants WHERE node_id=?', (node,)).fetchone()[0]
        vid = uuid.uuid4().hex
        turn.update(node_id=node, active_variant_id=vid)
        db.execute('INSERT INTO response_variants(id,node_id,save_id,parent_variant_id,ordinal,job_id,payload,context_json,memory_before_json) VALUES(?,?,?,?,?,?,?,?,?)',
                   (vid, node, turn['save_id'], parent[0] if parent else None, ordinal, job_id, dump(turn), context, memory_before))
        db.execute('UPDATE turns SET node_id=?,active_variant_id=? WHERE id=?', (node, vid, turn['id']))
        return vid

    def variants(self, node):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT id,ordinal,job_id,created_at,(context_json IS NOT NULL) AS can_regenerate FROM response_variants WHERE node_id=? ORDER BY ordinal', (node,))]

    def start_session(self, save_id):
        self.get_save(save_id)
        with self.connect() as db:
            self._assert_idle(db, save_id)
            sid = uuid.uuid4().hex
            db.execute('INSERT INTO play_sessions(id,save_id) VALUES(?,?)', (sid, save_id))
            return sid

    def ensure_session(self, db, save_id):
        session = db.execute('SELECT id FROM play_sessions WHERE save_id=? ORDER BY rowid DESC LIMIT 1', (save_id,)).fetchone()
        if session:
            return session[0]
        sid = uuid.uuid4().hex
        db.execute('INSERT INTO play_sessions(id,save_id) VALUES(?,?)', (sid, save_id))
        return sid

    def save_context(self, job_id, messages, before):
        with self.connect() as db:
            db.execute('UPDATE game_jobs SET context_json=COALESCE(context_json,?),memory_before_json=COALESCE(memory_before_json,?) WHERE id=?',
                       (dump(messages), dump(before), job_id))
            selection = getattr(messages, 'selection', None)
            if selection is not None:
                config = json.loads(db.execute('SELECT config_json FROM game_jobs WHERE id=?', (job_id,)).fetchone()[0])
                config['_context_selection'] = selection
                db.execute('UPDATE game_jobs SET config_json=? WHERE id=?', (dump(config), job_id))

    def save_lta_progress(self, job, public):
        with self.connect() as db:
            db.execute("""UPDATE game_jobs SET config_json=json_set(config_json,'$._lta_progress',json(?))
                          WHERE id=? AND attempt_epoch=? AND status IN ('generating','extracting','validating')""",
                       (dump(public), job['id'], job['attempt_epoch']))

    def save_lta_checkpoint(self, job, snapshot, report, frames, *, period_changes=None, final=None, public_progress=None):
        """Keep staged History off the save lineage until commit_job publishes the variant."""
        from backend.runtime_v3.repository import append_history
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if period_changes is not None:
                head = append_history(db, snapshot.get('history_head'), period_changes)
                snapshot['history_head'] = head
            saved = dict(snapshot=snapshot, report=report, frames=frames, final=final)
            updated = db.execute("""UPDATE game_jobs SET lta_checkpoint_json=?, narrative_complete=1
                WHERE id=? AND attempt_epoch=? AND status IN ('generating','extracting')
                AND revision=(SELECT revision FROM saves WHERE id=game_jobs.save_id)""",
                (dump(saved), job['id'], job['attempt_epoch']))
            if not updated.rowcount:
                raise ValueError('Попытка перехода остановлена или сейв изменился.')
            if public_progress is not None:
                db.execute("UPDATE game_jobs SET config_json=json_set(config_json,'$._lta_progress',json(?)) WHERE id=?",
                           (dump(public_progress), job['id']))

    def save_lta_context(self, job, frames, before):
        with self.connect() as db:
            db.execute("""UPDATE game_jobs SET context_json=?, memory_before_json=COALESCE(memory_before_json,?)
                          WHERE id=? AND attempt_epoch=? AND status IN ('generating','extracting')""",
                       (dump(frames), dump(before), job['id'], job['attempt_epoch']))

    def save_communication_context(self, job_id, frames, before, warnings=None):
        """Checkpoint bounded provider decisions, guarded against stopped/stale workers.

        The original before snapshot is immutable. Only this job's captured
        frame responses grow; retries replay them and variants record the result.
        """
        with self.connect() as db:
            db.execute("""UPDATE game_jobs SET context_json=?,memory_before_json=COALESCE(memory_before_json,?),warnings_json=COALESCE(?,warnings_json)
                WHERE id=? AND kind='communication' AND status IN ('generating','extracting')
                AND (? IS NULL OR attempt_epoch=?)""",
                (dump(frames),dump(before),dump(warnings) if warnings is not None else None,job_id,getattr(self,'worker_epoch',None),getattr(self,'worker_epoch',None)))

    def record_repair(self, job_id, diagnostic):
        with self.connect() as db:
            records=json.loads(db.execute('SELECT repair_diagnostics_json FROM game_jobs WHERE id=?',(job_id,)).fetchone()[0] or '[]')
            batch = diagnostic if isinstance(diagnostic, list) else [diagnostic]
            db.execute('UPDATE game_jobs SET repair_diagnostics_json=? WHERE id=?',(dump(records+batch),job_id))

    def begin_request(self, job_id, stage, config, messages, diagnostics, save_id=None, workspace_id=None):
        from backend.services.usage import price_snapshot
        rid = uuid.uuid4().hex
        with self.connect() as db:
            job = db.execute('SELECT save_id,session_id,attempt_epoch,revision FROM game_jobs WHERE id=?', (job_id,)).fetchone()
            workspace = workspace_id
            if not job and save_id is None and workspace_id is None:
                preparation = db.execute('SELECT workspace_id FROM preparation_jobs WHERE id=?', (job_id,)).fetchone()
                # Chat jobs share the usage ledger, but never a Narrative save/workspace.
                if not preparation:
                    chat_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_jobs'").fetchone()
                    creation_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_creation_jobs'").fetchone()
                    chat_job = chat_table and db.execute('SELECT 1 FROM chat_jobs WHERE id=?',(job_id,)).fetchone()
                    creation_job = creation_table and db.execute('SELECT 1 FROM chat_creation_jobs WHERE id=?',(job_id,)).fetchone()
                    if not chat_job and not creation_job:
                        raise ValueError('Задача генерации не найдена.')
                workspace = preparation[0] if preparation else None
            diagnostics = dict(diagnostics)
            diagnostics['provider_attempt'] = dict(request_id=rid, job_id=job_id, stage=stage,
                **(dict(attempt_epoch=getattr(self,'worker_epoch',None) if getattr(self,'worker_epoch',None) is not None else job['attempt_epoch'], revision=job['revision']) if job else {}))
            db.execute('''INSERT INTO llm_requests(id,job_id,save_id,workspace_id,session_id,stage,provider,model,thinking,context_json,diagnostics_json,config_json,pricing_json)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''', (rid, job_id, job['save_id'] if job else save_id, workspace,
              job['session_id'] if job else None, stage, config.get('provider','local'), config['model'], config.get('thinking','off'),
              dump(messages), dump(diagnostics), dump(config), dump(price_snapshot(config, datetime.now(timezone.utc)))))
            if stage.startswith('long_term_'):
                db.execute("""UPDATE game_jobs SET config_json=json_set(config_json,'$._lta_progress.calls',
                              (SELECT count(*) FROM llm_requests WHERE job_id=?))
                              WHERE id=? AND json_type(config_json,'$._lta_progress')='object' AND attempt_epoch=?""",
                           (job_id, job_id, diagnostics['provider_attempt']['attempt_epoch']))
        return rid

    def record_extraction_candidate(self, request_id, audit):
        """Attach compiler output to its exact existing request, never latest job."""
        if request_id is None:
            raise ValueError('Нет исходного запроса для кандидата Extraction.')
        path = '$.extraction_candidate'
        if audit.get('kind') == 'lta_episode_validation':
            # One request can cover several episodes. Checkpoint replay replaces the same result.
            path = '$.episode_validations.' + audit['episode_id']
        with self.connect() as db:
            db.execute("UPDATE llm_requests SET diagnostics_json=json_set(diagnostics_json,?,json(?)) WHERE id=?",
                       (path, dump(audit), request_id))

    def record_provider_attempt(self, rid, attempt):
        with self.connect() as db:
            db.execute("UPDATE llm_requests SET diagnostics_json=json_set(diagnostics_json,'$.provider_attempt',json_patch(COALESCE(json_extract(diagnostics_json,'$.provider_attempt'),'{}'),json(?))) WHERE id=?", (dump(attempt), rid))

    def finish_request(self, rid, status, usage, duration=None, finish_reason=None, response_text=None, provider_error=None, provider_attempt=None):
        from backend.services.usage import usage_values, cost
        inp, out, cached = usage_values(usage)
        with self.connect() as db:
            pricing = json.loads(db.execute('SELECT pricing_json FROM llm_requests WHERE id=?', (rid,)).fetchone()[0])
            amount = cost(inp, out, cached, pricing)
            db.execute('UPDATE llm_requests SET status=?,usage_json=?,input_tokens=?,output_tokens=?,cached_input_tokens=?,cost_usd=?,duration=?,finish_reason=?,response_text=? WHERE id=?',
                       (status, dump(usage) if usage is not None else None, inp, out, cached, amount, duration, finish_reason, response_text, rid))
            if provider_attempt is not None:
                # json_patch would remove null values; preserve explicit unknown finish/status.
                current = json.loads(db.execute('SELECT diagnostics_json FROM llm_requests WHERE id=?',(rid,)).fetchone()[0])
                current.setdefault('provider_attempt',{}).update(provider_attempt)
                db.execute('UPDATE llm_requests SET diagnostics_json=? WHERE id=?',(dump(current),rid))
            if provider_error is not None:
                db.execute("UPDATE llm_requests SET diagnostics_json=json_set(diagnostics_json,'$.provider_error',json(?)) WHERE id=?",(dump(provider_error),rid))

    def request_log(self, save_id=None, workspace_id=None, job_id=None):
        field, value = ('save_id', save_id) if save_id is not None else ('workspace_id', workspace_id) if workspace_id else ('job_id', job_id)
        with self.connect() as db:
            rows = [dict(r) for r in db.execute(f'''SELECT *, json_extract(usage_json,
                  '$.completion_tokens_details.reasoning_tokens') AS reasoning_tokens
                FROM llm_requests WHERE {field}=? ORDER BY rowid DESC''', (value,))]
        for r in rows:
            r['diagnostics'] = json.loads(r.pop('diagnostics_json'))
            r['messages'] = json.loads(r.pop('context_json'))
            r['pricing'] = json.loads(r.pop('pricing_json'))
            recorded_config = json.loads(r.pop('config_json'))
            r['max_tokens'] = recorded_config.get('max_tokens')
            for key in ('extraction_contract','extraction_transport','extraction_schema'):
                if key in recorded_config: r[key] = recorded_config[key]
        return rows

    def accounting(self, save_id):
        from decimal import Decimal
        rows = self.request_log(save_id=save_id)
        save = self.get_save(save_id)
        with self.connect() as db:
            sid = db.execute('SELECT id FROM play_sessions WHERE save_id=? ORDER BY rowid DESC LIMIT 1', (save_id,)).fetchone()
            world_rows = [dict(r) for r in db.execute('SELECT cost_usd,input_tokens,output_tokens,cached_input_tokens FROM llm_requests WHERE save_id IN (SELECT id FROM saves WHERE world_id=?)', (save['world_id'],))]
        def total(records):
            return {'cost_usd': str(sum((Decimal(r['cost_usd']) for r in records if r['cost_usd'] is not None), Decimal(0))),
                    'unknown_requests': sum(r['cost_usd'] is None for r in records),
                    **{k: sum(r[k] or 0 for r in records) for k in ('input_tokens','output_tokens','cached_input_tokens')}}
        return {'session_id': sid[0] if sid else None, 'session': total([r for r in rows if sid and r['session_id']==sid[0]]),
                'game': total(rows), 'world': total(world_rows), 'requests': rows, 'turns': self.turn_diagnostics(save_id,rows), 'history_audit':save.get('history_warnings',[])}

    def turn_diagnostics(self, save_id, requests=None):
        # Join the active variant, never the latest job. Reuse the fetched log
        # instead of issuing a database/context lookup for every history row.
        requests=self.request_log(save_id=save_id) if requests is None else requests
        by_job={}
        for request in requests:by_job.setdefault(request['job_id'],[]).append(request)
        with self.connect() as db:
            turns=[dict(r) for r in db.execute("""SELECT t.id,t.kind,t.sequence,t.active_variant_id,t.timing_json,t.changes_json,
                v.job_id,j.warnings_json,j.repair_diagnostics_json FROM turns t
                LEFT JOIN response_variants v ON v.id=t.active_variant_id
                LEFT JOIN game_jobs j ON j.id=v.job_id
                WHERE t.save_id=? ORDER BY t.sequence DESC LIMIT 30""",(save_id,))]
        for turn in turns:
            turn['timing']=json.loads(turn.pop('timing_json') or 'null')
            turn['derivations']=json.loads(turn.pop('changes_json') or '{}').get('derivations',[])
            turn['repairs']=json.loads(turn.pop('repair_diagnostics_json') or '[]')
            turn['warnings']=json.loads(turn.pop('warnings_json') or '[]')
            turn['requests']=by_job.get(turn['job_id'],[])
        return turns

    def select_variant(self, save_id, turn_id, variant_id, revision, rollback=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_idle(db, save_id)
            save = db.execute('SELECT revision FROM saves WHERE id=?', (save_id,)).fetchone()
            if not save or save[0] != revision:
                raise ValueError('Сейв изменился. Обнови страницу.')
            turn = db.execute('SELECT * FROM turns WHERE id=? AND save_id=?', (turn_id,save_id)).fetchone()
            variant = db.execute('SELECT * FROM response_variants WHERE id=? AND save_id=?', (variant_id,save_id)).fetchone()
            if not turn or not variant or turn['node_id'] != variant['node_id']:
                raise ValueError('Вариант не принадлежит этому ходу.')
            if turn['active_variant_id'] == variant_id:
                return
            self._rollback_after(db, save_id, turn['sequence'], rollback)
            p = json.loads(variant['payload'])
            for key in ('user_text','assistant_text','before_json','after_json','kind','choices_json','changes_json','pov_actor_id','audience_json','timing_json'):
                db.execute(f'UPDATE turns SET {key}=? WHERE id=?', (p.get(key,'[]' if key=='audience_json' else None),turn_id))
            db.execute('UPDATE turns SET active_variant_id=? WHERE id=?', (variant_id,turn_id))
            selected = p['after_json']
            if p.get('smartphone_checkpoint'):
                checkpoint = db.execute('SELECT after_json FROM actor_switches WHERE id=? AND save_id=? AND parent_variant_id=?',
                                        (p['smartphone_checkpoint'],save_id,variant_id)).fetchone()
                if checkpoint:
                    selected = checkpoint['after_json']
            db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?', (selected,save_id))
            self._archive_memory(db, save_id, json.loads(selected))

    def _rollback_after(self, db, save_id, sequence, confirmed):
        later = db.execute('SELECT * FROM turns WHERE save_id=? AND sequence>? ORDER BY sequence', (save_id,sequence)).fetchall()
        if later and not confirmed:
            raise ValueError('Подтверди откат последующих ходов: их состояние зависит от прежнего ответа.')
        for t in later:
            db.execute('INSERT INTO archived_turns(save_id,reason,payload) VALUES(?,?,?)', (save_id,'variant_switch',dump(dict(t))))
        db.execute('DELETE FROM turns WHERE save_id=? AND sequence>?', (save_id,sequence))

    def _archive_memory(self, db, save_id, state):
        from backend.repositories.living_world import project
        project(db,save_id,state)
        through = state.get('memory',{}).get('through_sequence',-1)
        db.execute('UPDATE turns SET memory_archived=(sequence<=?) WHERE save_id=?', (through,save_id))

    def switch_actor(self,save_id,actor,revision):
        # Compatibility helper. HTTP transitions always use an atomic POV generation job.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_idle(db,save_id)
            row=db.execute('SELECT * FROM saves WHERE id=?',(save_id,)).fetchone()
            if not row or row['revision']!=revision:
                raise ValueError('Сейв изменился. Обнови страницу.')
            from backend.runtime_v3.camera import transition
            state=transition(json.loads(row['state_json']),actor)
            parent=db.execute('SELECT active_variant_id FROM turns WHERE save_id=? ORDER BY sequence DESC LIMIT 1',(save_id,)).fetchone()
            after=dump(state)
            db.execute('INSERT INTO actor_switches(save_id,revision,before_json,after_json,parent_variant_id) VALUES(?,?,?,?,?)',(save_id,revision,row['state_json'],after,parent[0] if parent else None))
            db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(after,save_id))
            from backend.repositories.living_world import project
            project(db,save_id,state)

    def update_motivation(self, save_id, actor_id, revision, goals, intentions):
        from backend.runtime_v3.manual import edit_motivation
        from backend.repositories.living_world import project
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_idle(db, save_id)
            row = db.execute('SELECT state_json,revision FROM saves WHERE id=?', (save_id,)).fetchone()
            if not row or row['revision'] != revision:
                raise ValueError('Сейв изменился. Обнови карточку и повтори изменение.')
            prior = json.loads(row['state_json'])
            state = edit_motivation(prior, actor_id, goals, intentions)
            from backend.runtime_v3.repository import append_history
            from backend.runtime_v3.models import WorldHistoryV3
            batch = WorldHistoryV3()
            batch.state_changes.append(dict(section='characters',entity=actor_id,source='player_edit',
                turn_id=state['world_state']['meta']['turn_id'],
                before=prior['world_state']['characters'][actor_id],after=state['world_state']['characters'][actor_id]))
            state['history_head']=append_history(db,state.get('history_head'),batch.to_dict())
            project(db, save_id, state)
            db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (dump(state), save_id))
            # Do not rewrite variant snapshots: regeneration keeps its original context.
            # The next turn snapshots this edited state; other saves remain untouched.

    def update_relationship(self,save_id,actor_id,change):
        from backend.runtime_v3.manual import edit_relationship
        from backend.repositories.living_world import project
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_idle(db,save_id)
            row=db.execute('SELECT state_json,revision FROM saves WHERE id=?',(save_id,)).fetchone()
            if not row or row['revision']!=change['revision']:
                raise ValueError('Сейв изменился. Обнови карточку и повтори изменение.')
            state=edit_relationship(json.loads(row['state_json']),actor_id,change['target_id'],
                                    change['context'],change['dimensions'],change['delete'])
            from backend.runtime_v3.repository import append_history
            from backend.runtime_v3.models import WorldHistoryV3
            prior=json.loads(row['state_json']);key=actor_id+':'+change['target_id']
            batch=WorldHistoryV3()
            batch.relationship_changes.append(dict(entity=key,source='player_edit',turn_id=state['world_state']['meta']['turn_id'],
                before=prior['world_state']['relationships'].get(key),after=state['world_state']['relationships'].get(key)))
            state['history_head']=append_history(db,state.get('history_head'),batch.to_dict())
            project(db,save_id,state)
            db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (dump(state),save_id))

    def transition_protagonist(self, save_id, revision, operation_id, operation, actor_id=None, draft=None, pov_actor_id=None, preview=False):
        from backend.runtime_v3.protagonist import transition
        from backend.runtime_v3.repository import append_history, migrate_snapshot
        from backend.runtime_v3.milestones import stable_id
        from backend.repositories.living_world import project
        digest=stable_id('command',[operation,actor_id,draft,pov_actor_id])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_idle(db,save_id)
            row=db.execute('SELECT * FROM saves WHERE id=?',(save_id,)).fetchone()
            if not row: raise ValueError('Прохождение не найдено.')
            prior,_=migrate_snapshot(db,json.loads(row['state_json']))
            # Receipts follow the History DAG, so a sibling branch cannot consume one.
            receipt=db.execute('''WITH RECURSIVE lineage(id,parent_id,payload_json) AS (
                SELECT id,parent_id,payload_json FROM world_history_v3 WHERE id=?
                UNION ALL SELECT h.id,h.parent_id,h.payload_json FROM world_history_v3 h JOIN lineage l ON h.id=l.parent_id)
                SELECT j.value FROM lineage,json_each(lineage.payload_json,'$.state_changes') j
                WHERE json_extract(j.value,'$.operation_id')=? AND json_extract(j.value,'$.command_digest') IS NOT NULL LIMIT 1''',
                (prior.get('history_head'),operation_id)).fetchone()
            if receipt:
                if json.loads(receipt[0])['command_digest']!=digest: raise ValueError('ID операции уже использован с другими данными.')
                return prior
            if row['revision']!=revision: raise ValueError('Сейв изменился. Обнови страницу и проверь черновик перед подтверждением.')
            candidate=prior;creation={}
            if draft is not None:
                if operation!='permanent': raise ValueError('Создание доступно только вместе с постоянной сменой ГГ.')
                from backend.services.protagonist_creation import prepare
                from backend.runtime_v3.repository import read_history
                history,_=read_history(db,prior.get('history_head'))
                candidate,actor_id,creation=prepare(prior,draft,operation_id,history)
            after,batch=transition(candidate,operation,actor_id,operation_id,pov_actor_id=pov_actor_id)
            if preview:
                db.rollback()  # Even a legacy migration/cache remains provisional.
                return after
            for key,records in creation.items(): batch[key].extend(records)
            batch['state_changes'].append(dict(kind='operation_receipt',entity=actor_id,
                operation_id=operation_id,command_digest=digest,turn_id=after['world_state']['meta']['turn_id']))
            after['history_head']=append_history(db,prior.get('history_head'),batch)
            parent=db.execute('SELECT active_variant_id FROM turns WHERE save_id=? ORDER BY sequence DESC LIMIT 1',(save_id,)).fetchone()
            db.execute('INSERT INTO actor_switches(save_id,revision,before_json,after_json,parent_variant_id) VALUES(?,?,?,?,?)',
                (save_id,revision,dump(prior),dump(after),parent[0] if parent else None))
            project(db,save_id,after)
            db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(dump(after),save_id))
            return after

    def update_narrative_policy(self, save_id, revision, policy):
        from backend.services.narrative_policy import PolicyUpdate
        validated=PolicyUpdate.model_validate(dict(policy,revision=revision)).model_dump(exclude={'revision'} | ({'genre','narrative_detail'} - policy.keys()))
        self._update_game_policy(save_id, revision, validated, 'narrative_policy_changed')

    def configure_weather(self, save_id, revision, profile):
        from backend.runtime_v3.models import WeatherProfile
        snapshot=self.get_snapshot(save_id)
        state=snapshot['world_state']
        if state['meta'].get('weather') is not None:
            raise ValueError('Климат уже установлен. Его история сохраняется.')
        if not set(profile['regions']) <= set(state['locations']):
            raise ValueError('Регион погоды отсутствует в мире.')
        value=WeatherProfile.model_validate(dict(profile,since_minute=state['meta']['world_time'])).model_dump()
        self._update_game_policy(save_id, revision, {'weather':value}, 'weather_configured')

    def _update_game_policy(self, save_id, revision, validated, kind):
        from copy import deepcopy
        from backend.runtime_v3.repository import append_history, migrate_snapshot
        from backend.repositories.living_world import project
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._assert_idle(db,save_id)
            row=db.execute('SELECT * FROM saves WHERE id=?',(save_id,)).fetchone()
            if not row: raise ValueError('Прохождение не найдено.')
            if row['revision']!=revision: raise ValueError('Сейв изменился. Обнови страницу.')
            source=json.loads(row['state_json'])
            prior,_=migrate_snapshot(db,source)
            after=deepcopy(prior);meta=after['world_state']['meta']
            previous={k:meta.get(k, 'balanced' if k == 'narrative_detail' else None) for k in validated}
            if previous==validated:return
            meta.update({key: value for key, value in validated.items() if previous[key] != value})
            batch=dict(state_changes=[dict(kind=kind,before=previous,after=validated,
                turn_id=meta['turn_id'],minute=meta['world_time'])])
            after['history_head']=append_history(db,prior.get('history_head'),batch)
            parent=db.execute('SELECT active_variant_id FROM turns WHERE save_id=? ORDER BY sequence DESC LIMIT 1',(save_id,)).fetchone()
            db.execute('INSERT INTO actor_switches(save_id,revision,before_json,after_json,parent_variant_id) VALUES(?,?,?,?,?)',
                (save_id,revision,dump(prior),dump(after),parent[0] if parent else None))
            project(db,save_id,after)
            db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(dump(after),save_id))

    def remote_action(self, save_id, revision, command):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self._remote_action(db, save_id, revision, command)

    def _remote_action(self, db, save_id, revision, command):
        """Shared transaction boundary for controls and dispatch + continuation."""
        from backend.runtime_v3.remote import apply
        from backend.runtime_v3.remote_models import RemoteCommand
        from backend.runtime_v3.repository import append_history, migrate_snapshot
        from backend.runtime_v3.milestones import stable_id
        from backend.repositories.living_world import project
        command = RemoteCommand.model_validate(command).model_dump()
        digest_command = {k:v for k,v in command.items() if k != 'channel' or v != 'TEXT_MESSAGE'}
        digest = stable_id('remote_command', digest_command)
        row = db.execute('SELECT * FROM saves WHERE id=?', (save_id,)).fetchone()
        if not row: raise ValueError('Прохождение не найдено.')
        source = json.loads(row['state_json'])
        prior, _ = migrate_snapshot(db, source)
        receipt = db.execute("""WITH RECURSIVE lineage(id,parent_id,payload_json) AS (
            SELECT id,parent_id,payload_json FROM world_history_v3 WHERE id=?
            UNION ALL SELECT h.id,h.parent_id,h.payload_json FROM world_history_v3 h JOIN lineage l ON h.id=l.parent_id)
            SELECT j.value FROM lineage,json_each(lineage.payload_json,'$.state_changes') j
            WHERE json_extract(j.value,'$.operation_id')=? AND json_extract(j.value,'$.kind')='remote_receipt' LIMIT 1""",
            (prior.get('history_head'), command['operation_id'])).fetchone()
        if receipt:
            if json.loads(receipt[0])['command_digest'] != digest: raise ValueError('ID операции уже использован с другими данными.')
            return prior
        self._assert_idle(db, save_id)
        if row['revision'] != revision: raise ValueError('Сейв изменился. Обнови телефон.')
        after, batch = apply(prior, command)
        batch['state_changes'].append(dict(kind='remote_receipt', operation_id=command['operation_id'],command_digest=digest))
        after['history_head'] = append_history(db, prior.get('history_head'), batch, before=prior['world_state'], after=after['world_state'])
        parent = db.execute('SELECT active_variant_id FROM turns WHERE save_id=? ORDER BY sequence DESC LIMIT 1',(save_id,)).fetchone()
        db.execute('INSERT INTO actor_switches(save_id,revision,before_json,after_json,parent_variant_id) VALUES(?,?,?,?,?)',
            (save_id, revision, dump(prior), dump(after), parent[0] if parent else None))
        project(db, save_id, after)
        db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?', (dump(after),save_id))
        return after

    def uses_private_transport(self, save_id):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM llm_requests WHERE save_id=? AND json_extract(config_json, '$.private_artifacts')=1 LIMIT 1", (save_id,)).fetchone() is not None
