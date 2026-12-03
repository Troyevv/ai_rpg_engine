"""Shared portrait selection for cards, genealogy and future phone consumers."""
from backend.runtime_v3.birth_identity import is_game_birth, birth_sex_disclosed
from backend.runtime_v3.calendar import age_on, current_time, profile_of


from backend.runtime_v3.nature import automatic_portrait, human_development, known
from backend.runtime_v3.space_time import experienced_age


def life_period(state, cid):
    actor=state['characters'][cid]
    age=experienced_age(state, actor)
    stage=('infant' if age<2 else 'child' if age<13 else 'adolescent' if age<18 else 'adult') if age is not None and human_development(actor) else actor.get('developmental_stage','unknown')
    return age,stage


def visual_age(state, cid):
    age, stage = life_period(state, cid)
    if stage in ('infant','child','adolescent'): return stage
    if stage != 'adult': return None
    return 'elderly' if age is not None and age >= 60 else 'mature_adult' if age is not None and age >= 35 else 'young_adult'


def advance_portrait_ages(state, previous, changes):
    """An explicit LTA write. Uploaded originals and artistic age belong to the editor."""
    for cid, old_age in previous.items():
        actor = state['characters'][cid]
        art = actor['procedural_portrait']
        if not automatic_portrait(actor) or art.get('visual_age_mode') == 'manual' or art['form'] != 'human':
            continue
        new_age = visual_age(state, cid)
        if not new_age or old_age == new_age:
            continue
        _, stage = life_period(state, cid)
        # Keep every graphic layer including inherited features and manual styling.
        updated = dict(art, stage=stage, visual_age=new_age)
        actor['procedural_portrait'] = updated
        changes.append(dict(kind='portrait_visual_age', entity=cid, before=old_age, after=new_age,
                            minute=state['meta']['world_time'], turn_id=state['meta']['turn_id'],
                            basis=dict(birth_date=actor['birth_date'], date=current_time(state)['date'])))


def authorized(state, cid):
    from backend.runtime_v3.reproduction import known_birth
    from backend.runtime_v3.appearance import VISUAL_FIELDS, visual_fields_disclosed
    observer = state['camera']['controlled_actor_id']
    return cid in state['characters'] and known_birth(state,cid,observer) and visual_fields_disclosed(state,cid,observer,VISUAL_FIELDS)


def visible_image(state, cid, portrait):
    actor = state['characters'][cid]
    form_id = portrait.get('form_id')
    if not form_id:
        return not actor.get('forms') or not (actor.get('manifestation') or {}).get('form_id')
    form = actor.get('forms', {}).get(form_id)
    return (form is not None and form_id == (actor.get('manifestation') or {}).get('form_id')
            and known(state, cid, state['camera']['controlled_actor_id'], form.get('fact_id')))


def select_portrait(state, cid):
    if automatic_portrait(state['characters'][cid]) and state['characters'][cid].get('portrait_mode') == 'procedural': return None
    age,stage=life_period(state,cid)
    rows=[]
    for p in state['characters'][cid].get('portraits',[]):
        if p['deleted'] or not visible_image(state,cid,p) or not p.get('form_id') and p['stage']!=stage: continue
        if any(p[k] is not None for k in ('min_age','max_age')):
            if age is None or p['min_age'] is not None and age<p['min_age'] or p['max_age'] is not None and age>p['max_age']: continue
        rows.append(p)
    return max(rows,key=lambda p:(bool(p.get('form_id')),p['order'],p['id']),default=None)


def silhouette(state,cid):
    actor=state['characters'][cid];observer=state['camera']['controlled_actor_id']
    from backend.runtime_v3.appearance import visual_fields_disclosed
    if not visual_fields_disclosed(state,cid,observer,('Пол',)): return 'neutral'
    sex=actor.get('biological_sex')
    def known(fid):
        return state['knowledge'].get(f'{observer}:{fid}', {}).get('status') == 'known'
    if not birth_sex_disclosed(state, cid, observer, known): return 'neutral'
    return sex if sex in ('male','female') else 'neutral'


def projection(state,cid):
    if not authorized(state,cid): return dict(portrait=None,silhouette='neutral')
    p=select_portrait(state,cid)
    actor = state['characters'][cid]
    eligible = automatic_portrait(actor) and known(state, cid, state['camera']['controlled_actor_id'], (actor.get('nature') or {}).get('fact_id'))
    descriptor = actor.get('procedural_portrait') if eligible else None
    # Legacy period-bound portraits retain their selection rules. Explicit artistic
    # age choices persist independently of the canon; privacy gates below still apply.
    if descriptor and descriptor.get('visual_age_mode') != 'manual' and descriptor.get('stage') != life_period(state,cid)[1]: descriptor=None
    # Game births have private life/appearance semantics; do not disclose descriptors.
    if is_game_birth(state,cid) and state['camera']['controlled_actor_id'] != cid: descriptor=None
    return dict(**({'portrait_generation':False} if not eligible else {}), procedural_portrait=descriptor, portrait={k:p[k] for k in ('id','asset_id','width','height','crop','label')} if p else None,
                silhouette=silhouette(state,cid) if eligible else 'neutral')
