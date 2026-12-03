"""Pre-game operations on the existing runtime aggregate, never a second world model."""
from copy import deepcopy
from backend.services.draft_player_view import BINDINGS, binding_errors, player_view
import base64
import hashlib
import json
import re
import uuid
from backend.services.world import normalize, KINDS, CARD_FIELDS
from backend.services.timeline import label

GROUPS={'actor':'characters','relationship':'relationships','fact':'facts','knowledge':'knowledge',
        'thread':'threads','scene':'scenes','event':'events'}
FIELDS={
 'campaign':{'title','setting','era','genre','tone','description','public_description','rules'},
 'character':{'name','aliases','fields'},
 'actor':{'location','situation','goals','intentions','emotion','obligations'},
 'relationship':{'source_id','target_id','context','dimensions','visible_to_ids'},
 'location':{'name','text'},
 'fact':{'text','secret','story_secret','secret_keeper_ids','secret_biography_ids','secret_subject_ids','secret_existence','owner_id','character_ids','evidence'},
 'knowledge':{'actor_id','fact_id','status','source_event_id'},
 'thread':{'description','state','public_state','status','character_ids','relevance','visible_to_ids'},
 'scene':{'location','participants','text','start_minute','end_minute','status'},
 'event':{'text','participants','witnesses','minute','fact_ids','player_observed'},
 'start':{'protagonist_id','controlled_actor_id','scene_id','minute'},
}

# Extend the existing editor vocabulary with the Runtime's own record fields.
from backend.services.draft_initial import EXTENSIONS, ACTOR_FIELDS, MOTIVATION_FIELDS, motivation_records, normalize_motivations, DraftErrors
from backend.runtime_v3.lifecycle import active_texts
for _section,_model in EXTENSIONS.items():
    GROUPS[_section]=_section
    FIELDS[_section]=set(_model.model_fields)-{'id'}
FIELDS['actor'].update(ACTOR_FIELDS)
FIELDS['location'].update({'parent_id','kind','aliases','space'})
FIELDS['fact'].add('claim')
FIELDS['knowledge'].update({'evidence','replaced_by','source_turn','revision'})
FIELDS['clock']={'minute','calendar','stopped'}
from backend.runtime_v3.models import ScheduledEvent, Knowledge, Character
GROUPS['scheduled_events']='scheduled_events'
FIELDS['scheduled_events']=set(ScheduledEvent.model_fields)-{'id','time_semantics'}


def prepare(original, *, portrait_warnings=None, portrait_version=3):
    if not isinstance(original,dict) or not isinstance(original.get('characters'),list):
        raise ValueError('Мир должен содержать список Characters.')
    for card in original['characters']:
        if not isinstance(card,dict) or not isinstance(card.get('id'),str) or not isinstance(card.get('name'),str) or not isinstance(card.get('fields'),dict):
            raise ValueError('Некорректная карточка персонажа.')
        if any(not isinstance(v,str) for v in card['fields'].values()):
            raise ValueError('Поля карточки должны быть текстом.')
    original=deepcopy(original)
    if isinstance(original.get('world'),dict) and original['world'].get('version')==2:
        for kind in KINDS:
            original['world'].setdefault(kind,{})
            if not isinstance(original['world'][kind],dict) or any(not isinstance(v,dict) for v in original['world'][kind].values()):
                raise ValueError(f'Некорректный раздел {kind}.')
    if not isinstance(original.get('locations',[]),list) or any(not isinstance(x,dict) for x in original.get('locations',[])):
        raise ValueError('Места должны быть списком объектов.')
    original.setdefault('locations',[])
    for card in original['characters']:
        if not isinstance(card.get('aliases',[]),list) or any(not isinstance(x,str) for x in card.get('aliases',[])):
            raise ValueError('Другие имена должны быть списком строк.')
    for key in ('world_clock','camera','sections','campaign'):
        if key in original and not isinstance(original[key],dict):raise ValueError(f'{key}: нужен объект.')
    clock=original.get('world_clock',{}).get('minute')
    if clock is not None and (type(clock) is not int or clock<0):raise ValueError('Игровое время должно быть неотрицательным целым числом.')
    from backend.services.draft_relations import merge
    state=merge(normalize_motivations(normalize(original)))
    from backend.services.timeline import current_time
    minute=current_time(state)
    state.setdefault('world_clock',{'minute':minute,'last_event_time':label(minute)})
    state.setdefault('campaign',{'title':'Новый мир','setting':'','era':'','genre':'',
        'tone':state.get('sections',{}).get('tone',''),'description':'','rules':state.get('story_notes','')})
    for i,loc in enumerate(state.get('locations',[])):
        loc.setdefault('id',f'location_{i+1}')
    for kind in KINDS:
        if not isinstance(state['world'].get(kind),dict):raise ValueError(f'Некорректный раздел {kind}.')
    if not isinstance(state['campaign'],dict) or any(not isinstance(v,str) for v in state['campaign'].values()):
        raise ValueError('Поля кампании должны быть текстом.')
    for kind in KINDS:
        for key,item in state['world'][kind].items():
            if kind not in ('relationships','knowledge'):item.setdefault('id',key)
            for field,value in item.items():
                if field.endswith('_id') and value is not None and not isinstance(value,str):raise ValueError(f'{kind}/{key}/{field}: нужна строковая ссылка.')
                if field in ('participants','witnesses','fact_ids','character_ids','event_ids') and (not isinstance(value,list) or any(not isinstance(x,str) for x in value)):
                    raise ValueError(f'{kind}/{key}/{field}: нужен список ссылок.')
    # Consume one-shot visual instructions on every intake path, including an
    # imported provider response. Creative hints must never become card prose.
    if any('portrait_traits' in card for card in state['characters']):
        from backend.services.draft_portraits import consume_authored_traits
        consume_authored_traits(state, portrait_warnings,version=portrait_version)
    return sync(state)


