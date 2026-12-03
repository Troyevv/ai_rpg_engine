"""Mixed worlds exercise the production Extraction/11 schema, persistence and portrait API."""
from copy import deepcopy
from fractions import Fraction
import json
from unittest.mock import patch

import pytest

from backend.runtime_v3.kinship import visible_name
from backend.runtime_v3.life import capabilities
from backend.runtime_v3.models import assert_world_state_v3_invariants
from backend.runtime_v3.player_actions import resolver_options
from backend.runtime_v3.resolver import StateResolver
from backend.runtime_v3.space_time import advance, projected_minute
from test_api import api, REMOTE
from test_life_social import state, snapshot
from test_workshop_portraits import create, fixture


def turn(world, payload, text='Смотрю.', prose='В комнате стало тихо.'):
    return StateResolver(world, prose, text, turn_id=world['meta']['turn_id']+1,
        **resolver_options(world,text,contract_version=11)).resolve(payload)


def nature(**fields):
    return dict(kind='nonhuman', development='inapplicable', source='Замысел автора', **fields)


def test_unknown_ability_and_unregistered_phenomenon_survive_extraction():
    world = state()
    result = turn(world, dict(
        life_changes=[dict(id='b', nature=nature(abilities={'эхо': dict(
            description='Отбрасывает вчерашний звук', source='Первое проявление')}))],
        scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='У колокола появилась вторая тень.')]))
    assert 'эхо' in result.state['characters']['b']['nature']['abilities']
    assert any('вторая тень' in row['text'] for row in result.history['events'])
    assert result.state['knowledge'] == world['knowledge']
    assert world['characters']['b'].get('nature') is None


def test_manifestation_and_unregistered_space_do_not_change_agency_or_location():
    world = state()
    for visibility, part in [('invisible',''),('partial','улыбка'),('visible','')]:
        payload = dict(life_changes=[dict(id='a',manifestation=dict(visibility=visibility,visible_part=part),
            player_evidence='Меняю облик.')])
        if visibility=='invisible':
            payload['scene'] = dict(ending=dict(location_id='home',present_ids=['b']))
        r = turn(world,payload,'Меняю облик.')
        world = r.state
        assert world['characters']['a']['manifestation']['visibility'] == visibility
        assert world['characters']['a']['location_id'] == 'home'
        assert not r.history['movements'] and world['camera']['controlled_actor_id']=='a'
        assert 'a' in world['camera']['present_character_ids']
    r = turn(world,dict(locations=[dict(id='void', name='Разрыв', space={'rate':'1/3'})],
        scene_steps=[dict(kind='movement',actor_ids=['b'],endpoint='void',text='Кот переместился в разрыв.')]))
    assert r.state['characters']['b']['location_id']=='void'
    assert [(m['from_location_id'],m['to_location_id']) for m in r.history['movements']]==[('home','void')]


def test_global_pause_and_fractional_local_clocks_are_branch_owned():
    world = state()
    world['locations']['home']['space'] = {'rate':'1/3'}
    world['characters']['a']['nature'] = nature(personal_rate='2', acts_in_stopped_time=True)
    first = turn(world,dict(scene=dict(elapsed_minutes=3),clock_changes=[dict(stopped=True)]))
    assert first.state['meta']['world_time']==3
    assert projected_minute(first.state,'actors','a')==6
    assert projected_minute(first.state,'actors','b')==1
    frozen = json.loads(json.dumps(first.state))
    second = turn(frozen,dict(scene=dict(elapsed_minutes=0),clock_changes=[dict(stopped=False)]))
    assert second.state['meta']['world_time']==3
    assert frozen['meta']['clocks']['stopped']
    assert second.state['meta']['turn_id']>first.state['meta']['turn_id']
    split = deepcopy(second.state)
    for i in range(3):
        advance(split,split['meta']['world_time']+1)
        split = assert_world_state_v3_invariants(json.loads(json.dumps(split)))
    advance(second.state,6)
    assert split['meta']['clocks']==second.state['meta']['clocks']
    split['characters']['b']['location_id']=None
    advance(split,7)
    assert projected_minute(split,'actors','b')==3
    assert projected_minute(split,'spaces','home')==Fraction(7,3)


