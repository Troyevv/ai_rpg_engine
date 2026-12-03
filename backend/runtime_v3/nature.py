"""Canonical character nature, contextual names and observable forms."""
from copy import deepcopy


def automatic_portrait(actor):
    return (actor.get('nature') or {}).get('kind') != 'nonhuman'


def human_development(actor):
    nature = actor.get('nature')
    return nature is None or nature.get('development') == 'human'


def known(state, cid, observer, fact_id):
    if not fact_id:
        return True
    return any(row.get('actor_id') == observer and row.get('fact_id') == fact_id
               and row.get('status') == 'known' for row in state.get('knowledge', {}).values())


def identity_for(state, cid, observer):
    from backend.runtime_v3.space_time import space_of
    actor = state['characters'][cid]
    location = state['characters'].get(observer, {}).get('location_id') or state['characters'].get(observer, {}).get('location')
    space = space_of(state, location)
    form = (actor.get('manifestation') or {}).get('form_id')
    choices = [row for row in actor.get('public_identities', {}).values()
               if known(state, cid, observer, row.get('fact_id'))
               and row.get('space_id') in (None, space) and row.get('form_id') in (None, form)]
    if choices:
        return max(choices, key=lambda row: (bool(row.get('space_id')), bool(row.get('form_id'))))
    return None


def projected_actor(state, actor, observer):
    """Strip canonical links before exposing actor data to a particular observer."""
    cid = actor['id']
    canonical = state['characters'][cid]
    result = dict(actor)
    if nature := result.get('nature'):
        if known(state, cid, observer, nature.get('fact_id')):
            result['nature'] = {k: v for k, v in nature.items() if k != 'fact_id'}
        else:
            result.pop('nature')
            for field in ('birth_date', 'birth_provenance', 'birth_date_provenance', 'age'):
                result.pop(field, None)
    for field in ('true_name_fact_id', 'public_identities', 'forms'):
        result.pop(field, None)
    if canonical.get('public_identities') or canonical.get('true_name_fact_id'):
        if known(state,cid,observer,canonical.get('true_name_fact_id')) and canonical.get('display_name'):
            result['known_names'] = [canonical['display_name']]

        from backend.runtime_v3.kinship import visible_name
        result['display_name'] = visible_name(state, cid, observer, '')
        row = identity_for(state, cid, observer)
        if row or not known(state, cid, observer, canonical.get('true_name_fact_id')):
            result.pop('name_history', None)
            result['identity_components'] = deepcopy((row or {}).get('identity_components', {}))
    manifestation = result.pop('manifestation', None)
    if manifestation:
        form = canonical.get('forms', {}).get(manifestation.get('form_id'), {})
        if known(state, cid, observer, form.get('fact_id')):
            result['manifestation'] = {k:v for k,v in manifestation.items() if k != 'form_id'}
            result['manifestation'].update({k:v for k,v in form.items() if k != 'fact_id'})
    return result


def project_card(state, card, observer):
    actor = state['characters'][card['id']]
    if not (actor.get('public_identities') or actor.get('true_name_fact_id')):
        return card
    from backend.runtime_v3.kinship import visible_name
    card = dict(card, name=visible_name(state, card['id'], observer, card['name']), aliases=[])
    row = identity_for(state, card['id'], observer)
    if row and known(state, card['id'], observer, actor.get('true_name_fact_id')) and actor.get('display_name') != card['name'] and actor.get('display_name'):
        card['aliases'] = [actor['display_name']]
    if not known(state, card['id'], observer, actor.get('true_name_fact_id')):
        card['fields'] = {}
        if row and row.get('legend'):
            card['fields']['Биография'] = row['legend']
    return card


def displayed_age(state, actor, observer):
    from backend.runtime_v3.space_time import experienced_age
    projected = projected_actor(state, actor, observer)
    return (projected.get('manifestation') or {}).get('apparent_age') or experienced_age(state, projected)


def validate_links(state, cid, actor):
    from backend.runtime_v3.calendar import date_parts, profile_of
    nature = actor.get('nature') or {}
    places = state.get('locations', {})
    forms = actor.get('forms', {})
    def check(key, records, label):
        if key is not None and key not in records:
            raise ValueError(f'Неизвестная ссылка: {label}.')
    check(nature.get('origin_actor_id'), state['characters'], 'личность происхождения')
    if nature.get('origin_actor_id') == cid:
        raise ValueError('Для продолжения личности используйте текущий ID без ссылки на другую личность.')
    check(nature.get('creator_id'), state['characters'], 'создатель')
    check((actor.get('manifestation') or {}).get('form_id'), forms, 'текущий облик')
    if nature.get('created_date'):
        date_parts(nature['created_date'], profile_of(state))
    def space(key):
        if key is not None and not (key in places and places[key].get('space') is not None):
            raise ValueError('Неизвестное пространство.')
    space(nature.get('native_space_id'))
    check(nature.get('fact_id'), state['facts'], 'природа')
    check(actor.get('true_name_fact_id'), state['facts'], 'истинное имя')
    for row in actor.get('public_identities', {}).values():
        check(row.get('fact_id'), state['facts'], 'публичное имя')
        check(row.get('form_id'), forms, 'облик имени')
        space(row.get('space_id'))
    for form in forms.values():
        check(form.get('fact_id'), state['facts'], 'облик')
    for image in actor.get('portraits', []):
        check(image.get('form_id'), forms, 'облик изображения')


def apply_profile(actor, item):
    # Partial assertions preserve previously established components and other forms.
    if 'nature' in item:
        prior = actor.get('nature') or {}
        patch = item['nature']
        if not isinstance(patch, dict):
            raise ValueError('Для природы нужен профиль.')
        if prior.get('kind') not in (None, 'unknown', patch.get('kind', prior.get('kind'))) and not item.get('nature_transformed'):
            raise ValueError('Изменение установленной природы требует состоявшегося превращения.')
        next_nature = {'kind':'unknown', 'source':item.get('evidence') or 'Extraction', **prior, **patch}
        for key in ('abilities', 'needs'):
            if key in patch:
                next_nature[key] = {**prior.get(key, {}), **patch[key]}
        actor['nature'] = next_nature
    for key in ('public_identities', 'forms'):
        if key in item:
            actor[key] = {**actor.get(key, {}), **item[key]}
    for key in ('true_name_fact_id', 'manifestation'):
        if key in item:
            actor[key] = item[key]


def identity_facts(state, actor_ids=None):
    result = set()
    actors = state['characters']
    for cid in actors if actor_ids is None else actor_ids:
        actor = actors[cid]
        result.add(actor.get('true_name_fact_id'))
        result.add((actor.get('nature') or {}).get('fact_id'))
        for collection in ('forms', 'public_identities'):
            result.update(row.get('fact_id') for row in actor.get(collection, {}).values())
    return result - {None}