def sync(state):
    """Update compatibility projections from canonical data; no parsing or LLM."""
    normalize_motivations(state)
    world=state['world'];campaign=state.get('campaign',{})
    from backend.runtime_v3.secrets import initialize_authored_secrets
    initialize_authored_secrets(world)
    state.setdefault('sections',{})['tone']=campaign.get('tone','')
    state['story_notes']=campaign.get('rules','')
    for c in state['characters']:
        c['is_player']=c['id']==state.get('protagonist_id')
        a=world['characters'].get(c['id'],{})
        if 'goals' in a:a['short_goal']='\n\n'.join(active_texts(a['goals']))
        for key,field in [('short_goal','Чего хочет'),('situation','Сейчас')]:
            if key in a:c['fields'][field]=a[key]
        if 'intentions' in a:c['fields']['Намерения']='\n\n'.join(active_texts(a['intentions']))
    state['relationships']=[dict(source_id=r.get('source_id',''),target_id=r.get('target_id',''),text=r.get('context','')) for r in world['relationships'].values()]
    scene=world['scenes'].get(state.get('camera',{}).get('scene_id'))
    if scene:
        state['scene']=scene.get('text','')
        minute=state.get('world_clock',{}).get('minute')
        time_label=label(minute) if type(minute) is int else ''
        if type(minute) is int and state.get('world_clock',{}).get('calendar'):
            from backend.runtime_v3.calendar import calendar_label
            from backend.runtime_v3.models import Calendar
            try:
                calendar=Calendar.model_validate(state['world_clock']['calendar']).model_dump()
                time_label=calendar_label({'meta':{'world_time':minute,'calendar':calendar}})
            except (ValueError,TypeError):
                pass  # Invalid input remains intact for path-specific validation.
        state['world_clock']['last_event_time']=time_label
        state['scene_meta']={'time':time_label, 'location':scene.get('location',''), 'present_ids':scene.get('participants',[])}
    return state


