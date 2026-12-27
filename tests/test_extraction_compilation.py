"""Extraction/11 derives Fact, event and per-listener links from a single report."""
from copy import deepcopy

import pytest
from jsonschema import Draft202012Validator

from backend.runtime_v3.history import audit_world_history
from backend.runtime_v3.scene_steps import input_schema
from test_narrative_choices import initial
from test_scene264 import interpret

pytestmark = pytest.mark.extraction_current


def report(*claims, **step):
    return dict(kind='information', claims=list(claims), **step)


@pytest.mark.parametrize('quote', [True, False, 'scalar'])
def test_new_player_plan_keeps_unseen_intentions_without_repeating_the_list(quote):
    from backend.runtime_v3.models import Motivation
    from backend.runtime_v3.consequences import resolve_consequences
    from backend.runtime_v3.player_actions import resolver_options
    from backend.runtime_v3.resolver import StateResolver
    state = initial()['world_state']
    existing = [Motivation(id=str(i), text=f'Поручение {i}').model_dump() for i in range(25)]
    existing[3]['review_required'] = ['roles:work:closed']
    state['characters']['a']['intentions'] = deepcopy(existing)
    action = 'Планирую поговорить с Верой.'
    addition = 'Поговорить с Верой' if quote else action
    row = dict(id='a', intentions=[addition], evidence='Обсудили планы.')
    if quote:
        row.update(player_evidence=dict(intentions=action if quote=='scalar' else [action]))
    def plans(player_input):
        prose = 'Отложили разговор до вечера.'
        def resolve(raw):
            return StateResolver(state,prose,player_input,turn_id=1,
                      **resolver_options(state,player_input,contract_version=11)).resolve(raw)
        result = resolve_consequences(dict(character_changes=[row]),state,prose,1,[],resolve,version=11)[1]
        return result.state['characters']['a']['intentions']
    accepted = plans(action)
    assert accepted[:-1] == existing and accepted[-1]['text'] == addition
    assert plans('Слушаю Веру.') == existing


def test_extraction_preserves_retired_and_uncertain_knowledge_beside_the_right_fact():
    from backend.runtime_v3.context import extraction_state
    current = dict(characters={}, locations={}, facts={'a':dict(id='a',text='Предыдущая новость.')},
                   knowledge=[dict(actor_id='c',fact_id='a',status='suspected',revision=1),
                              dict(actor_id='d',fact_id='a',status='superseded',revision=3,replaced_by='b')])
    before = deepcopy(current)
    projected = extraction_state(current,11)
    assert projected['facts']['a']['knowledge'] == {
        'c':dict(status='suspected',revision=1), 'd':dict(status='superseded',revision=3,replaced_by='b')}
    assert current == before and extraction_state(current,10)['knowledge'] == before['knowledge']


def test_available_player_declarations_do_not_authorize_an_added_destination():
    from backend.runtime_v3.lifecycle import player_list_change
    from test_narrative_memory import block, prompt
    action = 'Планирую узнать цены на жильё в июне. А что тебе хотелось бы сделать в Архангельске?'
    messages = prompt(initial(),{},action,extraction_text='Вера захотела показать библиотеку.')
    part = block(messages,'Текущий ввод')['player_statements']
    assert part['intentions'] == ['Планирую узнать цены на жильё в июне']
    def proposed(value):
        return player_list_change('intentions',[],[value],action,None,infer_source=True)
    assert proposed('Узнать цены на жильё в июне.') == ['Узнать цены на жильё в июне.']
    assert proposed('Узнать цены на жильё в Архангельске в июне.') is None
    assert 'player_statements' not in block(prompt(initial(),{},action),'Текущий ввод')


def test_old_incidental_words_do_not_require_the_entire_event_archive():
    from backend.runtime_v3.models import Fact, Knowledge
    from backend.runtime_v3.scope import RelevanceResolver
    snap=initial()
    state=snap['world_state']
    state['meta']['turn_id']=100
    events=[]
    for i in range(80):
        fid=f'news_{i}'
        state['facts'][fid]=Fact(id=fid,text=f'Новости номер {i}').model_dump()
        state['knowledge']['a:'+fid]=Knowledge(actor_id='a',fact_id=fid).model_dump()
        events.append(dict(id=f'event_{i}',text='Сегодня пришли новости.',participants=['a'],
                           fact_ids=[fid],turn_id=i))
    events[-1]['turn_id']=99
    scope=RelevanceResolver().resolve(snap,'Новости',world_history=dict(events=events),
        completed_narrative='Сегодня обсуждали новости. event_75',event_scope=True,version=11)
    assert len(scope.fact_ids)<=26
    assert {'news_75','news_79'} <= set(scope.fact_ids)


