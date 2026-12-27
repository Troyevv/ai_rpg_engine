"""Explicit authoring-time completion. Never called by imports or running saves."""
from backend.runtime_v3.birth_identity import dob_metadata
from copy import deepcopy
import hashlib
import json
import re
from backend.runtime_v3.calendar import age_on, date_parts, ordinal, from_ordinal, current_time
from backend.runtime_v3.models import Calendar, CalendarProfile
from pydantic import ValidationError

VERSION = 2
WEEK = ('понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье')


def age_reference_date(actor, clock):
    """Age in a pre-game card is measured at death when life has ended."""
    world = {'meta': {'world_time': clock['minute'], 'calendar': clock.get('calendar')}}
    if actor.get('life_status') == 'dead':
        if actor.get('death_date') or actor.get('death_minute') is None:
            return actor.get('death_date')
        return current_time(world, actor['death_minute'])['date']
    return current_time(world)['date']


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


START_LABEL = re.compile(r'(?:^|[.!?\n])\s*(?:сейчас|начало игры|игра начинается|now)\b[ \t]*[:—-]?[ \t]*', re.I)
START_SEPARATOR = re.compile(r'[ \t,]+')
START_FIELD = re.compile(
    r'(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4})\b'
    r'|(?:в[ \t]+)?(?P<time>\d{1,2}:\d{2})\b'
    r'|(?P<weekday>' + '|'.join(WEEK) + r')\b'
    r'|(?P<year>\d{4})[ \t]*(?:году?\b|г\.)', re.I)


def idea_start(text):
    """Read adjacent clock fields only. Leave interpretation of prose to the author."""
    values = []
    for label in START_LABEL.finditer(text):
        pos = label.end()
        result = {}
        while field := START_FIELD.match(text, pos):
            key = field.lastgroup
            if key in result or (key in ('year','date') and ('date' in result or 'year' in result)):
                return {}
            raw = field[key]
            if key == 'date' and '.' in raw:
                day, month, year = map(int, raw.split('.'))
                raw = f'{year:04d}-{month:02d}-{day:02d}'
            elif key == 'time':
                raw = raw.zfill(5)
            elif key == 'weekday':
                raw = WEEK.index(raw.lower())
            elif key == 'year':
                raw = int(raw)
            result[key] = raw
            separator = START_SEPARATOR.match(text, field.end())
            if not separator: break
            pos = separator.end()
        if result: values.append(result)
    # Conflicting explicit start clauses require semantic interpretation.
    if values:return values[0] if all(v == values[0] for v in values) else {}
    year=re.fullmatch(r'\s*(\d{4})\s+год\.?\s*',text,re.I)
    return {'year':int(year[1])} if year else {}


def synchronize(state, old_minute, minute, calendar):
    state['world_clock'].update(minute=minute, calendar=calendar)
    scene = state['world'].get('scenes', {}).get(state.get('camera', {}).get('scene_id'), {})
    for key in ('start_minute', 'end_minute'):
        if scene.get(key) == old_minute: scene[key] = minute
    for actor in state['world'].get('characters', {}).values():
        if actor.get('minute') == old_minute: actor['minute'] = minute
    from backend.services.draft_world import sync
    return sync(state)