def validate(state, *, canonical=True):
    errors=binding_errors(state);warnings=[];world=state['world']
    cards=state['characters'];ids={c['id'] for c in cards}
    def require(ok,message):
        if not ok:errors.append(message)
    from backend.runtime_v3.models import Calendar
    from backend.runtime_v3.calendar import date_parts
    configured = state.get('world_clock',{}).get('calendar')
    profile = {}
    if configured is not None:
        try:
            calendar = Calendar.model_validate(configured)
            profile = calendar.profile.model_dump()
            for observance in calendar.profile.observances:
                require(not set(observance.character_ids)-ids,'Дата календаря ссылается на неизвестного персонажа.')
        except (ValueError,TypeError): errors.append('Некорректная конфигурация календаря.')
    for actor in world['characters'].values():
        if actor.get('birth_date') is not None:
            try: date_parts(actor['birth_date'],profile)
            except (ValueError,TypeError,KeyError): errors.append('Некорректная дата рождения персонажа.')
    extension = None
    try:
        from backend.runtime_v3.models import Character, ObjectiveRelation, Condition
        from backend.runtime_v3.life import validate_life_state
        extension = dict(characters={cid:Character.model_validate(dict(id=cid, **{k:v for k,v in a.items() if k in Character.model_fields and k!='id'})).model_dump()
                                      for cid,a in world['characters'].items()},
            objective_relations={key:ObjectiveRelation.model_validate(r).model_dump() for key,r in world.get('objective_relations',{}).items()},
            conditions={key:Condition.model_validate(r).model_dump() for key,r in world.get('conditions',{}).items()},
            locations={place['id']:place for place in state['locations']}, facts=world['facts'],meta=dict(calendar=configured), camera=dict(present_character_ids=[],remote_interactions=[]))
        validate_life_state(extension)
    except (ValueError,TypeError,KeyError): errors.append('Некорректное жизненное состояние, семейные связи или условия.')
    if extension is not None:
        try:
            from backend.runtime_v3.models import Location
            from backend.runtime_v3.residence import MODELS, validate_residence_state
            spatial = dict(extension, locations={loc['id']:Location.model_validate(dict(
                id=loc['id'],name=loc['name'],description=loc.get('description',loc.get('text','')),
                **{k:loc[k] for k in ('parent_id','kind','aliases','space') if k in loc})).model_dump() for loc in state['locations']})
            for section, model in MODELS.items():
                records = world.get(section,{})
                if not isinstance(records,dict): raise ValueError('expected a canonical record map')
                spatial[section] = {key:model.model_validate(row).model_dump() for key,row in records.items()}
            validate_residence_state(spatial)
        except (ValueError,TypeError,KeyError): errors.append('Некорректные места, организации, проживание или роли.')
    require(len(ids)==len(cards),'Повтор Character ID.')
    require(all(re.fullmatch(r'[\w-]{1,100}',cid) for cid in ids),'Некорректный Character ID.')
    require(bool(cards) and all(c['name'].strip() for c in cards),'Нужны персонажи с именами.')
    require('protagonist_id' in state and (state['protagonist_id'] is None or state['protagonist_id'] in ids),'Неизвестный protagonist.')
    camera=state.get('camera',{})
    require(camera.get('mode','actor') in ('actor','observer'),'Неизвестный режим камеры.')
    require(state.get('controlled_actor_id') in ids or ('controlled_actor_id' in state and state['controlled_actor_id'] is None and camera.get('mode')=='observer'),'Не выбран controlled actor для старта.')
    for field in ('pov_actor_id','subject_id'):
        require(camera.get(field) is None or isinstance(camera[field],str) and camera[field] in ids,'Неизвестный персонаж камеры: '+field)
    require(set(world['characters'])==ids,'Character cards и character state не совпадают.')
    minute=state.get('world_clock',{}).get('minute')
    require(type(minute) is int and minute>=0,'Нужно игровое время (минута от начала недели).')
    require(state.get('camera',{}).get('scene_id') in world['scenes'],'Не выбрана стартовая сцена.')
    def refs(values,known,where):
        require(isinstance(values,list) and all(isinstance(v,str) and v in known for v in values),f'Некорректные ссылки: {where}.')
    for kind in KINDS:
        for key,item in world[kind].items():
            require(isinstance(key,str) and bool(key),f'Пустой ID в {kind}.')
            require(isinstance(item,dict),f'Некорректная сущность {kind}/{key}.')
            if not isinstance(item,dict):continue
            if 'id' in item:require(item['id']==key,f'ID не совпадает: {kind}/{key}.')
    for rid,r in world['relationships'].items():
        require(r.get('source_id') in ids and r.get('target_id') in ids,f'Отношение {rid}: неизвестный персонаж.')
        require(isinstance(r.get('context',''),str) and isinstance(r.get('dimensions',{}),dict),f'Отношение {rid}: некорректные поля.')
        if 'visible_to_ids' in r:refs(r['visible_to_ids'],ids,f'relationship visibility {rid}')
    for fid,f in world['facts'].items():
        require(isinstance(f.get('text'),str) and bool(f['text'].strip()),f'Факт {fid}: нужен текст.')
        refs(f.get('character_ids',[]),ids,f'fact {fid}')
        refs(f.get('secret_subject_ids',[]),ids,f'secret subjects {fid}')
        refs(f.get('secret_keeper_ids',[]),ids,f'secret keepers {fid}')
        refs(f.get('secret_biography_ids',[]),ids,f'secret biography {fid}')
        biography=f.get('secret_biography_ids',[])
        if isinstance(biography,list) and all(isinstance(cid,str) for cid in biography):
            require(len(set(biography)) == len(biography), 'Повторный субъект биографической тайны.')
        require(not f.get('secret_biography_ids') or f.get('story_secret'), 'Биографическая классификация допустима только для сюжетной тайны.')
        require(not f.get('secret_keeper_ids') or f.get('story_secret'), 'Хранители допустимы только для сюжетной тайны.')
        require(type(f.get('story_secret',False)) is bool, 'Неверный признак сюжетной тайны.')
        require(f.get('secret_existence','hidden') in ('hidden','discoverable'), 'Неверная видимость существования тайны.')
        require(not f.get('secret_subject_ids') or f.get('story_secret'), 'Субъекты допустимы только для сюжетной тайны.')
        if f.get('owner_id') is not None:require(isinstance(f['owner_id'],str) and f['owner_id'] in ids,f'Факт {fid}: неизвестный владелец тайны.')
    for kid,k in world['knowledge'].items():
        require(k.get('actor_id') in ids and k.get('fact_id') in world['facts'],f'Знание {kid}: ссылка не существует.')
        require(k.get('status') in ('known','suspected','unknown','outdated','refuted','superseded'),f'Знание {kid}: некорректный статус.')
        require(not k.get('source_event_id') or k['source_event_id'] in world['events'],f'Знание {kid}: неизвестный источник.')
    for sid,s in world['scenes'].items():
        refs(s.get('participants',[]),ids,f'scene {sid}')
        require(isinstance(s.get('location'),str) and bool(s['location'].strip()),f'Сцена {sid}: нужно место.')
        require(isinstance(s.get('text',''),str),f'Сцена {sid}: некорректное описание.')
        start,end=s.get('start_minute'),s.get('end_minute')
        require(type(start) is int and type(end) is int and 0<=start<=end,f'Сцена {sid}: некорректный интервал.')
    for tid,t in world['threads'].items():
        refs(t.get('character_ids',[]),ids,f'thread {tid}')
        if 'visible_to_ids' in t:refs(t['visible_to_ids'],ids,f'thread visibility {tid}')
        require(t.get('status') in ('active','developing','dormant','resolved'),f'Линия {tid}: некорректный статус.')
    for eid,e in world['events'].items():
        refs(e.get('participants',[]),ids,f'event {eid}')
        refs(e.get('witnesses',[]),ids,f'witnesses {eid}')
        refs(e.get('fact_ids',[]),set(world['facts']),f'event facts {eid}')
    for cid,c in world['characters'].items():
        require(not c.get('scene_id') or c['scene_id'] in world['scenes'],f'Персонаж {cid}: неизвестная сцена.')
        for field in MOTIVATION_FIELDS:
            try:motivation_records(c.get(field,[]),cid,field)
            except DraftErrors as exc:errors.extend(e['path']+': '+e['message'] for e in exc.errors)
    for rid,r in world['relationships'].items():
        require(isinstance(r.get('dimensions',{}),dict) and all(isinstance(v,(int,float)) and not isinstance(v,bool) and -100<=v<=100 for v in r.get('dimensions',{}).values()),f'Отношение {rid}: показатели должны быть числами от -100 до 100.')
    for tid,t in world['threads'].items():
        require(isinstance(t.get('relevance'),(int,float)) and not isinstance(t.get('relevance'),bool) and 0<=t['relevance']<=1,f'Линия {tid}: значимость от 0 до 1.')
        require(isinstance(t.get('description'),str) and isinstance(t.get('state'),str),f'Линия {tid}: нужны описание и состояние.')
        require(not t.get('last_event_id') or t['last_event_id'] in world['events'],f'Линия {tid}: неизвестное последнее событие.')
    for eid,e in world['scheduled_events'].items():
        refs(e.get('participants',[]),ids,f'scheduled {eid}')
        from backend.runtime_v3.models import ScheduledEvent, Knowledge, Character
        try:
            scheduled = ScheduledEvent.model_validate({k:v for k,v in dict(e,character_ids=e.get('participants',[])).items() if k in ScheduledEvent.model_fields})
            refs(scheduled.depends_on,set(world['scheduled_events']),f'scheduled dependencies {eid}')
            require(eid not in scheduled.depends_on,f'Отложенное событие {eid}: зависимость от самого себя.')
        except ValueError:
            require(False,f'Отложенное событие {eid}: некорректные поля договорённости.')

        require(e.get('due_minute') is None or type(e.get('due_minute')) is int and e['due_minute']>=0,f'Отложенное событие {eid}: нужен срок.')
        require(e.get('status') in ('pending','resolved','cancelled'),f'Отложенное событие {eid}: некорректный статус.')
        require(isinstance(e.get('description'),str),f'Отложенное событие {eid}: нужно описание.')
        require(not e.get('resolved_event_id') or e['resolved_event_id'] in world['events'],f'Отложенное событие {eid}: неизвестное событие завершения.')
    from backend.runtime_v3.commitments import invalid_dependencies
    if not errors:
        require(not invalid_dependencies(world['scheduled_events']), 'Циклические или неизвестные зависимости договорённостей.')
    for cid,c in world['characters'].items():
        require(c.get('location') is None or isinstance(c['location'],str),f'Персонаж {cid}: некорректное место.')
        require(isinstance(c.get('situation',''),str),f'Персонаж {cid}: некорректная ситуация.')
        require(c.get('minute') is None or type(c['minute']) is int and type(minute) is int and c['minute']<=minute,f'Персонаж {cid}: временная точка в будущем.')
    locs=state.get('locations',[])
    require(len({loc.get('id') for loc in locs})==len(locs),'Повтор ID места.')
    for loc in locs:require(isinstance(loc.get('name'),str) and bool(loc['name'].strip()) and isinstance(loc.get('text'),str),'Месту нужны название и описание.')
    for eid,e in world['events'].items():
        require(e.get('minute') is None or type(e['minute']) is int and e['minute']>=0,f'Событие {eid}: некорректное время.')
        require(not e.get('scene_id') or e['scene_id'] in world['scenes'],f'Событие {eid}: неизвестная сцена.')
    for sid,scene in world['scenes'].items():refs(scene.get('event_ids',[]),set(world['events']),f'scene events {sid}')
    for cid,c in world['characters'].items():
        require(c.get('minute') is None or type(c['minute']) is int and c['minute']>=0,f'Персонаж {cid}: некорректное время.')
        require(not c.get('last_event_id') or c['last_event_id'] in world['events'],f'Персонаж {cid}: неизвестное последнее событие.')
    start=world['scenes'].get(state.get('camera',{}).get('scene_id'),{})
    require(state.get('controlled_actor_id') is None or state['controlled_actor_id'] in start.get('participants',[]),'Управляемый персонаж должен присутствовать в стартовой сцене.')
    require(type(start.get('end_minute')) is int and type(minute) is int and start['end_minute']<=minute,'Стартовая сцена находится позже часов мира.')
    if not isinstance(start.get('text'),str) or not start['text'].strip():warnings.append('Стартовая ситуация пока не описана.')
    for c in cards:
        from backend.runtime_v3.nature import human_development
        if not human_development(world['characters'].get(c['id'], {})): continue
        age=re.search(r'\b(\d{1,3})\s*(?:лет|год)',c['fields'].get('Возраст','')+' '+c['fields'].get('Статус',''))
        if age and int(age[1])<18 and re.search(r'врач|университет|женат|замуж',json.dumps(c,ensure_ascii=False),re.I):
            warnings.append(f"{c['id']}: возраст может противоречить профессии или биографии. Проверь связанные факты и события.")
    if canonical and state.get('draft_contract')==4 and not errors:
        try:
            from backend.services.draft_initial import canonical_check
            canonical_check(state)
        except (ValueError,TypeError,KeyError) as exc: errors.append(str(exc))
    return {'errors':errors,'warnings':warnings}