def test_short_report_uses_the_same_fact_identity_and_private_audience_as_full_claim():
    state = initial()['world_state']
    first = dict(text='Поезд задержан.', perceived_by=['a', 'b'])
    aside = dict(text='У кондуктора письмо.', perceived_by=['b'], assertion='rumor')
    payload = dict(scene_steps=[report(first, aside, source_actor_id='b')])
    original = deepcopy(payload)
    assert Draft202012Validator(input_schema(11)).is_valid(payload)
    assert not Draft202012Validator(input_schema(10)).is_valid(payload)
    result = interpret(state, payload)
    full = deepcopy(payload)
    for claim in full['scene_steps'][0]['claims']:
        claim['fact'] = dict(text=claim.pop('text'))
    legacy = interpret(state, full)
    assert payload == original
    assert result.state == legacy.state and result.history == legacy.history
    assert all(f['visibility'] == 'secret' for f in result.state['facts'].values())
    assert sorted((r['actor_id'], r['status']) for r in result.state['knowledge'].values()) == [
        ('a', 'known'), ('b', 'known'), ('b', 'suspected')]
    assert not audit_world_history(result.history)


def test_short_report_is_also_recognized_in_a_detached_echo():
    first = dict(fact=dict(text='Справку выдали.'), perceived_by=['a'])
    payload = dict(scene_steps=[report(first, source_actor_id='b')],
                   information=dict(claims=[dict(text='Справку выдали.', perceived_by=['a'])]))
    result = interpret(initial()['world_state'], payload)
    event, = result.history['events']
    assert event['information_source']['actor_id'] == 'b'
    assert len(result.history['knowledge_acquisitions']) == 1


@pytest.mark.parametrize('form', ['inline', 'reference', 'forward'])
def test_overlapping_claims_preserve_the_additional_listener_and_one_source(form):
    first = dict(fact=dict(text='Переправа открыта.'), perceived_by=['a'])
    if form == 'inline':
        second = dict(text='Переправа открыта.', perceived_by=['a', 'b'])
    else:
        first['fact']['id'] = 'route'
        second = dict(fact_id='route', perceived_by=['a', 'b'])
        if form == 'forward':
            first, second = second, first
    payload = dict(scene_steps=[report(first, second, source_actor_id='b')])
    original = deepcopy(payload)
    result = interpret(initial()['world_state'], payload)
    event, = result.history['events']
    fid, = result.state['facts']
    assert payload == original
    assert set(result.state['knowledge']) == {'a:'+fid, 'b:'+fid}
    assert len(result.history['knowledge_acquisitions']) == 2
    assert {k['source_event_id'] for k in result.state['knowledge'].values()} == {event['id']}
    assert sorted(cid for c in event['information_source']['claims'] for cid in c['perceived_by']) == ['a','b']
    assert not any(w['code'] == 'knowledge_order_ambiguous' for w in result.warnings)
    assert not audit_world_history(result.history)


def test_same_words_from_another_source_can_confirm_a_rumor():
    topic = dict(text='Переправа открыта.', perceived_by=['a'])
    payload = dict(scene_steps=[report(dict(topic, assertion='rumor'), source_actor_id='b'),
                                report(dict(topic, assertion='observation'))])
    result = interpret(initial()['world_state'], payload)
    assert len(result.state['facts']) == 1
    assert [row['status'] for row in result.history['knowledge_acquisitions']] == ['suspected', 'known']
    assert len(result.history['events']) == 2
    assert not audit_world_history(result.history)


def test_stale_listener_isolated_after_an_earlier_echo_in_the_same_utterance():
    first = dict(text='Общее собрание.', perceived_by=['a'])
    second = dict(text='Открытие утром.', perceived_by=['a','b'], expected_revisions={'b':12})
    payload = dict(scene_steps=[report(first, deepcopy(first), second)])
    result = interpret(initial()['world_state'], payload)
    event, = result.history['events']
    assert len(result.state['facts']) == 2
    assert [c['perceived_by'] for c in event['information_source']['claims']] == [['a'], ['a']]
    assert any(w['code'] == 'knowledge_revision_conflict' for w in result.warnings)
    assert not audit_world_history(result.history)
