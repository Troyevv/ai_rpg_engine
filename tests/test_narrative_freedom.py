"""New authoring and scene prompts, with the original recorded contracts intact."""
from copy import deepcopy
import json

import pytest

from backend.runtime_v3.context import build_context
from backend.runtime_v3.migration import migrate_v2
from backend.runtime_v3.models import Thread
from backend.runtime_v3.space_time import experienced_age
from backend.runtime_v3.time_skip import parse_skip, plan_skip
from backend.services import draft_creative, draft_initial
from backend.services.draft_calendar import complete, idea_start
from backend.services.draft_generation import messages_for
from test_initial_draft_v4 import rich
from test_narrative_choices import initial

pytestmark = pytest.mark.extraction_current


def block(messages, name):
    content = next(m['content'] for m in messages if m['content'].startswith(name+'\n'))
    return json.loads(content.split('\n', 1)[1])


def test_past_and_future_dates_are_not_world_start_fields():
    idea = 'Сейчас он вспоминает аварию 2001-10-19. Поезд уедет в 17:00.'
    assert idea_start(idea) == {}
    assert idea_start('Игра начинается на вокзале. Завтра в 15:00 встреча.') == {}
    assert idea_start('Сейчас пятница. Встреча в 15:00.') == {'weekday':4}
    assert idea_start('Начало игры: 23.10.2026, 9:05, пятница.') == dict(date='2026-10-23',time='09:05',weekday=4)
    assert idea_start('Сейчас 13:00. Сейчас 15:00.') == {}
    assert idea_start('1999 год. Тогда он родился. Сейчас он ждёт поезд.') == {}
    assert idea_start('1999 год.') == {'year':1999}
    assert complete(rich(), idea)['world_clock'] == complete(rich())['world_clock']


@pytest.mark.parametrize('field', ['death_date', 'death_minute', None])
def test_deceased_age_survives_generation_and_runtime_handoff(field):
    state = rich()
    card = state['characters'][-1]
    card['fields']['Возраст'] = '30 лет'
    cid = card['id']
    actor = state['world']['characters'][cid]
    actor.update(life_status='dead', birth_date=None)
    if field:
        actor[field] = '2000-01-01' if field == 'death_date' else 0
    reviewed, report = draft_initial.inspect_candidate(complete(state, seed='test'))
    assert not report['errors']
    world = migrate_v2(reviewed).snapshot['world_state']
    person = world['characters'][cid]
    world['meta']['world_time'] += 366*1440
    if field:
        assert person[field] == actor[field]
        assert experienced_age(world, person) == 30
    else:
        assert person.get('birth_date') is None
        person['birth_date'] = '1969-05-01'
        assert experienced_age(world, person) is None


def test_initial_observation_has_no_implicit_player():
    props = draft_initial.prompt_schema()['properties']
    for key in ('controlled_actor_id','protagonist_id'):
        assert 'null' in props[key]['type']
    assert {'pov_actor_id','subject_id'} <= props['camera']['properties'].keys()
    assert 'is_player' not in props['characters']['items']['required']
    state = rich()
    state.update(controlled_actor_id=None, protagonist_id=None)
    for card in state['characters']:
        card.pop('is_player',None)
    subject, pov = [c['id'] for c in state['characters'][:2]]
    state['camera'].update(mode='observer', subject_id=subject, pov_actor_id=pov)
    reviewed, report = draft_initial.inspect_candidate(state)
    assert not report['errors']
    assert not any(c['is_player'] for c in reviewed['characters'])
    camera = migrate_v2(reviewed).snapshot['world_state']['camera']
    assert camera['controlled_actor_id'] is None
    assert camera['subject_id'] == subject and camera['pov_actor_id'] == pov


@pytest.mark.parametrize('preset,counts', [('small',(3,5)),('large',(10,25)),('custom',(2,0))])
def test_both_world_passes_receive_the_same_cast_guidance(preset, counts):
    settings = dict(cast_preset=preset, core_npcs=2, secondary_npcs=0)
    config = dict(_draft_task='world', _draft_source='Станция', _creation_settings=settings,
                  _prompts={'draft_world_prompt.md':{'content':'Авторские инструкции'}})
    first = messages_for(None, dict(workspace_id=1), config)
    assert first[0]['content'].startswith('Авторские инструкции')
    assert '"twin_group"' in first[0]['content'] and '"birth_date_unknown"' in first[0]['content']
    primary = json.loads(next(line for line in first[1]['content'].splitlines()
                               if line.startswith('Настройки мира')).split(': ',1)[1])
    from backend.services.world_creation_settings import CreationSettings
    state = dict(rich(), creation_settings=CreationSettings(**settings).model_dump(exclude_none=True))
    before = deepcopy(state)
    second = json.loads(draft_creative.messages(state,'Станция')[1]['content'])
    assert state == before
    assert second['candidate']['creation_settings'] == primary
    assert (primary['core_npcs'],primary['secondary_npcs']) == counts
    assert 'narrative_pacing' not in primary