def test_robot_creation_date_and_independent_conditions():
    world = state()
    world['meta']['calendar']=dict(start_minute=0,start_date='2030-04-01',start_weekday=0)
    robot=world['characters']['b']
    robot.update(nature=nature(created_date='2030-01-01',independent=True),
                 capabilities={'can_speak':False},developmental_stage='unknown')
    world['characters']['c']['birth_date']='2030-01-01'
    from backend.runtime_v3.calendar import update_developmental_stages
    update_developmental_stages(world,[])
    assert robot['developmental_stage']=='unknown' and world['characters']['c']['developmental_stage']=='infant'
    caps=capabilities(world,'b')
    assert caps['independent_remote'] and caps['can_act'] and not caps['adult_eligible'] and not caps['can_speak']
    def condition(key, **kwargs):
        return dict(id=key, actor_id='b', description=key, **kwargs)
    off=turn(world,dict(condition_changes=[condition('power',effects={'conscious':False}),condition('wheel',effects={'can_move':False})])).state
    on=turn(off,dict(condition_changes=[condition('power',status='resolved')])).state
    assert not capabilities(off,'b')['can_act'] and capabilities(on,'b')['can_act']
    assert not capabilities(on,'b')['can_move'] and on['characters']['b']['life_status']=='alive'


def test_pov_names_and_secret_profile_are_filtered_before_serialization():
    from backend.runtime_v3.nature import project_card, projected_actor
    from backend.runtime_v3.selectors import ui_view
    world=state()
    world['facts']['secret']=dict(id='secret',text='Истинная природа Элиарии',visibility='secret',character_ids=['b'])
    world['characters']['b'].update(display_name='Элиария',true_name_fact_id='secret',
        public_identities={'earth':dict(display_name='Алиса Морозова',legend='Архивист')},
        nature=nature(species='Нимфа',fact_id='secret'))
    world=assert_world_state_v3_invariants(world)
    card=dict(id='b',name='Элиария',aliases=['Элиария'],fields={'Биография':'тайна'})
    assert visible_name(world,'b','a','?')=='Алиса Морозова'
    assert project_card(world,card,'a')['fields']=={'Биография':'Архивист'}
    assert 'nature' not in projected_actor(world,world['characters']['b'],'a')
    public=ui_view(snapshot(world))
    assert 'Элиария' not in json.dumps(public,ensure_ascii=False)
    world['knowledge']['c:secret']=dict(actor_id='c',fact_id='secret',status='known')
    assert 'Элиария' in projected_actor(world,world['characters']['b'],'c')['known_names']
    assert 'known_names' not in projected_actor(world,world['characters']['b'],'a')


@pytest.mark.parametrize('scope',['workspace','save'])
def test_nonhuman_portrait_api_and_mixed_quote(api,scope):
    client,app=api
    draft=fixture()
    robot,human=[row['id'] for row in draft['characters'][:2]]
    draft['world']['characters'][robot]['nature']=nature()
    draft['characters'][0]['portrait_traits']={'form':'human','hair':'braid'}
    url,d=create(client,draft)
    owner=url.split('/')[3]
    if scope=='save':
        reply=client.post(url+'/confirm',json=dict(revision=d['revision'],version_id=d['version_id'],accept_warnings=True))
        assert reply.status_code==200,reply.text
        owner=reply.json()['save']
        url=f'/api/saves/{owner}'
        assert app.state.repository.get_snapshot(owner)['world_state']['characters'][robot]['nature']['kind']=='nonhuman'
    path=url+f'/characters/{robot}/portraits'
    data=client.get(path+'?author=true').json()
    assert not data.get('descriptor') and not data.get('procedural_portrait')
    other=client.get(url+f'/characters/{human}/portraits?author=true').json()['descriptor']
    assert client.put(path+'/procedural',json=dict(revision=data['revision'],descriptor=other)).status_code==409
    base=f'/api/portrait-proposals/{scope}/{owner}'
    body=dict(revision=data['revision'],config=dict(REMOTE,thinking='low'))
    with patch('llm.chat_stream') as provider:
        assert client.post(base,json=dict(body,ids=[robot])).status_code==409
        provider.assert_not_called()
        ticket=client.post(base,json=dict(body,ids=[robot,human]))
        assert ticket.status_code==200,ticket.text
        assert ticket.json()['ids']==[human] and ticket.json()['count']==1


