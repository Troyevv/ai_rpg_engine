"""Atomic portrait edits; immutable originals retained across all snapshot lineage.

Removal detaches a reference in this snapshot. Physical cleanup is intentionally
conservative: assets live for the DB lifetime because archived turns/variants and
copied saves may still reference them. No unsafe reachability guesses or TTL.
"""
import json
import uuid
from copy import deepcopy
from backend.runtime_v3.models import PortraitReference, WorldHistoryV3
from backend.runtime_v3.portraits import authorized, life_period, visible_image


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS portrait_assets (
      id TEXT PRIMARY KEY, world_id INTEGER NOT NULL, content BLOB NOT NULL,
      width INTEGER NOT NULL, height INTEGER NOT NULL,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    db.execute("""CREATE TABLE IF NOT EXISTS portrait_asset_access (
      asset_id TEXT NOT NULL, scope TEXT NOT NULL, owner TEXT NOT NULL,
      PRIMARY KEY(asset_id,scope,owner))""")
    db.execute("""CREATE TABLE IF NOT EXISTS portrait_proposals (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, owner TEXT NOT NULL, revision INTEGER NOT NULL,
        request_json TEXT NOT NULL, status TEXT NOT NULL, result_json TEXT NOT NULL DEFAULT '{}')""")
    db.execute("INSERT OR IGNORE INTO schema_migrations(name) VALUES('portrait_asset_access_v2')")
    db.execute("INSERT OR IGNORE INTO schema_migrations(name) VALUES('portrait_assets_v1')")


def load(db,sid,cid):
    row=db.execute('SELECT s.* FROM saves s JOIN worlds w ON w.id=s.world_id WHERE s.id=? AND w.deleted=0',(sid,)).fetchone()
    if row is None: raise ValueError('Портрет недоступен.')
    snapshot=json.loads(row['state_json'])
    from backend.runtime_v3.models import assert_world_state_v3_invariants
    from backend.runtime_v3.appearance import initialize_profiles
    snapshot['world_state']=assert_world_state_v3_invariants(snapshot['world_state'])
    initialize_profiles(snapshot)
    if not authorized(snapshot['world_state'],cid): raise ValueError('Портрет недоступен.')
    return row,snapshot


def listing(repo,sid,cid):
    with repo.connect() as db:
        row,snapshot=load(db,sid,cid)
        from backend.runtime_v3.portraits import projection
        state=snapshot['world_state']
        from backend.services.draft_portraits import editor_metadata
        metadata=editor_metadata(state,cid,row['world_id']) if procedural_access(state,cid) else {}
        return dict(revision=row['revision'],portraits=[p for p in snapshot['world_state']['characters'][cid]['portraits'] if not p['deleted'] and visible_image(state,cid,p)],
                    **projection(state,cid), **metadata)


def asset(repo,sid,cid,aid):
    with repo.connect() as db:
        row,snapshot=load(db,sid,cid)
        if not any(p['asset_id']==aid and not p['deleted'] and visible_image(snapshot['world_state'],cid,p) for p in snapshot['world_state']['characters'][cid]['portraits']):
            raise ValueError('Портрет недоступен.')
        return world_asset(db, row['world_id'], aid)


def world_asset(db, world_id, aid):
    value=db.execute("SELECT content FROM portrait_assets WHERE id=? AND (world_id=? OR EXISTS (SELECT 1 FROM portrait_asset_access a WHERE a.asset_id=portrait_assets.id AND a.scope='world' AND a.owner=?))",(aid,world_id,str(world_id))).fetchone()
    if value is None: raise ValueError('Портрет недоступен.')
    return value[0]


def procedural_access(state,cid):
    from backend.runtime_v3.birth_identity import is_game_birth
    from backend.runtime_v3.nature import known
    fact = (state['characters'].get(cid, {}).get('nature') or {}).get('fact_id')
    return known(state,cid,state['camera']['controlled_actor_id'],fact) and authorized(state,cid) and (not is_game_birth(state,cid) or state['camera']['controlled_actor_id']==cid)


def edit(repo,sid,cid,revision,*,image=None,portrait_id=None,changes=None,remove=False,descriptor=None,mode=None,descriptors=None,preserve_mode=False):
    from backend.runtime_v3.repository import append_history
    from backend.repositories.living_world import project
    changes=changes or {}
    if set(changes)-{'crop','label','stage','min_age','max_age','make_current','form_id'}: raise ValueError('Неизвестное поле портрета.')
    with repo.connect() as db:
        db.execute('BEGIN IMMEDIATE');repo._assert_idle(db,sid)
        row,snapshot=load(db,sid,cid)
        if row['revision']!=revision: raise ValueError('Сейв изменился. Обнови карточку.')
        actor=snapshot['world_state']['characters'][cid];before=deepcopy(actor['portraits'])
        aid=uuid.uuid4().hex if image is not None else None
        batch=WorldHistoryV3()
        if descriptor is not None or descriptors:
            from backend.services.draft_portraits import apply_descriptor
            state=snapshot['world_state']
            for target, art in (descriptors or {cid:descriptor}).items():
                if not procedural_access(state,target): raise ValueError('Портрет недоступен.')
                current=state['characters'][target]
                before={k:current.get(k) for k in ('procedural_portrait','portrait_mode')}
                apply_descriptor(state,target,art,mode,preserve_mode=preserve_mode)
                after={k:current[k] for k in before}
                batch.state_changes.append(dict(kind='portrait_edit',entity=target,source='user_illustration',
                    minute=state['meta']['world_time'],before=before,after=after))
        else:
            mutate(actor,snapshot['world_state'],cid,image=image,asset_id=aid,portrait_id=portrait_id,changes=changes,remove=remove)
            batch.state_changes.append(dict(kind='portrait_edit',entity=cid,source='user_attachment',
                minute=snapshot['world_state']['meta']['world_time'],before=before,after=deepcopy(actor['portraits'])))
        if image is not None:
            content,w,h=image
            db.execute('INSERT INTO portrait_assets(id,world_id,content,width,height) VALUES(?,?,?,?,?)',(aid,row['world_id'],content,w,h))
        snapshot['history_head']=append_history(db,snapshot.get('history_head'),batch.to_dict())
        project(db,sid,snapshot)
        db.execute('UPDATE saves SET state_json=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(json.dumps(snapshot,ensure_ascii=False),sid))
    return listing(repo,sid,cid)


def mutate(actor,state,cid,*,author=False,image=None,asset_id=None,portrait_id=None,changes=None,remove=False):
    """Shared save/draft metadata operation. The caller owns transaction and bytes."""
    changes=changes or {}
    actor.setdefault('portraits',[])
    existing=next((p for p in actor['portraits'] if p['id']==portrait_id and not p['deleted']),None)
    if not author and existing and not visible_image(state,cid,existing):
        raise ValueError('Портрет недоступен.')
    if portrait_id is not None and existing is None: raise ValueError('Портрет недоступен.')
    if changes.get('form_id') and changes['form_id'] not in actor.get('forms', {}): raise ValueError('Неизвестный облик.')
    if not author and changes.get('form_id') and not visible_image(state,cid,changes):
        raise ValueError('Портрет недоступен.')
    if image is not None:
        if len(actor['portraits'])>=128: raise ValueError('Достигнут лимит 128 портретов персонажа.')
        _,w,h=image
        _,stage=life_period(state,cid)
        p=PortraitReference(id=uuid.uuid4().hex,asset_id=asset_id,width=w,height=h,stage=stage,form_id=(actor.get('manifestation') or {}).get('form_id'),
            order=max((p['order'] for p in actor['portraits']),default=0)+1).model_dump()
        if existing: p.update({k:deepcopy(existing[k]) for k in ('stage','min_age','max_age','label')})
        actor['portraits'].append(p)
    elif existing: p=existing
    else: raise ValueError('Выбери изображение.')
    p.update({k:deepcopy(v) for k,v in changes.items() if k!='make_current'})
    if changes.get('make_current'):
        p['order']=max((x['order'] for x in actor['portraits']),default=0)+1
        actor['portrait_mode']='auto'
    if remove: p['deleted']=True
    validated=PortraitReference.model_validate(p).model_dump();p.clear();p.update(validated)