def review_initial(state,source=''):
    """Advisory completeness/coherence check for generated drafts, never imported worlds."""
    warnings=[];world=state['world'];cards=state['characters'];ids={c['id'] for c in cards}
    scene=world['scenes'].get(state.get('camera',{}).get('scene_id'),{})
    actor=state.get('controlled_actor_id')
    if len(cards)>1 and not world['relationships']:
        warnings.append('Между значимыми персонажами не описано ни одного отношения. Проверь, достаточно ли связей для начала игры.')
    if len(cards)>2 and not world['threads']:
        warnings.append('Не создано открытых сюжетных линий. Проверь, есть ли у мира естественный потенциал для развития.')
    for card in cards:
        fields=card['fields']
        from backend.runtime_v3.nature import automatic_portrait
        human = automatic_portrait(world['characters'].get(card['id'], {}))
        weak=[field for field in DETAIL_MIN if (human or field not in ('Возраст','Внешность')) and weak_card_field(fields.get(field,''),field,source)]
        if weak:warnings.append(f"{card['name']}: недостаточно раскрыты поля карточки ({', '.join(weak)}).")
        if human and not appearance_is_detailed(fields.get('Внешность','')):
            warnings.append(f"{card['name']}: Внешность описана слишком общо: нужен целостный физический образ человека.")
        if len(fields.get('Характер','').strip())<35 and len(fields.get('Биография','').strip())<35:
            warnings.append(f"{card['name']}: мало информации о личности важного персонажа.")

    for r in world['relationships'].values():
        if r.get('source_id') in ids and r.get('target_id') in ids and len(r.get('context','').strip())<25:
            warnings.append('Связь между персонажами описана слишком кратко: добавь мотив и динамику.')
            break
    if scene and actor in scene.get('participants',[]):
        point=world['characters'].get(actor,{})
        if point.get('location') and point['location']!=scene.get('location'):
            warnings.append('Стартовое местоположение управляемого героя отличается от места стартовой сцены.')
        if not (point.get('situation') or scene.get('text')):
            warnings.append('У героя нет описания занятия и непосредственной стартовой ситуации.')
    return warnings