def test_creation_by_player_and_continuing_identity_are_distinct():
    world = state()
    text = 'Создаю ангела.'
    new = dict(id='angel', name='Хранитель', fields={'Роль':'Хранитель'},
               character=dict(nature=nature(creator_id='a', created_date='2030-01-01')),
               decision_actor_id='a', player_evidence=text)
    world['meta']['calendar']=dict(start_minute=0,start_weekday=0,start_date='2030-01-01')
    accepted = turn(world, dict(promotions=[new]), text)
    assert accepted.state['characters']['angel']['nature']['creator_id'] == 'a'
    assert accepted.state['characters']['angel']['procedural_portrait'] is None
    assert not accepted.state['pregnancies'] and not accepted.state['objective_relations']
    assert any(x['kind']=='npc_identity_created' for x in accepted.history['state_changes'])
    unchosen = turn(world, dict(promotions=[new]), 'Осматриваюсь.')
    assert 'angel' not in unchosen.state['characters']
    origin = dict(id='echo', name='Эхо', fields={}, character=dict(nature=nature(origin_actor_id='b')))
    soul = turn(world,dict(promotions=[origin],life_changes=[dict(id='b',
        forms={'soul':dict(name='Душа')},manifestation=dict(form_id='soul'))]))
    assert soul.state['characters']['b']['manifestation']['form_id'] == 'soul'
    assert soul.state['characters']['echo']['nature']['origin_actor_id']=='b'


def test_local_pregnancy_deadline_through_pause_move_and_lta():
    from test_reproduction import conceive, state as family, snap
    from backend.runtime_v3.long_term import advance_clock
    from backend.runtime_v3.models import WorldHistoryV3
    from backend.runtime_v3.space_time import pregnancy_deadline
    world=conceive(family()).state
    pid, process=next(iter(world['pregnancies'].items()))
    world['locations']['home']['space']=dict(rate='0')
    assert pregnancy_deadline(world,process) is None
    advance_clock(snap(world), 2000, WorldHistoryV3().to_dict())
    assert process['status']=='active' and projected_minute(world,'actors','a')==0
    world['locations']['home']['space']['rate']='3/2'
    assert pregnancy_deadline(world,process)==2960
    history=WorldHistoryV3().to_dict()
    advance_clock(snap(world),3000,history)
    assert process['status']=='due' and process['due_minute']==2960
    assert [x['minute'] for x in history['state_changes'] if x['entity']==pid]==[2960]
    world['characters']['a']['location_id']=None
    advance_clock(snap(world),3010,history)
    assert projected_minute(world,'actors','a')==1510
    assert len([x for x in history['state_changes'] if x['entity']==pid])==1


from test_published_narrative263 import game


@pytest.mark.extraction_current
def test_zero_elapsed_changes_survive_restart_regeneration_and_rollback(game):
    from test_published_narrative263 import play
    from backend.repositories.preparation import Repository
    repo,sid=game
    before=repo.get_snapshot(sid)['world_state']
    payload=dict(clock_changes=[dict(stopped=True)],
                 scene_steps=[dict(kind='occurrence', text='Свет запомнил свой цвет.')])
    first=play(repo,sid,'Свет запомнил свой цвет, и время застыло.',json.dumps(payload))
    assert first['status']=='saved',first['error']
    frozen=repo.get_snapshot(sid)['world_state']
    assert frozen['meta']['clocks']['stopped']
    original=repo.list_turns(sid)[-1]
    sibling=play(repo,sid,'Свет остался прежним.','{}',kind='regenerate',target_turn_id=original['id'])
    assert sibling['status']=='saved'
    assert not (repo.get_snapshot(sid)['world_state']['meta'].get('clocks') or {}).get('stopped')
    repo.select_variant(sid,original['id'],original['active_variant_id'],repo.get_save(sid)['revision'],True)
    fresh=Repository(repo.path)
    assert fresh.get_snapshot(sid)['world_state']==frozen
    for prose in ['На стекле проступил узор.', 'Узор засиял.']:
        assert play(fresh,sid,prose,json.dumps(dict(scene=dict(elapsed_minutes=0))))['status']=='saved'
    last=fresh.get_snapshot(sid)['world_state']
    assert last['meta']['world_time']==frozen['meta']['world_time']
    assert last['meta']['turn_id']==frozen['meta']['turn_id']+2
    for _ in range(3):
        fresh.rollback_last(sid)
    assert fresh.get_snapshot(sid)['world_state']==before


