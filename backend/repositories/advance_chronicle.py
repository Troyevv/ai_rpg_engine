"""Immutable report and historical images, addressed by the active turn AND variant."""
import json

from backend.runtime_v3 import advance_chronicle as chronicle
from backend.runtime_v3.models import assert_world_state_v3_invariants
from backend.runtime_v3.repository import restore_biographical_secrets
from backend.runtime_v3.personality import initialize_profiles
from backend.repositories.portraits import world_asset


def interval(db, start, end, *, include_turns=False):
    sections = ('events', 'state_changes', 'relationship_changes', 'knowledge_acquisitions', 'movements')
    if include_turns:
        sections += ('turns',)
    packets = []
    visited = set()
    partial = False
    while end != start:
        if not end or end in visited:
            return [], True  # Unproven boundary: never borrow an unrelated interval.
        visited.add(end)
        row = db.execute('SELECT parent_id,payload_json FROM world_history_v3 WHERE id=?', (end,)).fetchone()
        if not row:
            return [], True
        end = row['parent_id']
        try:
            batch = json.loads(row['payload_json'])
            packet = {}
            for section in sections:
                rows = batch.get(section, [])
                if not isinstance(rows, list):
                    partial = True
                    continue
                packet[section] = [r for r in rows if isinstance(r, dict)]
                partial |= len(rows) != len(packet[section])
            packets.append(packet)
        except (ValueError, TypeError, AttributeError):
            partial = True
    return packets[::-1], partial


def origin(db, sid, before, report):
    execution = report.get('execution_id')
    previous = before.get('last_long_term_advance') or {}
    if not execution or previous.get('execution_id') != execution:
        return before, False
    # A continuation can straddle an ordinary decision turn. Only turns still
    # present on this save's selected branch can supply the initial portrait.
    row = db.execute("""SELECT before_json FROM turns WHERE save_id=? AND kind='long_term'
        AND json_extract(after_json,'$.last_long_term_advance.execution_id')=?
        ORDER BY sequence LIMIT 1""", (sid, execution)).fetchone()
    if row:
        first = json.loads(row[0])
        if first['world_state']['meta']['world_time'] == report['start']:
            return first, False
    return before, True


def prepare(db, snapshot, current=None):
    snapshot = dict(snapshot, world_state=assert_world_state_v3_invariants(snapshot['world_state']))
    restore_biographical_secrets(db, snapshot)
    state = snapshot['world_state']
    if current is not None:
        # Later disclosure cannot enlarge history. Retired Knowledge and new
        # visual restrictions still apply when reopening an old variant.
        state['knowledge'] = {k:v for k,v in state['knowledge'].items()
                              if current['knowledge'].get(k, {}).get('status') == v['status']}
        gates = state['meta'].setdefault('visual_field_facts', {})
        for cid, fields in current['meta'].get('visual_field_facts', {}).items():
            for field, facts in fields.items():
                target = gates.setdefault(cid, {}).setdefault(field, [])
                target.extend(fid for fid in facts if fid not in target)
    return initialize_profiles(snapshot)


def project(db, sid, before, after, final=None, current=None):
    before, partial = origin(db, sid, before, after['last_long_term_advance'])
    packets, damaged = interval(db, before.get('history_head'), after.get('history_head'))
    if final is not None:
        packets.append(final)
    elif not packets or not any(c.get('kind') == 'long_term_advance' for c in packets[-1].get('state_changes', [])):
        damaged = True
    current_facts = None
    if current is not None:
        from backend.runtime_v3.secrets import visible_fact_ids
        current_facts = visible_fact_ids(current)
    return chronicle.build(prepare(db, before, current), prepare(db, after, current), packets, partial or damaged, current_facts)


def read(repo, sid, tid, variant, *, image=None):
    with repo.connect() as db:
        db.execute('BEGIN')
        row = db.execute("""SELECT t.before_json,t.after_json,s.state_json,s.world_id
            FROM turns t JOIN saves s ON s.id=t.save_id JOIN worlds w ON w.id=s.world_id
            WHERE t.id=? AND t.save_id=? AND t.active_variant_id=? AND t.kind='long_term' AND w.deleted=0""",
                         (tid, sid, variant)).fetchone()
        if not row:
            raise LookupError
        after, current = (json.loads(row[k]) for k in ('after_json', 'state_json'))
        state = current['world_state']
        if (chronicle.observer(state) != chronicle.observer(after['world_state']) or
                state['camera']['controlled_actor_id'] != after['world_state']['camera']['controlled_actor_id'] or
                not after.get('last_long_term_advance')):
            raise LookupError
        report = None
        if state == after['world_state'] and current.get('history_head') == after.get('history_head'):
            saved = db.execute("""SELECT json_extract(payload_json,'$.advance_chronicle')
                FROM world_history_v3 WHERE id=? AND json_valid(payload_json)""", (after.get('history_head'),)).fetchone()
            if saved and isinstance(saved[0], str):
                try:
                    cached = json.loads(saved[0])
                except ValueError:
                    cached = None
                if isinstance(cached, dict) and cached.get('version') == 1 and all(
                        isinstance(cached.get(key), list) for key in ('people', 'timeline')):
                    report = cached
        if report is None:
            report = project(db, sid, json.loads(row['before_json']), after, current=state)
        if image:
            cid, side, aid = image
            person = next((p for p in report['people'] if p['id'] == cid), {})
            portrait = (person.get(side) or {}).get('portrait') or {}
            if portrait.get('asset_id') != aid:
                raise LookupError
            return world_asset(db, row['world_id'], aid)
        advance = after['last_long_term_advance']
        if report.get('wishes'):
            report['wish_mode'] = advance.get('request', {}).get('wish_mode', 'desired')
        if chapter := advance.get('chapter'):
            from backend.runtime_v3.long_term_calendar import chapter_timeline
            report['chapter'] = dict(chapter, amount=advance['request']['amount'], unit=advance['request']['unit'],
                                     **chapter_timeline(after['world_state'], advance['start'], advance['actual_target']))
            span = max(1, advance['actual_target'] - advance['start'])
            marks = {}
            for entry in report['timeline']:
                minute = entry.get('minute')
                if minute is not None and advance['start'] < minute < advance['actual_target']:
                    bucket = (minute - advance['start']) * 3 // span
                    marks.setdefault(bucket, dict(at=(minute - advance['start']) / span, label=entry['label']))
            report['chapter']['marks'] = list(marks.values())
        return report