def secret_holders(state):
    """Characters who know a private fact about themselves (not merely a rumor about someone else)."""
    world=state['world']
    known={(k.get('actor_id'),k.get('fact_id')) for k in world['knowledge'].values() if k.get('status')=='known'}
    owners=set()
    for fid,fact in world['facts'].items():
        from backend.runtime_v3.secrets import legacy_secret_metadata
        meta=legacy_secret_metadata(fact, world['characters'])
        for owner in meta['secret_subject_ids']:
            if (owner,fid) in known: owners.add(owner)
    return owners


PLACEHOLDER=re.compile(r'^\s*(?:неизвестно|неизвестен|неизвестна|не указано|не задано|нет данных|\?|[-—–]|n/?a|unknown)(?:\s*[.!])?\s*$',re.I)
DETAIL_MIN={'Возраст':1,'Роль':3,'Статус':3,'Внешность':55,'Характер':65,
            'Стиль общения':45,'Привычки':35,'Сильные стороны':35,'Слабости':35,
            'Страхи и уязвимости':35,'Биография':105}


def weak_card_field(value,field,source=''):
    """Catch schema filler and verbatim idea copies; never fabricate missing details in Python."""
    if not isinstance(value,str) or PLACEHOLDER.fullmatch(value) or len(value.strip())<DETAIL_MIN[field]:return True
    if field in ('Внешность','Характер','Стиль общения','Привычки','Сильные стороны',
                 'Слабости','Страхи и уязвимости','Биография') and source:
        source_words=set(re.findall(r'[\wё]{4,}',source.casefold()))
        words=set(re.findall(r'[\wё]{4,}',value.casefold()))
        if len(words-source_words)<4:return True
    return False


def appearance_is_detailed(value):
    """Conservative advisory signal for short/generic portraits, not a keyword template.

    Word presence cannot prove visual specificity. The heuristic checks the
    density of independently described details; ambiguous cases remain for the
    human to review rather than silently triggering another provider request.
    """
    words=set(re.findall(r'[\wё]{4,}',value.casefold()))
    clauses=[part.strip() for part in re.split(r'[.;!?\n]+',value) if len(part.strip())>=12]
    return len(value.strip())>=135 and len(words)>=18 and len(clauses)>=3


def repair_scene_interval(state):
    """An unfinished active opening scene is a point in time, not an elapsed event."""
    state=deepcopy(state)
    scene=state['world']['scenes'].get(state.get('camera',{}).get('scene_id'),{})
    now=state.get('world_clock',{}).get('minute')
    if scene.get('status')=='active' and type(now) is int and now>=0:
        # This is a pre-game opening point; no elapsed interval has been played yet.
        scene['start_minute']=now
        scene['end_minute']=now
    return state


def entity(state,kind,eid):
    if kind=='campaign':return state['campaign']
    if kind=='clock':return state['world_clock']
    if kind=='start':return {'protagonist_id':state.get('protagonist_id'),'controlled_actor_id':state.get('controlled_actor_id'),
        'scene_id':state.get('camera',{}).get('scene_id'),'minute':state['world_clock'].get('minute')}
    if kind in ('character','location'):
        values=state['characters' if kind=='character' else 'locations']
        value=next((x for x in values if x['id']==eid),None)
    else:value=state['world'].get(GROUPS.get(kind,''),{}).get(eid)
    if value is None:raise ValueError('Сущность не найдена.')
    return value


