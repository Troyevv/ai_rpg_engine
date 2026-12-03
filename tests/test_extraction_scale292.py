"""Same authored episode at four world sizes. Provider replies are local and deterministic."""
import json
from copy import deepcopy
from fractions import Fraction

import pytest

from backend.runtime_v3.context import build_context
from backend.runtime_v3.models import Character, Fact, Knowledge, Location, ObjectiveRelation, Thread
from backend.runtime_v3.space_time import advance, projected_minute
from backend.runtime_v3.time_skip import plan_skip, TimeSkipRequest
from backend.services.token_budget import plan_request
from context_builder import describe_context
from test_long_term_advance import fixture
from backend.runtime_v3.long_term import run as run_lta
from test_lta_output_budget import INTERVAL, NARRATIVE, EXTRACT
from test_nature292 import turn

TEXT = 'Певчая услышала собственное эхо и проявилась как серебряная улыбка.'
INPUT = 'Слушаю.'
WINDOW = 32768
SIZES = [19, 50, 100, 200]


def populated(size):
    snap = fixture()
    s = snap['world_state']
    s['locations']['beyond'] = Location(id='beyond', name='Даль', space={'rate':'1/3'}).model_dump()
    s['characters']['b'].update(location_id='beyond', display_name='Иное имя', true_name_fact_id='identity',
        public_identities={'mask':dict(display_name='Певчая')})
    s['facts']['identity'] = Fact(id='identity', text='Иное имя принадлежит певице.', visibility='secret', character_ids=['b']).model_dump()
    s['knowledge']['b:identity'] = Knowledge(actor_id='b', fact_id='identity').model_dump()
    s['characters']['c']['birth_date'] = '1960-01-01'
    s['facts']['family'] = Fact(id='family', text='Запись о родстве.', character_ids=['b','c']).model_dump()
    s['objective_relations']['lineage'] = ObjectiveRelation(id='lineage', kind='parent', source_id='c',
        target_id='b', fact_id='family').model_dump()
    s['threads']['current'] = Thread(id='current', description='Услышать эхо', character_ids=['a','b'],
        relevance=1).model_dump()
    for i in range(size - len(s['characters'])):
        cid = f'resident_{i:03}'
        # Some unrelated residents share the scene's location. Each has a real open thread.
        s['characters'][cid] = Character(id=cid, location_id='home' if i % 2 else 'beyond',
            display_name=f'Житель {i:03}', life_status='alive').model_dump()
        snap['character_cards'].append(dict(id=cid, name=f'Житель {i:03}', fields={}, aliases=[]))
        s['threads'][cid] = Thread(id=cid, description=f'Переплёт хроники {i:03}', character_ids=[cid]).model_dump()
    advance(s, 2)
    return snap


def measure(messages):
    report = describe_context(messages)
    return {**{row['name']:row['estimated_tokens'] for row in report['parts']},
            'framing':report['overhead_tokens'], 'total':report['estimated_tokens']}


def extracted_delta(messages):
    current = json.loads(next(m['content'].split('\n', 1)[1] for m in messages
                              if m['content'].startswith('Текущее состояние / GM-only\n')))
    # The fixture provider can resolve the off-camera alias and its consequences
    # only from the actual transmitted data, not from the full test world.
    actor = next(cid for cid, a in current['characters'].items()
                 if any(row['display_name']=='Певчая' for row in a.get('public_identities', {}).values()))
    assert current['locations']['beyond']['space']['rate'] == '1/3'
    assert Fraction(current['clock_offsets']['actors'][actor]) == Fraction(-4, 3)
    assert current['facts']['identity']['text']
    assert any(k['actor_id']==actor and k['fact_id']=='identity' for k in current['knowledge'])
    assert any(r['kind']=='parent' and r['target_id']==actor for r in current['objective_relations'])
    assert not any(cid.startswith('resident_') for cid in current['characters'])
    return dict(scene_steps=[dict(kind='occurrence', actor_ids=[actor], text=TEXT),
                    dict(kind='information', medium='discovery', text=TEXT, claims=[dict(
                        fact=dict(id='heard', text='У эха появился голос.'), status='known',
                        assertion='observation', perceived_by=[actor])])],
                life_changes=[dict(id=actor, manifestation=dict(visibility='partial', visible_part='улыбка'))])


def check_disclosure(world, baseline):
    keys = world['knowledge'].keys() - baseline['knowledge'].keys()
    assert len(keys) == 1
    row = world['knowledge'][keys.pop()]
    assert (row['actor_id'], row['status']) == ('b', 'known')
    assert world['facts'][row['fact_id']]['text'] == 'У эха появился голос.'
    assert row['source_event_id']
    assert world['knowledge']['b:identity'] == baseline['knowledge']['b:identity']


