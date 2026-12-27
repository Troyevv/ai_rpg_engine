"""Read-only interpretation of the actual opening text, with no authority to move the camera."""
import json

from backend.runtime_v3.calendar import current_time
from backend.runtime_v3.context import ContextMessages
from backend.runtime_v3.structured_payload import object_payload


class ChapterContradiction(ValueError):
    """The verifier returned usable evidence that the scene itself needs revision."""


def anchor(state):
    camera = state['camera']
    from backend.runtime_v3.space_time import local_clock
    source = dict(location_id=camera['location_id'], present_ids=camera['present_character_ids'],
                observed_ids=camera.get('observed_character_ids', []), controlled_actor_id=camera['controlled_actor_id'],
                pov_actor_id=camera.get('pov_actor_id'), time=current_time(state))
    if clock := local_clock(state, camera['location_id']):
        source['local_time'] = clock
    if (state['meta'].get('clocks') or {}).get('stopped'):
        source['global_time_stopped'] = True
    return source


def verify(generate, state, prose, *, output_limit=512):
    expected = anchor(state)
    location_id = expected['location_id']
    location = state['locations'].get(location_id)
    cast = dict.fromkeys([*expected['present_ids'], *expected['observed_ids'],
                          expected['controlled_actor_id'], expected['pov_actor_id']])
    from backend.runtime_v3.kinship import visible_name
    observer = expected['pov_actor_id'] or expected['controlled_actor_id']
    source = dict(text=prose, canon=expected,
                  locations={location_id:location['name']} if location else {},
                  characters={cid:visible_name(state, cid, observer, cid)
                              for cid in cast if cid in state['characters']})
    if location:
        source['place'] = dict(kind=location.get('kind'), aliases=location.get('aliases', []))
    messages = ContextMessages([dict(role='system', content=(
        'Проверь начальный момент готового текста открытия. Определи место камеры и тех, кто уже '
        'был там в начале. Если по ходу сцены NPC приходит или уходит, это новое событие, '
        'его не включай в исходный состав как новичка и не считай противоречием. '
        'Упоминание, воспоминание, звонок, прошлое и возможный выбор не означают '
        'присутствия. Люди, видимые в отдалении, не находятся рядом с героем. Верни JSON {location_id:null или ID, present_ids:[ID], time_consistent:true/false, '
        'contradiction:true/false}. Если место не конкретизировано и совместимо, допустим null. '
        'Справочник ограничен текущей камерой. Если проза устанавливает другое место или физическое '
        'присутствие постороннего человека уже на старте, поставь contradiction=true даже без его ID. '
        'Место внутри указанного города совместимо с городом. Деталь обстановки, поза и взгляд '
        'сами по себе не являются выбором игрока. Отметь contradiction при несовместимых месте '
        'или времени либо решениях за игрока. Если contradiction=true, укажи в reason конкретное расхождение.')),
        dict(role='user', content=json.dumps(source, ensure_ascii=False))], {})
    wire, _ = object_payload(''.join(generate('long_term_arrival_check', messages, output_limit, .1,
                                               response_format={'type':'json_object'})))
    cast = wire.get('present_ids')
    same_place = 'location_id' in wire and wire['location_id'] in (None, expected['location_id'])
    known_cast = isinstance(cast, list) and all(isinstance(cid, str) and cid in expected['present_ids'] for cid in cast)
    if ('location_id' not in wire or not isinstance(wire['location_id'], (str, type(None))) or
            not isinstance(cast, list) or not all(isinstance(cid, str) for cid in cast) or
            type(wire.get('time_consistent')) is not bool or type(wire.get('contradiction')) is not bool):
        raise ValueError('Неверная структура проверки открытия главы.')
    if not same_place or not known_cast or wire.get('time_consistent') is not True or wire.get('contradiction') is not False:
        raise ChapterContradiction('Открытие противоречит установленному месту, времени, составу сцены или полномочиям героя.')
