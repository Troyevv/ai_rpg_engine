"""Local provider for a two-period relationship and residence scenario."""
import json

from backend.runtime_v3.models import Character, Residence, Location, Fact, Knowledge

WISH = 'Илья с Соней начинают встречаться. Соня за это время переехала к Илье и живёт с ним и Мёрф.'
SCENE = 'Мёрф придерживает дверь кухни. Соня вешает рядом с ключами Ильи свой ключ и зовёт его завтракать.'


def household(snapshot):
    world = snapshot['world_state']
    world['locations']['flat'] = Location(id='flat', name='Квартира Ильи и Мёрф').model_dump()
    for cid, name in [('ilya','Илья'), ('sonya','Соня'), ('murph','Мёрф')]:
        world['characters'][cid] = Character(id=cid, display_name=name, life_status='alive', location_id='flat',
            birth_date='1990-01-01', developmental_stage='adult').model_dump()
        snapshot['character_cards'].append(dict(id=cid, name=name, fields={}))
        if cid != 'sonya':
            fid = f'home-{cid}'
            world['facts'][fid] = Fact(id=fid, text=f'{name} живёт в квартире на набережной.', character_ids=[cid]).model_dump()
            world['knowledge']['ilya:'+fid] = Knowledge(actor_id='ilya', fact_id=fid).model_dump()
            world['residences'][cid] = Residence(id=cid, actor_id=cid, location_id='flat', fact_id=fid).model_dump()
    world['camera'].update(controlled_actor_id='ilya', pov_actor_id='ilya', mode='actor', location_id='flat',
                          present_character_ids=['ilya','sonya','murph'], situation='Соня пришла в гости.')
    snapshot['campaign']['protagonist_id'] = 'ilya'
    return snapshot


def reply(stage, messages):
    if stage == 'long_term_arrival_check':
        text = json.loads(messages[-1]['content'])['text']
        assert text == SCENE
        return json.dumps(dict(location_id='flat',present_ids=['sonya','murph'],time_consistent=True,contradiction=False))
    source = legacy_reply(stage, messages)
    direction = next(m['content'] for m in messages if m['content'].startswith('Текущий ввод'))
    if stage == 'long_term_narrative' and 'Рабочая память ведущего' in direction:
        return json.dumps(dict(plan=[dict(line='Общее будущее', possibility='Обсудить совместное жильё')],
                               episodes=[dict(day=0, actor_ids=['sonya','ilya'], text=source)]),ensure_ascii=False)
    if stage in ('long_term_extraction','long_term_repair') and 'пронумерованного эпизода' in direction:
        delta = json.loads(source)
        if delta.get('social_relation_changes'):
            delta['hero_agency']['choice'] = 'significant'
        return json.dumps(dict(coverage='interval',episodes=[dict(episode=1,delta=delta)]),ensure_ascii=False)
    return source


def legacy_reply(stage, messages):
    current = json.loads(next(m['content'].split('\n',1)[1] for m in messages if m['content'].startswith('Текущий ввод\n')))
    if stage == 'long_term_arrival':
        changes = current['chapter_opening']['confirmed_period_changes']
        assert len(changes) == 4, changes
        return json.dumps(dict(scene=SCENE, chapter_title='Второй ключ', actions=[dict(text=t,speech=None) for t in (
            'Подойти к столу','Открыть окно','Достать чашки','Осмотреть ключ','Сесть рядом','Погладить Мёрф')]), ensure_ascii=False)
    direction = current['player_input']
    first = '"wish_id": "w1"' in direction
    second = '"wish_id": "w2"' in direction
    if stage == 'long_term_narrative':
        return ('Соня отвечает Илье: «Да, давай встречаться». Они договариваются обсудить переезд позже.' if first
                else 'Соня перевезла вещи и теперь постоянно живёт в квартире Ильи и Мёрф.' if second
                else 'День прошёл спокойно.')
    assessment = dict(domains=[],choice='routine',conflicts_with_limits=False)
    relation = dict(kind='relation', actor='ilya', target='sonya', value='partner')
    home = dict(kind='household',actor='sonya',target='flat',co_residents=['ilya','murph'])
    if first:
        return json.dumps(dict(hero_agency=dict(assessment, domains=['relationships'], choice='irreversible', assent_steps=['yes']),
            scene_steps=[dict(id='yes',kind='interaction',actor_id='sonya',target_ids=['ilya'],outcome='completed',text='Соня согласилась встречаться с Ильёй.')],
            social_relation_changes=[dict(kind='partner',source_id='ilya',target_id='sonya',perceived_by=['ilya','sonya'])],
            wish_outcomes=[dict(wish_id='w1', status='fulfilled', evidence=[relation]),
                           dict(wish_id='w2', status='fulfilled', evidence=[home])]), ensure_ascii=False)
    if second:
        return json.dumps(dict(hero_agency=assessment,
            residence_changes=[dict(actor_ids=['sonya'],location_id='flat',perceived_by=['ilya','sonya','murph'])],
            wish_outcomes=[dict(wish_id='w2', status='fulfilled', evidence=[home])]), ensure_ascii=False)
    return json.dumps(dict(hero_agency=assessment))