def patch(state,kind,eid,field,value,*,synchronize=True):
    state=deepcopy(state);old_minute=state.get('world_clock',{}).get('minute');target=entity(state,kind,eid)
    if kind not in FIELDS:raise ValueError('Неизвестная сущность.')
    if kind=='character' and field.startswith('fields.'):
        key=field[7:]
        if not key or '.' in key or len(key)>100:raise ValueError('Некорректное поле карточки.')
        if not isinstance(value,str):raise ValueError(f'Поле «{key}» должно быть текстом. Получено значение другого типа; прежнее значение сохранено.')
        target['fields'][key]=value
    elif kind == 'clock' and field == 'stopped':
        if type(value) is not bool:
            raise ValueError('Остановка времени задаётся переключателем.')
        from backend.runtime_v3.models import ClockOffsets
        target['clocks'] = {**ClockOffsets.model_validate(target.get('clocks') or {}).model_dump(), 'stopped':value}
    elif field in FIELDS[kind]:
        if kind=='location' and field=='space' and value is not None:
            from backend.runtime_v3.models import SpaceRules
            value=SpaceRules.model_validate(value).model_dump()
        if kind=='actor' and field in MOTIVATION_FIELDS:value=motivation_records(value,eid,field)
        model=EXTENSIONS.get(kind) or (ScheduledEvent if kind=='scheduled_events' else Knowledge if kind=='knowledge' else Character if kind=='actor' and field in ACTOR_FIELDS else None)
        if model:
            # Validate the actual Runtime field contract (including nullable periods
            # and string evidence), not legacy string-list assumptions.
            model.model_validate({k:v for k,v in dict(target,**{field:value}).items() if k in model.model_fields})
        list_fields={'secret_keeper_ids','secret_biography_ids','secret_subject_ids','aliases','character_ids','participants','witnesses','fact_ids','evidence'}
        if not model and field in list_fields and (not isinstance(value,list) or any(not isinstance(x,str) for x in value)):
            raise ValueError('Нужен список строк.')
        if field in ('minute','start_minute','end_minute') and (type(value) is not int or value<0):raise ValueError('Нужно неотрицательное целое время.')
        if field in ('secret','story_secret','player_observed') and type(value) is not bool:raise ValueError('Нужно логическое значение.')
        if field=='dimensions' and (not isinstance(value,dict) or any(type(x) not in (int,float) or not -100<=x<=100 for x in value.values())):raise ValueError('Показатели должны быть числами от -100 до 100.')
        old=target.get(field)
        if not model and old is not None and type(value) is not type(old) and not (kind=='location' and field=='space' and value is None):raise ValueError('Тип поля менять нельзя.')
        # Creative text is not clipped or arbitrarily length-limited here.
        target[field]=value
    else:raise ValueError('Поле недоступно для изменения.')
    if kind=='location' and field=='parent_id':
        parents={loc['id']:loc.get('parent_id') for loc in state['locations']}
        seen={eid};current=value
        while current:
            if current in seen:raise ValueError('Локация не может быть собственным предком.')
            if current not in parents:raise ValueError('Родительская локация не найдена.')
            seen.add(current);current=parents[current]
    if kind=='start':
        state.update(protagonist_id=target['protagonist_id'],controlled_actor_id=target['controlled_actor_id'])
        state['camera']={**state.get('camera',{}),'scene_id':target['scene_id']}
        state['world_clock']={**state.get('world_clock',{}),'minute':target['minute'],'last_event_time':label(target['minute'])}
    from backend.services.draft_calendar import manual_edit
    path='/world_clock' if kind in ('start','clock') else '/world/characters/'+eid+'/birth_date' if kind=='actor' and field=='birth_date' else ''
    if not path:
        from backend.services.draft_initial import escape
        if kind in ('character','location'):
            root='characters' if kind=='character' else 'locations'
            index=next(i for i,r in enumerate(state[root]) if r['id']==eid)
            path=f'/{root}/{index}/'+('/'.join(escape(part) for part in field.split('.')))
        elif kind=='campaign':path='/campaign/'+escape(field)
        elif kind=='actor':path='/world/characters/'+escape(eid)+'/'+escape(field)
        elif GROUPS.get(kind,kind) in state['world']:path='/world/'+GROUPS.get(kind,kind)+'/'+escape(eid)+'/'+escape(field)
    state=manual_edit(state,path,old_minute)
    return sync(state) if synchronize else state