def test_form_assets_and_clocks_survive_portable_import_and_confirm(api):
    from test_workshop_portraits import image
    client, app = api
    draft = fixture()
    cid = draft['characters'][0]['id']
    actor = draft['world']['characters'][cid]
    actor.update(nature=nature(personal_rate='1/3'), forms={
        'earth':dict(name='Земной облик'), 'other':dict(name='Иной облик')},
        manifestation=dict(form_id='earth'))
    draft['world_clock']['clocks']=dict(stopped=True, actors={cid:'2/3'}, spaces={})
    url, saved = create(client, draft)
    path = url + f'/characters/{cid}/portraits'
    revision = saved['revision']
    assets = {}
    for form in ('earth','other'):
        uploaded = client.post(path, params=dict(revision=revision, settings=json.dumps(dict(form_id=form))),
                               content=image(), headers={'content-type':'image/png'})
        assert uploaded.status_code==200, uploaded.text
        revision = uploaded.json()['revision']
        listing = client.get(path+'?author=true').json()
        assets[form] = next(p['asset_id'] for p in listing['portraits'] if p['form_id']==form)
    assert client.get(path+'?author=false').json()['portrait']['asset_id']==assets['earth']
    assert client.get(path+'/assets/'+assets['other']).status_code==404
    assert client.get(path+'/assets/'+assets['other']+'?author=true').status_code==200
    saved = client.get(url+'?author=true').json()
    body=client.get(url+f"/export?version_id={saved['version_id']}&format=json").text
    wid=client.post('/api/workspaces',json={'name':'Перенос обликов'}).json()['id']
    clone_url=f'/api/workspaces/{wid}/draft'
    imported=client.post(clone_url+'/import',json=dict(revision=0,format='json',text=body))
    assert imported.status_code==200,imported.text
    clone=client.get(clone_url+'?author=true').json()
    reply=client.post(clone_url+'/confirm',json=dict(revision=clone['revision'],version_id=clone['version_id'],accept_warnings=True))
    assert reply.status_code==200, reply.text
    sid=reply.json()['save']
    world=app.state.repository.get_snapshot(sid)['world_state']
    assert world['meta']['clocks']==draft['world_clock']['clocks']
    assert world['characters'][cid]['nature']['personal_rate']=='1/3'
    path=f'/api/saves/{sid}/characters/{cid}/portraits'
    entries=world['characters'][cid]['portraits']
    assert {p['form_id'] for p in entries}==set(assets)
    for entry in entries:
        expected=200 if entry['form_id']=='earth' else 404
        assert client.get(path+'/assets/'+entry['asset_id']).status_code==expected


def test_local_time_and_history_for_ordinary_skip_and_calendar_only_lta():
    from backend.runtime_v3.time_skip import TimeSkipRequest, plan_skip
    from backend.runtime_v3.long_term import AdvanceRequest, run
    from test_reproduction import snap
    world=state()
    world['locations']['home']['space']=dict(rate='1/3')
    skipped=plan_skip(world,TimeSkipRequest(0,10080,'Неделя','manual'))
    ordinary=turn(world,dict(scene=dict(elapsed_minutes=skipped['elapsed_minutes']))).state
    ordinary=turn(ordinary,dict(scene=dict(elapsed_minutes=skipped['elapsed_minutes']))).state
    request=AdvanceRequest(amount=2,unit='weeks',max_llm_calls=0)
    advanced,batch,report=run(snap(world),request,config={'_extraction_contract':11,'_lta_contract':3})
    assert report['actual_target']==ordinary['meta']['world_time']==20160
    assert advanced['world_state']['meta']['clocks']==ordinary['meta']['clocks']
    assert projected_minute(ordinary,'actors','b')==6720
    world['meta']['clocks']=dict(spaces={},actors={},stopped=True)
    frozen,_,report=run(snap(world),request,config={'_extraction_contract':11,'_lta_contract':3})
    assert frozen['world_state']['meta']['world_time']==report['actual_target']==0
    assert report['requested_target']==20160 and report['interruption']['kind']=='time_stopped'