def complete(state, author_text='', seed=None):
    """Generate once; preserve manual edits and recheck only dependent auto DOB."""
    state = deepcopy(state)
    if not isinstance(state.get('world_clock'),dict) or type(state['world_clock'].get('minute')) is not int: return state
    if not isinstance(state.get('world'),dict) or not isinstance(state['world'].get('characters'),dict) or not isinstance(state.get('characters'),list): return state
    from backend.services.world_creation_settings import CalendarStart
    settings = CalendarStart.model_validate(state.get('creation_settings', {}).get('calendar_start') or {})
    meta = state.setdefault('authoring', {}).setdefault('calendar_completion', {})
    meta.setdefault('seed', seed or signature([author_text, state.get('campaign', {})]))
    old = state['world_clock']['minute']
    configured = deepcopy(state['world_clock'].get('calendar') or {})
    previous = meta.get('resolved')
    notices = []
    if previous:
        # Only manual_edit may update this server-owned resolution.
        old = previous['minute']
        configured = deepcopy(previous['calendar'])
        try:cal = Calendar.model_validate(configured).model_dump()
        except ValidationError as exc:
            from backend.services.draft_initial import DraftErrors,error
            raise DraftErrors([error('/world_clock/calendar'+('/'+'/'.join(map(str,e['loc'])) if e['loc'] else ''),e['msg'],e['type']) for e in exc.errors(include_input=False)]) from exc
        now = current_time({'meta': {'world_time': old, 'calendar': cal}})
        cal.update(start_minute=old, start_date=now['date'], start_weekday=now['weekday'])
        minute = old
        sources = previous['sources']
    else:
        idea = idea_start(author_text)
        profile = configured.get('profile') or {}
        if settings.mode == 'gregorian':
            if profile.get('system','gregorian')!='gregorian' and (len(profile.get('month_names',[])) not in (0,12) or len(profile.get('weekday_names',[])) not in (0,7)):
                from backend.services.draft_initial import DraftErrors,error
                raise DraftErrors([error('/world_clock/calendar/profile','Пользовательский календарь несовместим с Gregorian; выберите его явно или исправьте профиль.','calendar_profile')])
            profile=dict(profile,system='gregorian')
        elif settings.mode == 'custom': profile = settings.profile.model_dump()
        if profile.get('system','gregorian')=='gregorian':profile=dict(profile,month_lengths=[])
        try:profile = CalendarProfile.model_validate(profile).model_dump()
        except ValidationError as exc:
            from backend.services.draft_initial import DraftErrors,error
            raise DraftErrors([error('/world_clock/calendar/profile/'+ '/'.join(map(str,e['loc'])),e['msg'],e['type']) for e in exc.errors(include_input=False)]) from exc
        sources = {'calendar': 'settings' if settings.mode != 'auto' else 'generated'}
        resolved = {}
        for field, explicit, fallback in (
            ('date', settings.date, configured.get('start_date')),
            ('time', settings.time, f'{old%1440//60:02d}:{old%60:02d}'),
            ('weekday', settings.weekday, configured.get('start_weekday', old//1440%len(profile['weekday_names'] or WEEK))),
        ):
            resolved[field] = explicit if explicit is not None else idea.get(field, fallback)
            sources[field] = 'settings' if explicit is not None else 'idea' if field in idea else 'generated'
            if explicit is not None and field in idea and explicit != idea[field]:
                notices.append(f'{field}: применена настройка {explicit}; в идее указано {idea[field]}.')
        if 'year' in idea:
            meta['known_year'] = idea['year']
            if settings.date is None and (not resolved['date'] or int(resolved['date'][:4]) != idea['year']):
                resolved['date'] = None
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', resolved['time']):
            raise ValueError('/creation_settings/calendar_start/time: время должно быть HH:MM (00:00–23:59).')
        hour, minute_of_hour = map(int, resolved['time'].split(':'))
        minute = old//1440*1440 + hour*60 + minute_of_hour
        if resolved['date'] and profile['system']=='gregorian':
            try:
                from datetime import date
                resolved['weekday']=date.fromisoformat(resolved['date']).weekday()
            except ValueError:
                from backend.services.draft_initial import DraftErrors,error
                raise DraftErrors([error('/world_clock/calendar/start_date','Дата отсутствует в григорианском календаре.','calendar_date')])
        try:
            cal = Calendar(start_minute=minute, start_date=resolved['date'], start_weekday=resolved['weekday'], profile=profile).model_dump()
        except ValidationError as exc:
            from backend.services.draft_initial import DraftErrors,error
            raise DraftErrors([error('/world_clock/calendar'+('/'+'/'.join(map(str,e['loc'])) if e['loc'] else ''),e['msg'],e['type']) for e in exc.errors(include_input=False)]) from exc
        if resolved['date'] and profile['system'] == 'gregorian' and idea.get('weekday') is not None and idea['weekday'] != cal['start_weekday']:
            notices.append('День недели вычислен по дате; указанный в идее день недели не совпадает.')
    meta.setdefault('version', 1 if previous else VERSION)
    meta['resolved']=dict(minute=minute, calendar=deepcopy(cal), sources=sources)
    if notices: meta['notices'] = notices
    synchronize(state, old, minute, cal)
    fill_birth_dates(state)
    if settings.presets is not None and not state['authoring'].get('calendar_presets'):
        from backend.services.calendar_presets import apply, CoverageError
        try:state=apply(state,settings.presets.model_dump())
        except CoverageError as exc:meta.setdefault('notices',[]).append(str(exc))
    return state


def _legacy_twin_pairs(state):
    """Reproduce date completion for drafts saved before explicit grouping."""
    actors=state['world']['characters']
    biographies={c['id']:str(c.get('fields',{}).get('Биография','')) for c in state['characters']}
    for r in state['world'].get('objective_relations',{}).values():
        if not isinstance(r,dict) or not isinstance(r.get('context',''),str):continue
        a,b=r.get('source_id'),r.get('target_id');context=r.get('context','')
        if (r.get('kind')=='sibling' and a in actors and b in actors
            and re.search(r'\b(?:близнец\w*|двойня\w*|twins?)\b',context,re.I)
            and not re.search(r'не близне|not twins|возможно|предполож|maybe|possibly',context,re.I)
            and not re.search(r'полноч|разн\w* (?:дни|дат)|midnight|different dates',context+' '+biographies.get(a,'')+' '+biographies.get(b,''),re.I)):
            yield a,b


def fill_birth_dates(state):
    meta=state['authoring']['calendar_completion']
    profile=state['world_clock']['calendar']['profile']
    references={}
    records=meta.setdefault('birth_dates',{})
    actors=state['world']['characters']
    parents={cid:cid for cid in actors}
    def root(cid):
        while parents[cid]!=cid:cid=parents[cid]
        return cid
    def union(a,b):
        parents[root(b)]=root(a)
    explicit_groups={}
    for cid,a in actors.items():
        group=dob_metadata(a).get('twin_group')
        if group:
            if group in explicit_groups:union(explicit_groups[group],cid)
            else:explicit_groups[group]=cid
    if meta.get('version',1) == 1:
        for a,b in _legacy_twin_pairs(state):union(a,b)
    ages={}
    for card in state['characters']:
        m=re.fullmatch(r'(\d{1,4})(?:\s+(?:лет|год|года))?',str(card.get('fields',{}).get('Возраст','')).strip())
        from backend.runtime_v3.nature import human_development
        if m and human_development(state['world']['characters'].get(card['id'], {})):ages[card['id']]=int(m[1])
    groups={}
    for cid in actors:groups.setdefault(root(cid),[]).append(cid)
    def options(age, reference):
        y,_,_=date_parts(reference,profile)
        values=set()
        for year in (y-age-1,y-age):
            if not 1<=year<=9999:continue
            first=ordinal(f'{year:04d}-01-01',profile)
            last=ordinal(f'{year+1:04d}-01-01',profile)-1 if year<9999 else (9999*sum(profile['month_lengths']) if profile['system']=='custom' else ordinal('9999-12-31',profile))
            for n in range(first,last+1):
                d=from_ordinal(n,profile)
                if age_on(d,reference,profile)==age:values.add(d)
        return values
    for members in groups.values():
        writable=[];established=set();candidates=None
        for cid in members:
            actor=actors[cid];prior=records.get(cid,{})
            birth=actor.get('birth_date');source=dob_metadata(actor).get('source')
            automatic=prior.get('source')=='automatic' and prior.get('value')==birth
            if birth and not automatic:established.add(birth)
            if cid not in ages or prior.get('source')=='manual' or source in ('manual','unknown') or birth and not automatic:continue
            try:
                reference=age_reference_date(actor,state['world_clock'])
                if not reference:continue
                permitted=options(ages[cid],reference)
            except (TypeError, ValueError):
                # The draft review reports invalid calendar inputs at their source.
                continue
            references[cid]=reference
            writable.append(cid)
            candidates=permitted if candidates is None else candidates & permitted
        if not writable:continue
        if established:candidates=(candidates & established) if len(established)==1 else set()
        if not candidates:
            for cid in writable:
                records.setdefault(cid,{}).update(notice='Совместимые даты рождения не определены; авторские даты сохранены.')
            continue
        # Preserve a valid previous automatic choice; resolve inconsistent automatic
        # twins together before review rather than asking the LLM to patch protected dates.
        existing={actors[cid].get('birth_date') for cid in writable}
        chosen=next(iter(existing)) if len(existing)==1 and existing<=candidates else sorted(candidates)[int(signature([meta['seed'],sorted(members)]),16)%len(candidates)]
        for cid in writable:
            actors[cid]['birth_date']=chosen
            records[cid]=dict(source='automatic',value=chosen,input_signature=signature([ages[cid],references[cid],profile]))
            actors[cid]['birth_date_provenance']=dict(dob_metadata(actors[cid]),source='authoring_automatic',input_signature=records[cid]['input_signature'])


def manual_edit(state, path, old_minute=None):
    paths=state.setdefault('authoring',{}).setdefault('manual_paths',[])
    if path and path not in paths:paths.append(path)
    if path=='/world/communication' or path.startswith('/world/communication/'):
        from backend.services.communication_profile import edit_profile
        state=edit_profile(state,state['world']['communication'])
    meta = state.get('authoring', {}).get('calendar_completion')
    if path.startswith('/world/characters/') and path.endswith('/birth_date'):
        cid = path.split('/')[3].replace('~1','/').replace('~0','~')
        if meta: meta.setdefault('birth_dates', {})[cid] = dict(source='manual', value=state['world']['characters'][cid].get('birth_date'))
        state['world']['characters'][cid]['birth_date_provenance'] = dict(dob_metadata(state['world']['characters'][cid]),source='manual')
    if not meta: return state
    if path.startswith('/world_clock'):
        meta['resolved']['minute']=state['world_clock']['minute']
        meta['resolved']['calendar']=deepcopy(state['world_clock']['calendar'])
        meta['resolved']['sources'] = {'calendar':'manual','date':'manual','time':'manual','weekday':'manual'}
        if old_minute is not None:
            synchronize(state, old_minute, state['world_clock']['minute'], state['world_clock']['calendar'])
    return complete(state)


def review_birth_date(base, path, basis):
    """Resolve cited birthday evidence on the frozen candidate, for author confirmation."""
    state = base['state']
    parts = path.split('/')
    if len(parts) != 5 or parts[1:3] != ['world', 'characters'] or parts[-1] != 'birth_date':
        raise ValueError('Основание календаря допустимо только для даты рождения.')
    cid = parts[3].replace('~1', '/').replace('~0', '~')
    actor = state['world']['characters'].get(cid, {})
    card = next(c for c in state['characters'] if c['id'] == cid)
    age_match = re.fullmatch(r'(\d{1,4})(?:\s+(?:лет|год|года))?', str(card['fields'].get('Возраст','')).strip())
    if not age_match:
        raise ValueError('В прежнем предложении отсутствует точная дата; укажите её в предпросмотре.')
    calendar = state['world_clock'].get('calendar') or {}
    today = age_reference_date(actor, state['world_clock'])
    if not today:
        raise ValueError('Для вычисления даты рождения нужна установленная дата начала.')
    profile = calendar.get('profile') or {}
    year, current_month, current_day = date_parts(today, profile)
    if basis['kind'] == 'birthday_at_start':
        month, day = current_month, current_day
    else:
        month, day = basis['month'], basis['day']
    age = int(age_match[1])
    birth_year = year - age - int((current_month, current_day) < (month, day))
    value = f'{birth_year:04d}-{month:02d}-{day:02d}'
    date_parts(value, profile)
    if age_on(value, today, profile) != age:
        raise ValueError('Календарь не подтверждает возраст на указанную дату.')
    return dict(source='explicit', value=value, basis=basis)
