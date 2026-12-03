"""Read-only interpretation of the actual opening text, with no authority to move the camera."""
import json

from backend.runtime_v3.calendar import current_time
from backend.runtime_v3.context import ContextMessages
from backend.runtime_v3.structured_payload import object_payload


class ChapterContradiction(ValueError):
    """The verifier returned usable evidence that the scene itself needs revision."""


def anchor(state):
    camera = state['camera']
    return dict(location_id=camera['location_id'], present_ids=camera['present_character_ids'],
                observed_ids=camera.get('observed_character_ids', []), controlled_actor_id=camera['controlled_actor_id'],
                pov_actor_id=camera.get('pov_actor_id'), time=current_time(state))


def verify(generate, state, prose, *, reasoning_reserve=0):
    expected = anchor(state)
    location_id = expected['location_id']
    location = state['locations'].get(location_id)
    cast = dict.fromkeys([*expected['present_ids'], *expected['observed_ids'],
                          expected['controlled_actor_id'], expected['pov_actor_id']])
    source = dict(text=prose, canon=expected,
                  locations={location_id:location['name']} if location else {},
                  characters={cid:state['characters'][cid].get('display_name') or cid
                              for cid in cast if cid in state['characters']})
    if location:
        source['place'] = dict(kind=location.get('kind'), aliases=location.get('aliases', []))
    messages = ContextMessages([dict(role='system', content=(
        'Проверь ТОЛЬКО готовый текст открытия. Определи фактическое место камеры и тех, кто физически '
        'действует в этом месте. Упоминание, воспоминание, звонок, прошлое и возможный выбор не означают '
        'присутствия. Люди, видимые в отдалении, не находятся рядом с героем. Верни JSON {location_id:null или ID, present_ids:[ID], time_consistent:true/false, '
        'contradiction:true/false}. Если место не конкретизировано и совместимо, допустим null. '
        'Справочник ограничен текущей камерой. Если проза устанавливает другое место или физическое '
        'присутствие постороннего человека, поставь contradiction=true даже без его ID. '
        'Отметь contradiction при противоречии канону, в том числе по описанию обстановки, '
        'неустановленному физическому участнику, перемещению или действиям за игрока.')),
        dict(role='user', content=json.dumps(source, ensure_ascii=False))], {})
    wire, _ = object_payload(''.join(generate('long_term_arrival_check', messages, 512 + reasoning_reserve, .1,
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