def diagnostic_report(repo, sid, jid, *, full=False):
    """GM context export for exactly the selected job, including inactive variants."""
    with repo.connect() as db:
        db.execute('BEGIN')
        row = db.execute("""SELECT j.status, json_extract(j.config_json,'$.private_artifacts') AS private, v.id AS variant_id,
                json_extract(j.before_json,'$.history_head') AS before_head,
                COALESCE(json_extract(json_extract(v.payload,'$.after_json'),'$.history_head'),
                         json_extract(j.lta_checkpoint_json,'$.snapshot.history_head')) AS after_head,
                json_extract(j.config_json,'$._retry_chapter_variant') AS retry_of,
                json_extract(j.config_json,'$.long_term_advance') AS parameters, j.attempt_epoch,
                j.warnings_json, j.repair_diagnostics_json, json_extract(j.lta_checkpoint_json,'$.final.warnings') AS final_warnings,
                json_extract(v.payload,'$.sequence') AS turn_number,
                COALESCE(json_extract(json_extract(v.payload,'$.after_json'),'$.last_long_term_advance'),
                         json_extract(j.lta_checkpoint_json,'$.report')) AS report,
                json_extract(j.config_json,'$._lta_progress') AS progress
            FROM game_jobs j LEFT JOIN response_variants v ON v.job_id=j.id AND v.save_id=j.save_id
            WHERE j.id=? AND j.save_id=? AND j.kind='long_term'""", (jid, sid)).fetchone()
        if not row:
            raise LookupError('Переход не найден в этом прохождении.')
        if row['private'] or db.execute("""SELECT 1 FROM llm_requests WHERE save_id=?
                AND json_extract(config_json,'$.private_artifacts')=1 LIMIT 1""", (sid,)).fetchone():
            return None
        report = json.loads(row['report'] or 'null')
        keys = ('execution_id','request','start','requested_target','actual_target','status','stop_reason','review_reason',
                'failure','period_offset','periods','previous_calls','llm_calls','max_llm_calls','coverage',
                'unresolved','diagnostics','stalled','wish_threads','pending_stages','interruption','resumable')
        if full:
            keys += ('accepted','quiet','decisions','chapter','story_plan','accepted_memory')
        audit = dict(job_id=jid, job_status=row['status'], variant_id=row['variant_id'], turn_number=row['turn_number'],
                     progress=json.loads(row['progress'] or 'null'),
                     report={key: report[key] for key in keys if key in report} if report is not None else None)
        if not full:
            return audit

        from backend.repositories.lta_export import attempt_requests, redact_credentials
        start = row['before_head']
        partial = False
        if row['retry_of']:
            # Scene-only retries inherit their source's period History. Export only this job's suffix.
            source = db.execute("""SELECT json_extract(j.lta_checkpoint_json,'$.snapshot.history_head') AS head
                FROM response_variants v JOIN game_jobs j ON j.id=v.job_id AND j.save_id=v.save_id
                WHERE v.save_id=? AND v.id=?""", (sid, row['retry_of'])).fetchone()
            if source:
                start = source['head']
            else:
                partial = True
        packets = []
        if row['after_head'] and not partial:
            packets, partial = interval(db, start, row['after_head'], include_turns=True)
        for packet in packets:
            for change in packet['state_changes']:
                if change.get('kind') == 'long_term_advance':
                    change.pop('report', None)  # The report is already included above.
        return redact_credentials(dict(version=1, save_id=sid, **audit, chapter_retry_of=row['retry_of'],
                                       attempt_epoch=row['attempt_epoch'], parameters=json.loads(row['parameters'] or 'null'),
                                       warnings=json.loads(row['warnings_json'] or '[]'),
                                       repairs=json.loads(row['repair_diagnostics_json'] or '[]'),
                                       final_warnings=json.loads(row['final_warnings'] or '[]'),
                                       requests=attempt_requests(db, sid, jid), history=packets, history_partial=partial))