def dependencies(state,kind,eid, *, original=None):
    result=[]
    location_names=set()
    if kind=='location':
        place=entity(original if original is not None else state,kind,eid)
        location_names={n.strip().casefold() for n in [place['name'],*place.get('aliases',[])]}
    reference_fields={
        'character':{'source_id','target_id','actor_id','owner_id','holder_id','character_id',
            'controlled_actor_id','protagonist_id','participants','witnesses','character_ids',
            'visible_to_ids','secret_keeper_ids','secret_biography_ids','secret_subject_ids','present_ids','present_character_ids',
            'observed_character_ids','discovered_by','stakes_for'},
        'location':{'location_id','location_ids'},
        'fact':{'fact_id','fact_ids','life_fact_id','closure_fact_id','parentage_complete_fact_id','replaced_by'},
        'event':{'source_event_id','last_event_id','resolved_event_id','event_ids'},
        'scene':{'scene_id'}, 'scheduled_events':{'depends_on'},
        'organizations':{'organization_id','parent_id'},
    }.get(kind,set())
    def references(item, *, nested=False):
        if not isinstance(item,dict):return False
        for field,value in item.items():
            if kind=='location' and field=='location' and isinstance(value,str):
                if value==eid or value.strip().casefold() in location_names:return True
            is_reference=field in reference_fields
            if is_reference and (value==eid or isinstance(value,list) and eid in value):return True
            # Recorded history is immutable to AI editing. Inspect structured
            # references inside its snapshots; never interpret or remove prose.
            if nested and (isinstance(value,dict) and references(value,nested=True) or
                           isinstance(value,list) and any(references(v,nested=True) for v in value)):
                return True
        return False
    for group,items in state['world'].items():
        if not isinstance(items,dict):continue
        for key,item in items.items():
            if group==GROUPS.get(kind) and key==eid:continue
            if references(item,nested=group=='scene_records'):
                result.append({'kind':group,'id':key})
    if kind=='character' and eid in (state.get('protagonist_id'),state.get('controlled_actor_id')):result.append({'kind':'start','id':eid})
    if kind=='scene' and eid==state.get('camera',{}).get('scene_id'):result.append({'kind':'camera','id':eid})
    if kind=='fact':
        for cid,fields in state.get(BINDINGS,{}).items():
            if any(eid in refs for refs in fields.values()):
                result.append({'kind':'character','id':cid})
    return result


def remove(state,kind,eid):
    entity(state,kind,eid)
    deps=dependencies(state,kind,eid)
    if deps:raise ValueError('Сначала измени связанные записи: '+', '.join(f"{d['kind']}/{d['id']}" for d in deps))
    state=deepcopy(state)
    if kind in ('character','location'):
        key='characters' if kind=='character' else 'locations'
        removed_index=next(i for i,x in enumerate(state[key]) if x['id']==eid)
        paths=state.get('authoring',{}).get('manual_paths',[])
        remapped=[]
        for path in paths:
            parts=path.split('/')
            if len(parts)>2 and parts[1]==key and parts[2].isdigit():
                index=int(parts[2])
                if index==removed_index:continue
                if index>removed_index:parts[2]=str(index-1)
            elif kind=='character' and path.startswith('/world/characters/'+eid+'/'):continue
            remapped.append('/'.join(parts))
        if paths:
            state['authoring']['manual_paths']=remapped
            if not remapped:state['authoring'].pop('manual_paths')
            if not state['authoring']:state.pop('authoring')
        state[key]=[x for x in state[key] if x['id']!=eid]
        if kind=='character':
            state['world']['characters'].pop(eid,None)
            state.get(BINDINGS,{}).pop(eid,None)
    elif kind in GROUPS and kind!='actor':state['world'][GROUPS[kind]].pop(eid)
    else:raise ValueError('Эту сущность удалять нельзя.')
    return sync(state)


def add(state,kind,values=None):
    if values is not None and not isinstance(values,dict):raise ValueError('Нужны поля создаваемой записи.')
    values=values or {}
    required={'character':'name','location':'name','fact':'text','event':'text','thread':'description','scene':'text'}
    if kind in required and (not isinstance(values.get(required[kind]),str) or not values[required[kind]].strip()):
        raise ValueError('Заполните имя или описание записи перед созданием.')
    if kind=='relationship':
        ids={c['id'] for c in state['characters']}
        source,target=values.get('source_id'),values.get('target_id')
        if source not in ids or target not in ids or source==target:raise ValueError('Выберите двух разных персонажей.')
        if any(r['source_id']==source and r['target_id']==target for r in state['world']['relationships'].values()):
            raise ValueError('Это направленное отношение уже существует. Откройте его для изменения.')
    state=deepcopy(state);eid=kind+'_'+uuid.uuid4().hex[:16]
    actor=state.get('controlled_actor_id');minute=state['world_clock']['minute']
    if kind=='character':
        state['characters'].append({'id':eid,'name':'Новый персонаж '+eid[-4:],'is_player':False,'fields':{key:'' for key in CARD_FIELDS},'aliases':[]})
        state['world']['characters'][eid]={'id':eid,'location':None,'situation':'','goals':[],'short_goal':'','intentions':[],'obligations':[],'emotion':'','minute':minute,'scene_id':None,'last_event_id':None}
    elif kind=='location':state['locations'].append({'id':eid,'name':'Новое место','text':''})
    else:
        templates={
          'relationship':{'source_id':values.get('source_id'),'target_id':values.get('target_id'),'context':'','dimensions':{}},
          'thread':{'id':eid,'description':'Новая линия','state':'','status':'active','character_ids':[],'relevance':0.5,'last_event_id':None},
          'fact':{'id':eid,'text':'Новый факт','secret':False,'story_secret':False,'secret_subject_ids':[],'secret_existence':'hidden','character_ids':[],'evidence':[]},
          'knowledge':{'actor_id':actor,'fact_id':next(iter(state['world']['facts']),''),'status':'unknown','source_event_id':None},
          'scene':{'id':eid,'participants':[],'location':'Не указано','text':'','start_minute':minute,'end_minute':minute,'status':'active','event_ids':[]},
          'event':{'id':eid,'text':'Новое событие','participants':[],'witnesses':[],'minute':minute,'fact_ids':[],'source_sequence':0,'player_observed':False,'scene_id':None}}
        if kind not in templates:raise ValueError('Тип не поддерживается.')
        state['world'][GROUPS[kind]][eid]=templates[kind]
    if kind=='relationship':
        state=sync(state)
        eid=next(key for key,r in state['world']['relationships'].items() if r['source_id']==values['source_id'] and r['target_id']==values['target_id'])
    for field,value in values.items():
        state=patch(state,kind,eid,field,value)
    state=sync(state)
    # Synchronization canonicalizes directed pairs to their Runtime identifier.
    if kind=='relationship':
        eid=next(key for key,r in state['world']['relationships'].items() if r['source_id']==values['source_id'] and r['target_id']==values['target_id'])
    return state,eid