def test_creative_gaps_respect_nature_and_manual_card_paths():
    state = rich()
    card = state['characters'][-1]
    cid = card['id']
    state['world']['characters'][cid]['nature'] = dict(kind='nonhuman',development='inapplicable')
    card['fields'].update(Возраст='неизвестно', Внешность='—', Роль='—', Статус='—')
    state['authoring'] = dict(manual_paths=[f'/characters/{cid}/fields/Роль'])
    fields = next(row['fields'] for row in draft_creative.npc_gaps(state) if row['id']==cid)
    assert 'Статус' in fields and not {'Возраст','Внешность','Роль'}.intersection(fields)


def test_twin_dates_follow_authored_group_not_a_word_in_the_relationship():
    from backend.services.draft_intake import birth_hints
    state = rich()
    a,b,c = [card['id'] for card in state['characters'][:3]]
    actors = state['world']['characters']
    for card,age in zip(state['characters'], (24,30,24)):
        card['fields']['Возраст'] = str(age)
        actors[card['id']]['birth_date'] = None
    state['world']['objective_relations'] = dict(siblings=dict(
        kind='sibling',source_id=a,target_id=b,context='Брат помогает сестре воспитывать близнецов.'))
    independent = complete(state, seed='test')['world']['characters']
    assert independent[a]['birth_date'] and independent[b]['birth_date']
    assert independent[a]['birth_date'] != independent[b]['birth_date']
    for cid in (a,c):
        actors[cid]['twin_group'] = 'pair'
    actors[b]['birth_date_unknown'] = True
    for actor in actors.values():
        birth_hints(actor)
        assert 'twin_group' not in actor and 'birth_date_unknown' not in actor
    grouped = complete(state, seed='test')['world']['characters']
    assert grouped[a]['birth_date'] == grouped[c]['birth_date'] is not None
    assert grouped[b]['birth_date'] is None


def test_thread_recall_is_memory_without_activation_or_director_quota():
    snap = initial()
    threads = snap['world_state']['threads'] = {}
    for status in ('resolved','paused','dormant'):
        threads[status] = Thread(id=status, description='маяк',character_ids=['a'],status=status).model_dump()
    threads['secret'] = dict(threads['resolved'], id='secret', discovered_by=[])
    before = deepcopy(threads)
    args = (snap, [], 'Вспоминаю маяк.', 'turn', 65536, 4096)
    narrative = build_context(*args)
    director = block(narrative, 'Director / GM-only')
    assert director['continuity']['closed_threads'] == [dict(id='resolved',status='resolved')]
    assert set(director['thread_ids']) == {'paused','dormant'}
    policy = director['narrative_policy']
    assert not any(c['source_id'] in threads for c in policy['candidates'])
    assert 'budget' not in policy and 'candidate_budget' not in policy['profile']
    assert 'Не двигай все линии' not in str(director)
    from backend.runtime_v3.pacing import recorded_policy
    extraction = build_context(*args, extraction_text='Снова говорили про маяк.',
                               pacing_decision=recorded_policy(narrative, snap['world_state']))
    assert set(block(extraction,'Текущее состояние / GM-only')['narrative_policy']) == {'risk','outcome'}
    assert not block(build_context(snap, [], 'Пью чай.', *args[3:]), 'Director / GM-only')['thread_ids']
    legacy = block(build_context(*args, extraction_contract=10), 'Director / GM-only')
    assert 'budget' in legacy['narrative_policy'] and not legacy['thread_ids']
    assert threads == before


@pytest.mark.parametrize('text', ['Иду к Соне. Вчера мы говорили три часа.',
                                  'Жду отца, поезд идёт два дня.', 'Жду письма. Магазин открыт до 17:00.'])
def test_incidental_duration_is_not_a_skip(text):
    assert parse_skip(text,500,version=10)
    assert parse_skip(text,500,version=11) is None


def test_estimated_skip_does_not_dictate_extracted_time():
    snap = initial()
    state = snap['world_state']
    now = state['meta']['world_time']
    assert parse_skip('Пропускаю один день.', now,version=11).target_minute == now+1440
    assert parse_skip('Жду Юру до 18:00.', now, [dict(id='b',name='Юра')],version=11).wait_for_actor_id == 'b'
    text = 'Жду три часа.'
    request = parse_skip(text,now,version=11)
    assert request.target_minute == now+180
    snap['_time_skip'] = plan_skip(state,request,version=11)
    args = (snap, [], text, 'turn', 65536, 4096)
    narrative = build_context(*args)
    assert 'time_skip_hint' in block(narrative,'Текущее состояние / GM-only')
    assert 'Детерминированный Time Skip' not in str(narrative)
    extraction = build_context(*args,extraction_text='Через минуту в дверь постучали.')
    assert not {'time_skip_target','time_skip_hint'}.intersection(block(extraction,'Текущее состояние / GM-only'))
    assert 'time_skip_target' in block(build_context(*args, extraction_contract=10),'Текущее состояние / GM-only')
