"""Narrative memory is assembled from the selected branch, never from a global clock."""
from copy import deepcopy

import pytest

from backend.runtime_v3.models import Fact, Knowledge, Motivation, ScheduledEvent
from test_narrative_memory import initial, prompt, block

pytestmark = pytest.mark.extraction_current


def test_audience_is_not_cut_off_after_the_48th_belief():
    snapshot = initial()
    state = snapshot['world_state']
    state['camera']['present_character_ids'] = ['a', 'b', 'c']
    for i in range(24):
        fid = f'report{i}'
        state['facts'][fid] = Fact(id=fid, text=f'Расписание {i}', visibility='secret').model_dump()
        for cid in 'abc':
            state['knowledge'][cid+':'+fid] = Knowledge(
                actor_id=cid, fact_id=fid, status='suspected' if cid == 'b' else 'known').model_dump()
    messages = prompt(snapshot, {}, 'Расписание')
    facts = block(messages, 'Текущее состояние / GM-only')['facts']
    assert len(facts) == 24
    assert all(set(f['known_by']) == {'a','c'} and f['suspected_by'] == ['b'] for f in facts.values())
    assert len(block(messages, 'Знания POV')) == 24


def test_last_period_dates_each_recipient_by_their_own_source_not_the_turn_boundary():
    snapshot = initial()
    state = snapshot['world_state']
    state['meta'].update(turn_id=10, world_time=1440*90,
                         calendar=dict(start_minute=0,start_date='2031-07-01',start_weekday=1))
    events = []
    for fid, cid, minute in [('answer','a',1440*31),('question','a',1440),('question','b',1440*36),
                             ('unknown','a',None)]:
        state['facts'][fid] = Fact(id=fid,text='Заявка '+fid,visibility='secret').model_dump()
        eid = fid+cid
        events.append(dict(id=eid, turn_id=9, participants=[cid], witnesses=[cid], text='Обсудили заявку',
                           fact_ids=[fid], minute=minute, recorded_minute=1440*70))
        state['knowledge'][cid+':'+fid] = Knowledge(
            actor_id=cid,fact_id=fid,source_turn=9,source_event_id=eid).model_dump()
    before = deepcopy(state)
    messages = prompt(snapshot, {'events':events}, 'Заявка')
    pov = block(messages,'Знания POV')
    assert [(row['fact_id'],row['learned_date']) for row in pov if 'learned_date' in row] == [
        ('question','2031-07-02'), ('answer','2031-08-01')]
    assert 'learned_date' not in next(row for row in pov if row['fact_id']=='unknown')
    partner, = block(messages,'Знания действующих персонажей / GM-only')
    assert partner['learned_date']=='2031-08-06'
    assert state == before


def test_extraction_prioritizes_review_scene_and_recent_plans_with_room_for_rotation():
    snapshot = initial()
    state = snapshot['world_state']
    plans = [Motivation(id=str(i), text=f'Поручение {i}', source_sequence=i).model_dump()
             for i in range(61)]
    state['characters']['a']['intentions'] = plans
    plans[32].update(text='Согласовать расписание переправы', status='blocked')
    plans[20].update(review_required=['roles:job:closed'])
    plans[59].update(status='completed')
    before = deepcopy(plans)

    def selection(turn):
        state['meta']['turn_id'] = turn
        messages = prompt(snapshot, {}, 'Слушаю.', extraction_text='Согласовали расписание переправы.')
        return block(messages,'Текущее состояние / GM-only')['characters']['a']['intentions']
    first, second = selection(154), selection(155)
    for batch in (first,second):
        assert len(batch) <= 8 and batch[0]['id']=='20'
        assert {'32','60','58'} <= {r['id'] for r in batch}
        assert '59' not in {r['id'] for r in batch}
        assert next(row for row in batch if row['id']=='60')['recorded_turn']==61
    assert {r['id'] for r in first} != {r['id'] for r in second}
    assert plans == before


def test_narrative_calendar_keeps_resolved_precision_and_terms_once():
    snapshot = initial()
    state = snapshot['world_state']
    state['meta'].update(world_time=0, calendar=dict(start_minute=0,start_date='2031-07-01',start_weekday=1))
    plan = ScheduledEvent(id='visit', description='Забрать письмо', character_ids=['a','b'],
                          condition='Если придёт посылка', commitment=True,
                          temporal=dict(date='2031-07-02', day_period='morning'),
                          end_temporal=dict(date='2031-07-03', time='15:00')).model_dump()
    state['scheduled_events']['visit'] = plan
    current = block(prompt(snapshot,{},'Письмо'),'Текущее состояние / GM-only')
    event, = current['scheduled_events']
    assert event['temporal_projection']['date']=='2031-07-02'
    assert event['temporal_projection']['exact_time'] is None
    assert event['temporal']['day_period']=='morning' and event['end_temporal']['time']=='15:00'
    assert event['interval_state']=='planned'
    assert str(event).count('Если придёт посылка')==1
    assert 'call_evidence' not in event and 'call_evidence' in plan


def test_relative_plan_keeps_its_anchor_when_read_days_later():
    snapshot = initial()
    state = snapshot['world_state']
    state['meta'].update(world_time=1440, calendar=dict(start_minute=0,start_date='2031-07-01',start_weekday=1))
    state['scheduled_events']['trip'] = ScheduledEvent(
        id='trip',description='Поездка',character_ids=['a'],time_semantics='explicit',commitment=True,
        time_reference_minute=600,temporal=dict(minute_offset=2*1440),
        end_temporal=dict(minute_offset=3*1440+30)).model_dump()
    current = block(prompt(snapshot,{},'Поездка'),'Текущее состояние / GM-only')
    event, = current['scheduled_events']
    assert event['temporal_projection']['date']=='2031-07-03'
    assert event['temporal_projection']['exact_time']=='10:00'
    assert event['end_temporal']==dict(date='2031-07-04',time='10:30')
    assert 'minute_offset' not in str(event)
