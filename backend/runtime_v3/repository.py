"""Immutable history DAG, owned by the caller's SQLite transaction."""
from copy import deepcopy
import json
import uuid
from backend.runtime_v3.models import WorldHistoryV3, assert_world_state_v3_invariants, fatal
from backend.runtime_v3.migration import migrate_v2
from backend.runtime_v3.history import audit_world_history


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS world_history_v3 (
        id TEXT PRIMARY KEY, parent_id TEXT, payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    db.execute('''CREATE TABLE IF NOT EXISTS world_migrations_v3 (
        source_hash TEXT PRIMARY KEY, snapshot_json TEXT NOT NULL, report_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    from backend.runtime_v3.milestones import initialize as initialize_milestones
    initialize_milestones(db)


def append_history(db, parent_id, batch, *, before=None, after=None):
    # No FK to historical records: imported damaged history must not invalidate
    # otherwise valid current state. Audit reports missing ancestors separately.
    hid = uuid.uuid4().hex
    if before is not None and after is not None:
        from backend.runtime_v3.notifications import record_story_changes
        batch = deepcopy(batch)
        record_story_changes(before, after, batch, hid)
    db.execute('INSERT INTO world_history_v3(id,parent_id,payload_json) VALUES(?,?,?)',
        (hid,parent_id,json.dumps(batch,ensure_ascii=False)))
    from backend.runtime_v3.milestones import index_batch
    index_batch(db, hid, batch)
    return hid


def read_history(db, head, *, limit=64):
    result = WorldHistoryV3().to_dict()
    warnings, visited, batches = [], set(), []
    while head and len(visited)<limit:
        if head in visited:
            warnings.append(dict(section='history',code='history_cycle',reason='цикл исторических ссылок')); break
        visited.add(head)
        row=db.execute('SELECT parent_id,payload_json FROM world_history_v3 WHERE id=?',(head,)).fetchone()
        if row is None:
            warnings.append(dict(section='history',entity=head,code='history_missing',reason='исторический пакет отсутствует')); break
        parent, payload = row
        try:
            batch=json.loads(payload)
        except (TypeError,ValueError):
            batch=None
        if not isinstance(batch,dict):
            warnings.append(dict(section='history',entity=head,code='history_invalid',reason='повреждён исторический пакет'))
        else:
            batches.append(batch)
        head=parent
    for batch in reversed(batches):
        for section in result:
            records=batch.get(section,[])
            if isinstance(records,list):result[section].extend(deepcopy(records))
            else:warnings.append(dict(section=section,code='history_invalid',reason='повреждён исторический список'))
    return result,warnings+audit_world_history(result)


def event_reader(storage, head):
    """Recover selected source events beyond the recent tail on this branch."""
    cache = {}
    def read(event_ids):
        ids = tuple(dict.fromkeys(event_ids))[:16]
        if not ids or not head: return []
        if ids not in cache:
            with storage.connect() as db:
                rows = db.execute('''WITH RECURSIVE lineage(id) AS (
                    SELECT ? UNION SELECT h.parent_id FROM world_history_v3 h
                    JOIN lineage l ON h.id=l.id WHERE h.parent_id IS NOT NULL
                ) SELECT e.value FROM lineage l JOIN world_history_v3 h ON h.id=l.id,
                    json_each(CASE WHEN json_valid(h.payload_json) THEN h.payload_json ELSE '{}' END,'$.events') e
                WHERE e.type='object' AND json_extract(e.value,'$.id') IN (SELECT value FROM json_each(?))
                ORDER BY json_extract(e.value,'$.turn_id'), e.key LIMIT 16''', (head,json.dumps(ids))).fetchall()
            cache[ids] = [json.loads(row[0]) for row in rows]
        return deepcopy(cache[ids])
    return read


def continuity_reader(storage, head):
    """Targeted receipts from the same History DAG, not a second memory store.

    A rejection must not disappear just because ordinary turns push its Event
    out of read_history's tail. Scope supplies IDs; SQL returns at most 64 Events.
    Cache only within this request bound to its immutable before-head.
    """
    cache = {}
    def read(basis_ids):
        ids = tuple(sorted(set(basis_ids))[:48])
        if not ids or not head: return []
        if ids not in cache:
            with storage.connect() as db:
                values = db.execute('''WITH RECURSIVE lineage(id) AS (
                    SELECT ? UNION SELECT h.parent_id FROM world_history_v3 h
                    JOIN lineage l ON h.id=l.id WHERE h.parent_id IS NOT NULL
                ) SELECT e.value FROM lineage l JOIN world_history_v3 h ON h.id=l.id,
                    json_each(CASE WHEN json_valid(h.payload_json) THEN h.payload_json ELSE '{}' END,'$.events') e
                WHERE e.type='object' AND json_type(e.value,'$.continuity')='array' AND EXISTS (
                    SELECT 1 FROM json_each(e.value,'$.continuity') b,
                    json_each(b.value,'$.basis_ids') basis
                    WHERE basis.value IN (SELECT value FROM json_each(?)))
                ORDER BY json_extract(e.value,'$.turn_id') DESC, json_extract(e.value,'$.id') DESC LIMIT 64''',
                    (head, json.dumps(ids))).fetchall()
            cache[ids] = [json.loads(value[0]) for value in reversed(values)]
        return deepcopy(cache[ids])
    return read


def migrate_snapshot(db, source):
    """Idempotent even when the same before snapshot occurs in many variants."""
    from hashlib import sha256
    if source.get('schema_version')==3:
        snapshot = migrate_v2(source).snapshot
        restore_biographical_secrets(db, snapshot)
        return snapshot,[]
    digest=sha256(json.dumps(source,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    row=db.execute('SELECT snapshot_json,report_json FROM world_migrations_v3 WHERE source_hash=?',(digest,)).fetchone()
    if row:return migrate_v2(json.loads(row[0])).snapshot,json.loads(row[1])
    result=migrate_v2(source)
    snapshot=result.snapshot
    snapshot['history_head']=append_history(db,None,result.history)
    db.execute('INSERT INTO world_migrations_v3(source_hash,snapshot_json,report_json) VALUES(?,?,?)',
        (digest,json.dumps(snapshot,ensure_ascii=False),json.dumps(result.report,ensure_ascii=False)))
    return snapshot,result.report


def committed_snapshot(db, before_snapshot, resolved):
    """Caller commits this snapshot, its variant and this batch in ONE transaction."""
    state=assert_world_state_v3_invariants(resolved.state,before_snapshot['world_state'])
    snapshot=deepcopy(before_snapshot)
    snapshot['world_state']=state
    from backend.services.npc_review import publish_cards
    publish_cards(snapshot, resolved)
    snapshot['history_head']=append_history(db,before_snapshot.get('history_head'),resolved.history, before=before_snapshot['world_state'], after=state)
    return snapshot


def migrate_database(storage):
    """One transaction converts all writable snapshots, including inactive variants."""
    with storage.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        initialize(db)
        if db.execute("SELECT COUNT(*) FROM schema_migrations WHERE name IN ('runtime_v3','runtime_v3_lifecycle_calendar')").fetchone()[0]==2:return
        starts = {}
        for row in db.execute('SELECT id,state_json FROM saves').fetchall():
            candidate = json.loads(row['state_json'])
            first = db.execute('SELECT before_json FROM turns WHERE save_id=? ORDER BY sequence LIMIT 1', (row['id'],)).fetchone()
            if first: candidate = json.loads(first[0])
            starts[row['id']] = migrate_v2(candidate).snapshot['world_state']['meta']['world_time']
        def migrated(source, save_id):
            result, report = migrate_snapshot(db, source)
            if (not source.get('world_state', {}).get('meta', {}).get('calendar')
                    and not source.get('world_clock', {}).get('calendar') and save_id in starts):
                start = starts[save_id]
                from backend.runtime_v3.models import Calendar
                result['world_state']['meta']['calendar'] = Calendar(start_minute=start, start_weekday=start//1440%7).model_dump()
            return result, report
        for table, columns in (('saves',('state_json',)),('turns',('before_json','after_json')),
            ('game_jobs',('before_json','memory_before_json')),('actor_switches',('before_json','after_json'))):
            exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
            if not exists:continue
            available={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
            fields=[c for c in columns if c in available]
            for row in db.execute('SELECT rowid AS migration_row,* FROM '+table).fetchall():
                for column in fields:
                    if row[column]:
                        snapshot,_=migrated(json.loads(row[column]), row['id'] if table=='saves' else row['save_id'])
                        db.execute('UPDATE '+table+' SET '+column+'=? WHERE rowid=?',(json.dumps(snapshot,ensure_ascii=False),row['migration_row']))
        for table in ('response_variants','archived_turns'):
            for row in db.execute('SELECT rowid AS migration_row,* FROM '+table).fetchall():
                payload=json.loads(row['payload'])
                for field in ('before_json','after_json'):
                    if payload.get(field):payload[field]=json.dumps(migrated(json.loads(payload[field]), row['save_id'])[0],ensure_ascii=False)
                db.execute('UPDATE '+table+' SET payload=? WHERE rowid=?',(json.dumps(payload,ensure_ascii=False),row['migration_row']))
                if table=='response_variants' and row['memory_before_json']:
                    snapshot,_=migrated(json.loads(row['memory_before_json']), row['save_id'])
                    db.execute('UPDATE response_variants SET memory_before_json=? WHERE rowid=?',(json.dumps(snapshot,ensure_ascii=False),row['migration_row']))
        from backend.repositories.living_world import project
        for row in db.execute('SELECT id,state_json FROM saves').fetchall():
            project(db,row['id'],json.loads(row['state_json']))
        db.execute("INSERT OR IGNORE INTO schema_migrations(name) VALUES('runtime_v3')")
        db.execute("INSERT OR IGNORE INTO schema_migrations(name) VALUES('runtime_v3_lifecycle_calendar')")


def advance_receipt_reader(storage, head):
    """Bounded opportunity receipts in the existing branch History DAG."""
    def read(candidate_ids):
        ids = sorted(set(candidate_ids))[:64]
        if not head or not ids: return set()
        with storage.connect() as db:
            rows = db.execute('''WITH RECURSIVE lineage(id) AS (
                SELECT ? UNION SELECT h.parent_id FROM world_history_v3 h
                JOIN lineage l ON h.id=l.id WHERE h.parent_id IS NOT NULL)
                SELECT DISTINCT c.value FROM lineage l JOIN world_history_v3 h ON h.id=l.id,
                json_each(h.payload_json,'$.state_changes') change,
                json_each(CASE json_extract(change.value,'$.kind')
                    WHEN 'long_term_advance' THEN json_extract(change.value,'$.report.accepted')
                    WHEN 'long_term_period' THEN json_array(json_object(
                        'candidate_ids',json_extract(change.value,'$.accepted_candidate_ids')))
                    END) accepted,
                json_each(accepted.value,'$.candidate_ids') c
                WHERE json_extract(change.value,'$.kind') IN ('long_term_advance','long_term_period')
                  AND c.value IN (SELECT value FROM json_each(?)) LIMIT 64''',
                (head,json.dumps(ids))).fetchall()
        return {row[0] for row in rows}
    return read


def relationship_reader(storage, head, *, candidates=()):
    """Exact evidence lookup on the recorded BEFORE lineage, including tombstones.

    Filter receipts in SQLite rather than loading unbounded relationship history.
    Both consumption and player edits live in the existing immutable History DAG.
    """
    cache = {}
    def read(pair, event_ids):
        key = (pair, tuple(sorted(event_ids)))
        if key not in cache:
            with storage.connect() as db:
                rows = db.execute('''WITH RECURSIVE lineage(id) AS (
                    SELECT ? UNION SELECT h.parent_id FROM world_history_v3 h
                    JOIN lineage l ON h.id=l.id WHERE h.parent_id IS NOT NULL
                ), batches AS (
                    SELECT CASE WHEN json_valid(h.payload_json) THEN h.payload_json ELSE '{}' END AS payload
                    FROM lineage l JOIN world_history_v3 h ON h.id=l.id
                ), changes AS (
                    SELECT c.value AS value FROM batches, json_each(payload,'$.relationship_changes') c
                    WHERE c.type='object' AND json_extract(c.value,'$.entity')=?
                ), evidence AS (
                    SELECT e.value, e.type FROM batches, json_each(payload,'$.events') e
                    UNION ALL SELECT value, type FROM json_each(?)
                ) SELECT DISTINCT e.value FROM evidence e
                WHERE e.type='object' AND json_type(e.value,'$.turn_id')='integer'
                AND json_extract(e.value,'$.turn_id') >= 0
                AND json_extract(e.value,'$.id') IN (SELECT value FROM json_each(?))
                AND NOT EXISTS (
                    SELECT 1 FROM changes c WHERE
                    (json_extract(c.value,'$.source') IN ('player_edit','player_input') AND
                     json_extract(c.value,'$.turn_id') >= json_extract(e.value,'$.turn_id')) OR
                    EXISTS (SELECT 1 FROM json_each(c.value,'$.source_event_ids') used
                            WHERE used.value=json_extract(e.value,'$.id'))
                ) LIMIT 8''', (head, pair, json.dumps(list(candidates)), json.dumps(event_ids))).fetchall()
            cache[key] = [json.loads(row[0]) for row in rows]
        return deepcopy(cache[key])
    return read


def restore_biographical_secrets(db, snapshot):
    """Read-time compatibility, proven by the original onboarding History batch.

    The 32-item limit is the original SecretDraft contract. Both independently
    generated fact/event hashes, creation confirmation and operation receipt must
    match. No text/subject/owner heuristics and no writes to historical snapshots.
    Existing beliefs, including retired ones, always win.
    """
    from backend.runtime_v3.milestones import stable_id
    from backend.runtime_v3.models import Knowledge
    import json
    state = snapshot['world_state']
    candidates = {fid for fid, f in state['facts'].items()
                  if fid.startswith('biography_') and not f.get('secret_keeper_ids')}
    if not candidates or not snapshot.get('history_head'):
        return
    batches = db.execute('''WITH RECURSIVE lineage(id) AS (
        SELECT ? UNION SELECT h.parent_id FROM world_history_v3 h JOIN lineage l ON h.id=l.id
        WHERE h.parent_id IS NOT NULL)
        SELECT payload_json FROM world_history_v3 WHERE id IN (SELECT id FROM lineage)
        AND json_valid(payload_json) AND EXISTS (
            SELECT 1 FROM json_each(payload_json,'$.state_changes') c
            WHERE json_extract(CASE WHEN c.type='object' THEN c.value ELSE '{}' END,'$.kind')='character_creation')''',
        (snapshot['history_head'],)).fetchall()
    for row in batches:
        batch = json.loads(row[0])
        changes = batch.get('state_changes', [])
        if not isinstance(changes, list):
            continue
        changes = [c for c in changes if isinstance(c, dict)]
        creations = {c.get('entity'): c.get('id') for c in changes
                     if c.get('kind') == 'character_creation' and c.get('source') == 'explicit_confirmation'}
        events = {e.get('id'): e for e in batch.get('events', []) if isinstance(e, dict) and isinstance(e.get('id'), str)}
        for receipt in changes:
            cid = receipt.get('entity'); operation = receipt.get('operation_id')
            if not isinstance(cid, str) or not isinstance(operation, str):
                continue
            if receipt.get('kind') != 'operation_receipt' or cid not in creations or cid not in state['characters'] or not operation:
                continue
            if creations[cid] != stable_id('onboarding', operation):
                continue
            for index in range(32):
                fid = stable_id('biography', [operation, index])
                eid = stable_id('onboarding-secret', [operation, index])
                event = events.get(eid, {})
                if fid not in candidates or event.get('participants') != [cid] or event.get('fact_ids') != [fid]:
                    continue
                fact = state['facts'][fid]
                fact.update(story_secret=True, secret_subject_ids=list(dict.fromkeys([*fact.get('secret_subject_ids', []), cid])),
                            secret_keeper_ids=[cid])
                key = cid + ':' + fid
                if key not in state['knowledge']:
                    state['knowledge'][key] = Knowledge(actor_id=cid, fact_id=fid, confirmed_once=True,
                        source_event_id=eid, evidence=event.get('text', ''), source_turn=event.get('turn_id', 0)).model_dump()