@pytest.mark.parametrize('resume', [False, True])
def test_lta4_dated_episodes_charge_old_space_and_accept_actions_during_world_pause(resume):
    from test_lta_intervals import run_interval
    from test_long_term_advance import fixture as initial
    from backend.runtime_v3.models import Location
    before = initial()
    state = before['world_state']
    state['locations']['home']['space'] = {'rate':'1/3'}
    state['locations']['beyond'] = Location(id='beyond', name='Этерия', space={'rate':'0'}).model_dump()
    original = deepcopy(before)
    moments = [3, 6, 6, 6, 9]
    lines = ['Переход в Этерию.', 'Ход времени замер.', 'Осталась видна улыбка.',
             'Появилась вторая тень.', 'Появился третий отблеск.']
    def occurrence(line):
        return dict(kind='occurrence',actor_ids=['b'],text=line)
    deltas = [
        dict(scene_steps=[dict(kind='movement',actor_ids=['b'],endpoint='beyond',text=lines[0])]),
        dict(scene_steps=[occurrence(lines[1])],clock_changes=[dict(stopped=True)]),
        dict(scene_steps=[occurrence(lines[2])],life_changes=[dict(id='b',manifestation=dict(visibility='partial',visible_part='улыбка'))]),
        dict(scene_steps=[occurrence(lines[3])],clock_changes=[dict(stopped=False)] if resume else []),
        dict(scene_steps=[occurrence(lines[4])])]
    stages = []
    def provide(stage, messages):
        stages.append(stage)
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[dict(offset_minutes=t,actor_ids=['b'],text=s) for t,s in zip(moments,lines)])
        return dict(coverage='interval',episodes=[dict(episode=i,delta=d) for i,d in enumerate(deltas,1)])
    after, history, report = run_interval(before, dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert before==original
    world=after['world_state']
    assert stages==['long_term_narrative','long_term_extraction'],report['diagnostics']
    assert world['characters']['b']['location_id']=='beyond',report['diagnostics']
    assert world['characters']['b']['manifestation']['visible_part']=='улыбка'
    assert world['knowledge']==state['knowledge']
    assert projected_minute(world,'actors','b')==1
    assert projected_minute(world,'spaces','beyond')==0
    end=report['actual_target']
    assert world['meta']['world_time']==end
    assert projected_minute(world,'actors','a')==Fraction(end,3)
    assert [r['minute'] for r in history['events'] if r['text'] in lines[1:]]==(
        [6,6,6,9] if resume else [6,6,6])
    if resume:
        assert end>=9 and not world['meta']['clocks']['stopped']
    else:
        assert end==6 and report['interruption']==dict(kind='time_stopped',minute=6)
    assert len(history['movements'])==1


def test_lta4_wishes_chronicle_and_chapter_grounding_share_the_observer_identity():
    from test_long_term_advance import fixture as initial
    from backend.runtime_v3.advance_wishes import threads
    from backend.runtime_v3.advance_chronicle import character_side
    from backend.runtime_v3.chapter_grounding import verify
    before=initial()
    s=before['world_state']
    s['locations']['home']['space']=dict(rate='1/3')
    s['characters']['b'].update(display_name='Элиария', true_name_fact_id='secret',
        public_identities={'earth':dict(display_name='Алиса',space_id='home')},
        forms={'veil':dict(name='Облик',apparent_age='На вид сорок лет')},manifestation=dict(form_id='veil'))
    s['camera']['present_character_ids']=['a','b']
    advance(s,9)
    assert threads(before,'Поговорить с Алисой.')[0]['actors']==['b']
    assert threads(before,'Поговорить с Элиарией.')[0]['actors']==[]
    card=next(c for c in before['character_cards'] if c['id']=='b')
    side,_=character_side(s,card,'a')
    assert (side['name'],side['age'])==('Алиса','На вид сорок лет')
    def verify_call(stage, messages, *args, **kwargs):
        source=json.loads(messages[-1]['content'])
        assert source['characters']['b']=='Алиса' and 'Элиария' not in str(source)
        assert source['canon']['local_time']['time']=='00:03' and source['canon']['time']['time']=='00:09'
        return [json.dumps(dict(location_id='home',present_ids=['a','b'],time_consistent=True,contradiction=False))]
    verify(verify_call,s,'Алиса вошла в комнату.')
    s['knowledge']['a:secret']=dict(actor_id='a',fact_id='secret',status='known')
    assert threads(before,'Поговорить с Элиарией.')[0]['actors']==['b']


def test_lta4_extraction_checkpoint_and_resume_preserve_fractional_clocks_and_canon():
    from backend.runtime_v3.long_term import run
    from backend.runtime_v3.long_term_agency import continuation_id
    from test_lta_output_budget import INTERVAL, NARRATIVE, EXTRACT, QUIET, QUIET_DELTA
    from test_long_term_advance import fixture as initial
    before = initial()
    state = before['world_state']
    state['locations']['home']['space'] = {'rate': '2/7'}
    state['characters']['b']['nature'] = nature(personal_rate='1/3')
    advance(state, 1)
    request = dict(amount=2, unit='weeks', max_llm_calls=2)
    def provide(stage, *args, **kwargs):
        return [QUIET if stage == NARRATIVE else QUIET_DELTA]
    expected, history, report = run(before, request, generate=provide, config=INTERVAL)
    assert report['actual_target'] == report['requested_target']
    checkpoints = []
    def checkpoint(snapshot, report):
        checkpoints.append(json.dumps(dict(snapshot=snapshot, report=report)))
    def timeout(stage, *args, **kwargs):
        if stage == EXTRACT:
            raise TimeoutError()
        return [QUIET]
    interrupted, _, partial = run(before, request, generate=timeout, config=INTERVAL, stage_checkpoint=checkpoint)
    assert partial['failure'] == dict(stage=EXTRACT, code='timeout')
    assert interrupted['world_state']['meta']['clocks'] == state['meta']['clocks']
    def extract(stage, *args, **kwargs):
        assert stage == EXTRACT
        return [QUIET_DELTA]
    restarted, recovered_history, _ = run(before, request, generate=extract, config=INTERVAL,
        recovered=json.loads(checkpoints[-1]), spent=1)
    resumed, resumed_history, _ = run(json.loads(json.dumps(interrupted)),
        dict(request, resume_id=continuation_id(interrupted, partial), max_llm_calls=1),
        generate=extract, config=INTERVAL)
    for result in (restarted, resumed):
        world = result['world_state']
        assert world['meta']['clocks'] == expected['world_state']['meta']['clocks']
        assert projected_minute(world, 'spaces', 'home') == Fraction(report['actual_target'] * 2, 7)
        assert world['characters'] == expected['world_state']['characters']
        assert world['knowledge'] == state['knowledge']
    for batch in (recovered_history, resumed_history):
        assert batch['events'] == history['events']
        assert batch['movements'] == history['movements']


def test_grouped_extraction_state_preserves_each_actors_canonical_fields():
    from backend.runtime_v3.context import extraction_state, grouped_extraction_state
    world = state()
    before = deepcopy(world)
    for i in range(12):
        world['characters'][str(i)] = dict(world['characters']['b'], id=str(i),
            situation='Одна и та же долгая ситуация.', capability_projection=dict(can_act=bool(i % 2)))
    source = deepcopy(world)
    compressed = grouped_extraction_state(world, 11)
    for group in compressed.pop('shared_character_fields'):
        for cid in group['character_ids']:
            assert not (compressed['characters'][cid].keys() & group['fields'].keys())
            compressed['characters'][cid].update(group['fields'])
    assert compressed == extraction_state(source, 11)
    assert world == source
    assert world['characters']['b'] == before['characters']['b']


def test_lta4_first_manifestation_can_create_a_new_being_without_a_social_role():
    from test_long_term_advance import fixture as initial
    from test_lta_intervals import run_interval
    before = initial()
    text = 'На ладони возникло живое эхо и заговорило.'
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(offset_minutes=3, actor_ids=['b', 'echo'], text=text)])
        delta = dict(scene_steps=[dict(kind='occurrence', actor_ids=['b', 'echo'], text=text)],
            promotions=[dict(id='echo', name='Живое эхо', evidence=text, fields={},
                             character=dict(nature=nature(creator_id='b')))])
        return dict(coverage='interval', episodes=[dict(episode=1, delta=delta)])
    result, history, report = run_interval(before, dict(amount=2, unit='weeks', max_llm_calls=2), provide)
    world = result['world_state']
    added = world['characters'].keys() - before['world_state']['characters'].keys()
    assert len(added) == 1, report['diagnostics']
    cid = added.pop()
    assert world['characters'][cid]['nature']['creator_id'] == 'b'
    assert any(cid in event['participants'] for event in history['events'])
    assert world['knowledge'] == before['world_state']['knowledge']
    assert world['objective_relations'] == before['world_state']['objective_relations']
