"""Read-only interpretation of the actual opening text, with no authority to move the camera."""
import json

from backend.runtime_v3.calendar import current_time
from backend.runtime_v3.context import ContextMessages
from backend.runtime_v3.structured_payload import object_payload


def anchor(state):
    camera = state['camera']
    return dict(location_id=camera['location_id'], present_ids=camera['present_character_ids'],
                observed_ids=camera.get('observed_character_ids', []), controlled_actor_id=camera['controlled_actor_id'],
                pov_actor_id=camera.get('pov_actor_id'), time=current_time(state))


def verify(generate, state, prose):
    expected = anchor(state)
    source = dict(text=prose, canon=expected, locations={k:v['name'] for k,v in state['locations'].items()},
                  characters={k:v.get('display_name') or k for k,v in state['characters'].items()})
    messages = ContextMessages([dict(role='system', content=(
        'Проверь ТОЛЬКО готовый текст открытия. Определи фактическое место камеры и тех, кто физически '
        'действует в этом месте. Упоминание, воспоминание, звонок, прошлое и возможный выбор не означают '
        'присутствия. Люди, видимые в отдалении, не находятся рядом с героем. Верни JSON {location_id:null или ID, present_ids:[ID], time_consistent:true/false, '
        'contradiction:true/false}. Если место не конкретизировано и совместимо, допустим null. '
        'Отметь contradiction при противоречии канону, в том числе по описанию обстановки, '
        'неустановленному физическому участнику, перемещению или действиям за игрока.')),
        dict(role='user', content=json.dumps(source, ensure_ascii=False))], {})
    wire, _ = object_payload(''.join(generate('long_term_arrival_check', messages, 512, .1,
                                               response_format={'type':'json_object'})))
    cast = wire.get('present_ids')
    same_place = 'location_id' in wire and wire['location_id'] in (None, expected['location_id'])
    known_cast = isinstance(cast, list) and all(isinstance(cid, str) and cid in expected['present_ids'] for cid in cast)
    if not same_place or not known_cast or wire.get('time_consistent') is not True or wire.get('contradiction') is not False:
        raise ValueError('Открытие противоречит установленному месту, времени, составу сцены или полномочиям героя.')
