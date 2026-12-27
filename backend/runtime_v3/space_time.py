"""Clock arithmetic shared by foreground, time skips and dated LTA episodes."""
from fractions import Fraction


def space_of(state, location):
    seen = set()
    places = state.get('locations', {})
    if not isinstance(places, dict):
        places = {p['id']: p for p in places}
        if location and location not in places:
            matches = [key for key, place in places.items() if location == place.get('name') or location in place.get('aliases', [])]
            location = matches[0] if len(matches) == 1 else None
    while location in places and location not in seen:
        seen.add(location)
        place = places[location]
        if place.get('space') is not None:
            return location
        location = place.get('parent_id')
    return None


def local_clock(state, location):
    from backend.runtime_v3.calendar import current_time
    space = space_of(state, location)
    if space is None:
        return None
    minute = projected_minute(state, 'spaces', space)
    return dict(space_id=space, rate=state['locations'][space]['space'].get('rate', '1'),
                **current_time(state, int(minute)))


def actor_rate(state, actor):
    override = (actor.get('nature') or {}).get('personal_rate')
    if override is not None:
        return Fraction(override)
    space = space_of(state, actor.get('location_id'))
    return Fraction((state.get('locations', {}).get(space, {}).get('space') or {}).get('rate', '1'))


def projected_minute(state, group, key):
    now = state['meta']['world_time']
    offsets = (state['meta'].get('clocks') or {}).get(group, {})
    return Fraction(now) + Fraction(offsets.get(key, '0'))


def pregnancy_deadline(state, pregnancy):
    from math import ceil
    mother = state['characters'][pregnancy['gestational_actor_id']]
    now = state['meta']['world_time']
    rate = actor_rate(state, mother)
    if pregnancy.get('local_due') is None:
        remaining = pregnancy['due_minute'] - now
    else:
        remaining = Fraction(pregnancy['local_due']) - projected_minute(state,'actors',mother['id'])
    if remaining <= 0:
        return min(now, pregnancy['due_minute'])
    if not rate or (state['meta'].get('clocks') or {}).get('stopped'):
        return None
    return now + ceil(remaining / rate)


def advance(state, target, *, origin=None):
    """Charge the preceding interval at the origin and at its old rate."""
    meta = state['meta']
    elapsed = target - meta['world_time']
    if elapsed < 0:
        raise ValueError('Игровое время не может идти назад.')
    if not elapsed or (meta.get('clocks') or {}).get('stopped'):
        return
    def accrue(group, key, rate):
        if rate == 1:
            return
        if not meta.get('clocks'):
            meta['clocks'] = dict(spaces={}, actors={}, stopped=False)
        offsets = meta['clocks'][group]
        offsets[key] = str(Fraction(offsets.get(key, '0')) + elapsed * (rate - 1))

    before = state if origin is None else origin
    for process in state.get('pregnancies', {}).values():
        actor = before['characters'][process['gestational_actor_id']]
        if process['status'] != 'active':
            continue
        if process.get('local_due') is None and actor_rate(before, actor) != 1:
            offset = projected_minute(state, 'actors', actor['id']) - meta['world_time']
            process['local_due'] = str(process['due_minute'] + offset)
        if process.get('local_due') is not None:
            # Store the actual crossing while its old rate is still available.
            remaining = Fraction(process['local_due']) - projected_minute(state, 'actors', actor['id'])
            rate = actor_rate(before, actor)
            if rate and 0 < remaining <= elapsed * rate:
                from math import ceil
                process['due_minute'] = meta['world_time'] + ceil(remaining / rate)
                event = state.get('scheduled_events', {}).get(process['id'])
                if event:
                    event['due_minute'] = process['due_minute']
    for lid, place in before.get('locations', {}).items():
        if place.get('space') is not None:
            accrue('spaces', lid, Fraction(place['space'].get('rate', '1')))
    for cid, actor in before['characters'].items():
        if actor.get('life_status') != 'dead':
            accrue('actors', cid, actor_rate(before, actor))
    meta['world_time'] = target


def experienced_age(state, actor):
    from backend.runtime_v3.calendar import age_on, current_time, profile_of
    minute = int(projected_minute(state, 'actors', actor['id']))
    if actor.get('life_status') == 'dead':
        if actor.get('death_minute') is not None:
            minute += actor['death_minute'] - state['meta']['world_time']
        elif actor.get('death_date'):
            return age_on(actor.get('birth_date'), actor['death_date'], profile_of(state))
        else:
            return None
    date = current_time(state, minute)['date']
    return age_on(actor.get('birth_date') or (actor.get('nature') or {}).get('created_date'),
                  date, profile_of(state))


def apply_clock_changes(resolver, raw):
    from backend.runtime_v3.life import _proof
    from backend.runtime_v3.models import ClockOffsets, valid_rate
    state = resolver.state
    meta = state['meta']
    for index, item in resolver.records(raw, 'clock_changes'):
        try:
            evidence = item['evidence']
            actor = item.get('actor_id')
            if actor is not None and actor not in state['characters']:
                raise ValueError('Неизвестный участник изменения времени.')
            if actor and actor == resolver.protected_actor_id and not _proof(resolver, item):
                raise ValueError('Выбор героя требует ввода игрока.')
            space = item.get('space_id')
            if space is None:
                if type(item.get('stopped')) is not bool or 'rate' in item:
                    raise ValueError('Для всего мира укажите остановку или возобновление.')
                clocks = meta.get('clocks') or ClockOffsets().model_dump()
                old, new = clocks['stopped'], item['stopped']
                clocks['stopped'] = new
                meta['clocks'] = clocks
            else:
                rules = state['locations'].get(space, {}).get('space')
                if rules is None or 'stopped' in item:
                    raise ValueError('Для пространства укажите установленный коэффициент.')
                old, new = rules['rate'], valid_rate(item['rate'])
                rules['rate'] = new
            resolver.history.state_changes.append(dict(kind='clock_change', entity=space,
                before=old, after=new, actor_id=actor, turn_id=resolver.turn_id,
                minute=meta['world_time'], evidence=evidence))
        except (KeyError, TypeError, ValueError) as exc:
            resolver.warn('clock_changes', index, str(exc), code='clock_change_invalid')


def channel_available(state, sender, recipient, channel):
    source, target = (space_of(state, state['characters'][cid].get('location_id'))
                      for cid in (sender, recipient))
    if source == target:
        return True
    # Only explicit channel rules restrict existing communication.
    for space in (source, target):
        rules = (state['locations'].get(space, {}).get('space') or {}).get('communication')
        if rules is not None and channel not in rules:
            return False
    return True