def exercise(size):
    metrics = {}
    def record(stage, messages, output):
        metrics[stage] = measure(messages)
        # Exercise the real provider envelope and the manual 32K window with
        # Thinking enabled. The output allowance already includes reasoning.
        config = dict(model='deepseek-flash', provider='deepseek', thinking='low', budget_mode='manual',
                      context_length=WINDOW, max_tokens=2000, update_tokens=4096, _reasoning_reserve=768,
                      _visible_target=1024, _detail='balanced')
        plan = plan_request(config, stage, messages, output, response_format={'type':'json_object'})
        assert plan['reasoning_reserve'] == 768
        assert plan['estimated_input'] + plan['output_allowance'] + plan['safety_margin'] <= WINDOW
        assert plan['output_allowance'] == output
        metrics[stage]['wire_input'] = plan['estimated_input']
    snap = populated(size)
    baseline = deepcopy(snap['world_state'])
    for skip in (False, True):
        if skip:
            snap['_time_skip'] = plan_skip(baseline, TimeSkipRequest(2, 62, 'Час', 'manual'))
        narrative = build_context(snap, [], INPUT, 'turn', WINDOW, 2000)
        assert measure(narrative)['total'] < WINDOW - 2000
        messages = build_context(snap, [], INPUT, 'turn', WINDOW, 4096, extraction_text=TEXT)
        record('extraction', messages, 4096)
        if skip:
            metrics['time_skip'] = metrics.pop('extraction')
        else:
            metrics['turn'] = metrics.pop('extraction')
        delta = extracted_delta(messages)
        elapsed = 60 if skip else 1
        result = turn(baseline, dict(delta, scene=dict(elapsed_minutes=elapsed)), INPUT, TEXT)
        assert result.state['characters']['b']['manifestation']['visible_part'] == 'улыбка'
        assert projected_minute(result.state, 'actors', 'b') == Fraction(2+elapsed, 3)
        check_disclosure(result.state, baseline)
        assert result.state['objective_relations'] == baseline['objective_relations']
    snap.pop('_time_skip')
    stages = []
    def provide(stage, messages, limit, *args, **kwargs):
        stages.append(stage)
        if stage == 'long_term_narrative':
            return [json.dumps(dict(plan=[], episodes=[dict(offset_minutes=3, actor_ids=['b'], text=TEXT)]))]
        record(stage, messages, limit)
        delta = extracted_delta(messages)
        return [json.dumps(dict(coverage='interval', episodes=[dict(episode=1, delta=delta)]))]
    request = dict(amount=2, unit='weeks', max_llm_calls=2)
    after, history, report = run_lta(snap, request, generate=provide, config=INTERVAL)
    assert stages == ['long_term_narrative', 'long_term_extraction'], report['diagnostics']
    assert after['world_state']['characters']['b']['manifestation']['visible_part'] == 'улыбка'
    check_disclosure(after['world_state'], baseline)
    assert any(e['text']==TEXT and 'b' in e['participants'] for e in history['events'])
    assert snap['world_state'] == baseline

    checkpoints = []
    def capture(w, r):
        checkpoints.append(json.dumps(dict(snapshot=w, report=r)))
    def interrupt(stage, *args, **kwargs):
        if stage == EXTRACT:
            raise TimeoutError()
        return provide(stage, *args, **kwargs)
    _, _, partial = run_lta(snap, request, generate=interrupt, config=INTERVAL, stage_checkpoint=capture)
    assert partial['failure'] == dict(stage=EXTRACT, code='timeout')
    stages.clear()
    restored, replay, final = run_lta(snap, request, generate=provide, config=INTERVAL,
        recovered=json.loads(checkpoints[-1]), spent=1)
    assert stages == [EXTRACT]
    assert final['actual_target'] == report['actual_target'] > baseline['meta']['world_time']
    assert restored['world_state'] == after['world_state']
    assert replay['events'] == history['events']
    return metrics


@pytest.fixture(scope='module')
def reference():
    return exercise(SIZES[0])


@pytest.mark.parametrize('size', SIZES)
def test_scoped_world_preserves_consequences_at_scale(size, reference):
    metrics = reference if size == SIZES[0] else exercise(size)
    print(size, json.dumps(metrics, ensure_ascii=False))
    # Per-message rounding and the length of a period's numeric metadata may
    # move the final transport estimate by a token, independent of population.
    for stage, blocks in reference.items():
        assert metrics[stage].keys() == blocks.keys()
        for block, count in blocks.items():
            assert abs(metrics[stage][block] - count) <= 2, (stage, block, size)


def test_explicit_cast_is_not_capped_and_shared_name_fragment_is_not_an_identity():
    from backend.runtime_v3.scope import RelevanceResolver
    snap = populated(50)
    mentioned = [f'resident_{i:03}' for i in range(20)]
    scope = RelevanceResolver().resolve(snap, '', completed_narrative='Житель. ' + ', '.join(mentioned),
                                         event_scope=True)
    assert set(mentioned) <= scope.relevant_actor_ids
    assert 'resident_036' not in scope.relevant_actor_ids
    snap['world_state']['threads']['assembly'] = Thread(id='assembly', description='Перекличка',
        character_ids=mentioned).model_dump()
    linked = RelevanceResolver().resolve(snap, '', completed_narrative='Началась перекличка.', event_scope=True)
    assert set(mentioned) <= linked.relevant_actor_ids
    assert 'resident_036' not in linked.relevant_actor_ids
