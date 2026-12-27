"""Lossless normalization at the new-generation boundary, never save migration."""
from copy import deepcopy


def private_fact_metadata(world):
    """Drop redundant story classifications only when ownership adds no Knowledge."""
    facts, knowledge = world.get('facts'), world.get('knowledge', {})
    if not isinstance(facts, dict) or not isinstance(knowledge, dict):
        return []
    known = {(k['actor_id'], k['fact_id']) for k in knowledge.values()
             if isinstance(k, dict) and k.get('status') == 'known'
             and isinstance(k.get('actor_id'), str) and isinstance(k.get('fact_id'), str)}
    from backend.runtime_v3.secrets import omit_nonstory_labels
    warnings = []
    for fid, fact in facts.items():
        if not isinstance(fact, dict) or fact.get('secret') is not True or fact.get('story_secret') is not False:
            continue
        keepers = fact.get('secret_keeper_ids', [])
        if not isinstance(keepers, list) or any(not isinstance(cid, str) or (cid, fid) not in known for cid in keepers):
            continue
        labels = omit_nonstory_labels(fact)
        if labels:
            warnings.append(dict(category='private_fact_story_labels', fact_id=fid, omitted=labels))
    return warnings


def birth_hints(actor):
    """Consume initial author inputs without exposing server provenance to the model."""
    group = actor.pop('twin_group', None)
    unknown = actor.pop('birth_date_unknown', False)
    hints = {}
    if isinstance(group, str) and group.strip():
        hints['twin_group'] = group.strip()
    if unknown is True and not actor.get('birth_date'):
        hints['source'] = 'unknown'
    if hints:
        actor['birth_date_provenance'] = hints


def motivations(state):
    """Legacy short_goal is input once; later editor clears remain authoritative."""
    state=deepcopy(state)
    world=state.get('world')
    if not isinstance(world,dict) or not isinstance(world.get('characters'),dict):return state
    for cid, actor in world['characters'].items():
        if not isinstance(actor,dict):continue
        text=actor.get('short_goal','')
        if not isinstance(text,str):
            from backend.services.draft_initial import DraftErrors,error,escape
            raise DraftErrors([error('/world/characters/'+escape(cid)+'/short_goal','Ожидался текст.','string_type')])
        text=text.strip()
        if not text:continue
        if cid==state.get('controlled_actor_id'):
            if not actor.get('goals'):
                from backend.services.draft_initial import DraftErrors,error,escape
                raise DraftErrors([error('/world/characters/'+escape(cid)+'/short_goal','Цель управляемого героя требует явного подтверждения автора; исходный текст сохранён.','player_agency')])
            continue
        goals=actor.get('goals')
        if not goals:actor['goals']=[text]
        elif isinstance(goals,list) and all(isinstance(g,(str,dict)) for g in goals) and not any((g if isinstance(g,str) else g.get('text'))==text for g in goals):
            from backend.services.draft_initial import DraftErrors,error,escape
            raise DraftErrors([error('/world/characters/'+escape(cid)+'/goals',
                'short_goal и goals расходятся; оба значения сохранены.','motivation_conflict')])
    return state


def merge_duplicates(state):
    """Merge compatible directed pairs without interpreting text or averaging."""
    from backend.services.draft_initial import DraftErrors,error,escape
    from backend.runtime_v3.models import Relationship,Knowledge
    from pydantic import ValidationError
    for section, fields in [('relationships',('source_id','target_id')),('knowledge',('actor_id','fact_id'))]:
        records=state['world'][section];seen={};problems=[]
        for key,record in list(records.items()):
            model=Relationship if section=='relationships' else Knowledge
            try:model.model_validate({k:v for k,v in record.items() if k in model.model_fields} if isinstance(record,dict) else record)
            except ValidationError as exc:
                problems.extend(error('/world/'+section+'/'+escape(key)+'/'+ '/'.join(escape(p) for p in e['loc']),e['msg'],e['type']) for e in exc.errors(include_input=False))
                continue
            pair=tuple(record[f] for f in fields)
            if pair not in seen:seen[pair]=key;continue
            first=seen[pair];merged=deepcopy(records[first]);conflicts=[]
            for field,value in record.items():
                if field=='id':continue
                if field not in merged:merged[field]=deepcopy(value)
                elif merged[field]==value:continue
                elif section=='relationships' and field=='context':
                    merged[field]='\n\n'.join(x for x in (merged[field],value) if x)
                elif section=='relationships' and field=='dimensions':
                    for dim,number in value.items():
                        if dim in merged[field] and merged[field][dim]!=number:conflicts.append(field+'/'+escape(dim))
                        else:merged[field][dim]=number
                else:conflicts.append(field)
            if conflicts:
                problems.extend(error(f'/world/{section}/{escape(key)}/{f}',
                    'Несовместимые дубли; исходные значения сохранены.','duplicate',
                    related_paths=[f'/world/{section}/{escape(first)}/{f}']) for f in conflicts)
            else:records[first]=merged;del records[key]
        if problems:raise DraftErrors(problems)
    return state