def export_markdown(state, *, readable_text=False):
    """Readable projection plus a versioned, integrity-checked round-trip payload."""
    names={c['id']:c['name'] for c in state['characters']}
    def person(cid):return names.get(cid,cid or 'Неизвестно')
    campaign=state['campaign']
    titles={'setting':'Обстановка','era':'Эпоха','genre':'Жанр','tone':'Тон','description':'Описание','public_description':'Аннотация для игрока','rules':'Правила повествования'}
    lines=['# '+campaign['title']]+[f"## {title}\n{campaign.get(key,'')}" for key,title in titles.items() if campaign.get(key)]
    lines += ['## Начало игры', 'Основной герой: '+person(state.get('protagonist_id')),
              'Управление: '+person(state.get('controlled_actor_id')),label(state['world_clock']['minute'])]
    for c in state['characters']:
        lines+=['## '+c['name']]+[f'### {k}\n{v}' for k,v in c['fields'].items()]
        if c.get('aliases'):lines+=['Другие имена: '+', '.join(c['aliases'])]
        actor=state['world']['characters'][c['id']]
        for key,title in [('location','Место'),('emotion','Эмоциональное состояние'),('goals','Цели'),('intentions','Намерения'),('obligations','Обязательства')]:
            value=actor.get(key)
            if value:lines += ['### '+title,'\n'.join('- '+(v if isinstance(v,str) else v['text']+' ['+v.get('status','active')+']') for v in value) if isinstance(value,list) else str(value)]
    lines+=['## Направленные отношения']
    for r in state['world']['relationships'].values():
        lines += ['### '+person(r['source_id'])+' → '+person(r['target_id']),r.get('context','')]
        lines += ['; '.join(f'{k}: {v}' for k,v in r.get('dimensions',{}).items())]
    lines+=['## Факты и знания']
    for fid,f in state['world']['facts'].items():
        lines += ['### '+('Тайна: ' if f.get('secret') else '')+f['text']]
        for k in state['world']['knowledge'].values():
            if k['fact_id']==fid:lines += ['- '+person(k['actor_id'])+': '+{'known':'знает','suspected':'подозревает','unknown':'не знает','outdated':'устарело','refuted':'опровергнуто','superseded':'заменено'}[k['status']]]
        if f.get('evidence'):lines += ['Основания: '+'; '.join(f['evidence'])]
    for kind,title in [('threads','Сюжетные линии'),('scenes','Сцены'),('events','События'),('scheduled_events','Отложенные события')]:
        lines+=['## '+title]
        for key,item in state['world'][kind].items():
            lines+=['### '+str(item.get('description') or item.get('location') or item.get('text') or key)]
            if item.get('text') and item.get('location'):lines += [item['text']]
            if item.get('state'):lines += [item['state']]
            if item.get('status'):lines += ['Статус: '+item['status']]
            people=item.get('participants',item.get('character_ids',[]))
            if people:lines += ['Участники: '+', '.join(person(cid) for cid in people)]
            for field in ('minute','start_minute','end_minute','due_minute'):
                if type(item.get(field)) is int:lines += [label(item[field])]
    for loc in state['locations']:lines+=['## '+loc['name'],loc['text']]
    body='\n\n'.join(lines)+'\n'
    if readable_text:
        # This intentionally omits the reversible author payload. Keep the legacy
        # MD/TXT importer format untouched for users moving worlds and portraits.
        return re.sub(r'^#{1,3} ', '', body, flags=re.MULTILINE)
    payload=base64.b64encode(json.dumps(state,ensure_ascii=False).encode()).decode()
    return body+f'\n<!-- AI_RPG_STATE_V2 {hashlib.sha256(body.encode()).hexdigest()} {payload} -->\n'


def exported_state(text):
    m=re.search(r'\n<!-- AI_RPG_STATE_V2 ([a-f0-9]{64}) ([A-Za-z0-9+/=]+) -->\s*$',text)
    if not m:return None
    body=text[:m.start()]
    if hashlib.sha256(body.encode()).hexdigest()!=m[1]:raise ValueError('Текст экспорта изменён вне редактора. Импортируй исходный экспорт и измени поля в редакторе мира.')
    try:state=prepare(json.loads(base64.b64decode(m[2],validate=True)))
    except Exception as exc:raise ValueError('Повреждён структурированный экспорт.') from exc
    return state
