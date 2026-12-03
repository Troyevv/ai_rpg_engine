"""Offline regressions for an interval author and imperfect Extraction. No network or credentials."""
import json

import pytest

from backend.runtime_v3.advance_chronicle import build
from backend.runtime_v3.long_term import run
from backend.runtime_v3.selectors import ui_view
from lta_wishes_fixture import WISH, household
from test_long_term_advance import fixture
from test_long_term_agency import CONFIG


def run_interval(before, request, provider):
    return run(before, request, generate=lambda stage, messages, *a, **kw: [json.dumps(provider(stage, messages), ensure_ascii=False)],
               config=dict(CONFIG, _lta_contract=4, _lta_interval=True, _lta_recovery=True,
                           _wish_tracking=bool(request.get('wishes')), long_term_advance=request))


def test_three_years_desired_natural_multiple_dated_consequences_without_wish_claims():
    before = household(fixture())
    from backend.runtime_v3.models import Residence, Location
    before['world_state']['locations']['old_flat'] = Location(id='old_flat',name='Прежняя квартира').model_dump()
    before['world_state']['residences']['old_home'] = Residence(id='old_home',actor_id='sonya',location_id='old_flat').model_dump()
    meta = before['world_state']['meta']
    meta.update(world_time=1265)
    meta['calendar'].update(start_date='2026-07-10', start_minute=1265)
    request = dict(amount=3, unit='years', wish_mode='desired', autonomy='natural', event_mode='balanced', wishes=WISH)
    plan = [dict(line='Два дома', possibility='Обсудить общий адрес после взаимного выбора', depends_on=['w1'])]
    scenes = [dict(day=2, actor_ids=['sonya','ilya'], text='Соня и Илья согласились встречаться.'),
              dict(day=8, actor_ids=['sonya','ilya','murph'], depends_on=[1], text='Через несколько дней Соня перевезла вещи к Илье и Мёрф.')]
    targets = [dict(wish_id='w1', evidence=[dict(kind='relation',actor='ilya',target='sonya',value='partner')]),
               dict(wish_id='w2', evidence=[dict(kind='household',actor='sonya',target='flat',co_residents=['ilya','murph'])])]
    agency = dict(domains=['relationships'], choice='significant', conflicts_with_limits=False, assent_steps=['yes'])
    relation = dict(hero_agency=agency,
        scene_steps=[dict(id='yes', kind='interaction', actor_id='sonya', target_ids=['ilya'], outcome='completed', text='Соня согласилась встречаться.')],
        social_relation_changes=[dict(kind='partner',source_id='ilya',target_id='sonya',perceived_by=['ilya','sonya'])])
    home = dict(hero_agency=dict(domains=[],choice='external',conflicts_with_limits=False),
                residence_changes=[dict(actor_ids=['sonya'],location_id='flat',replaces='current',perceived_by=['ilya','sonya','murph'])])
    narrative_calls = []
    def provider(stage, messages):
        if stage == 'long_term_narrative':
            narrative_calls.append(messages)
            first = len(narrative_calls) == 1
            return dict(plan=plan, wish_dependencies={'w2':['w1']}, episodes=scenes if first else [], wish_targets=targets,
                        quiet_reason='' if first else 'Семья привыкла жить вместе и сохраняла сложившийся уклад.')
        if len(narrative_calls) == 1:
            return dict(coverage='interval', episodes=[dict(episode=1, delta=relation),dict(episode=2, delta=home)])
        return dict(coverage='quiet',episodes=[])
    after, history, report = run_interval(before, request, provider)
    assert report['actual_target'] == report['requested_target'], report['diagnostics']
    assert report['wish_threads'][1]['follows']==['w1']
    assert [w['complete'] for w in report['wish_threads']] == [True,True], report['diagnostics']
    state = after['world_state']
    assert state['residences']['old_home']['status']=='closed'
    assert {r['actor_id'] for r in state['residences'].values() if r['status']=='active' and r['location_id']=='flat'} == {'ilya','murph','sonya'}
    assert any(r['kind']=='partner' and r['since']==1265+2*1440 for r in state['objective_relations'].values())
    assert any(r['actor_id']=='sonya' and r['since']==1265+8*1440 for r in state['residences'].values())
    book = build(before, after, [history])
    assert [w['status'] for w in book['wishes']] == ['fulfilled','fulfilled']
    assert len(narrative_calls)>1 and 'Соня согласилась встречаться' in str(narrative_calls[1])
    assert report['story_plan'][0]['line']=='Два дома'
    assert report['story_plan'][0]['possibility']==plan[0]['possibility']
    assert 'Обсудить общий адрес' not in json.dumps(book,ensure_ascii=False)
    assert 'Обсудить общий адрес' not in json.dumps(ui_view(after, history),ensure_ascii=False)


def test_independent_career_and_education_survive_invalid_and_dependent_episodes():
    before = fixture()
    request = dict(amount=2, unit='weeks', autonomy='natural', max_llm_calls=2)
    plan = [dict(line='Учебная мастерская', actor_ids=['a','b'])]
    scenes = [dict(day=0, actor_ids=['a'], text='Мастер поступил на обучение.'),
              dict(day=1, actor_ids=['a'], text='Мастер описал переезд по несуществующему адресу.'),
              dict(day=2, actor_ids=['a'], depends_on=[2], text='Он начал преподавать уже на новом месте.'),
              dict(day=2, actor_ids=['b'], text='В другом квартале сосед открыл переплётную мастерскую.'),
              dict(day=999, actor_ids=['b'], text='За пределами выбранного времени.')]
    external = dict(domains=[], choice='external', conflicts_with_limits=False)
    payloads = [dict(hero_agency=dict(external,domains=['career'],choice='significant'),
                     role_changes=[dict(actor_id='a',kind='education',title='Ученик гончара',perceived_by=['a'])]),
                dict(hero_agency=external, residence_changes=[dict(actor_ids=['a'],location_id='absent')]),
                dict(hero_agency=external, role_changes=[dict(actor_id='a',kind='employment',title='Учитель')]),
                dict(role_changes=[dict(actor_id='b',kind='employment',title='Переплётчик',perceived_by=['b'])]), {}]
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=plan, episodes=scenes)
        return dict(episodes=[dict(episode=i,delta=d) for i,d in enumerate(payloads,1)],coverage='interval')
    after, hist, report = run_interval(before, request, provide)
    assert {'Ученик гончара','Переплётчик'} == {r['title'] for r in after['world_state']['roles'].values()}
    assert {d['code'] for d in report['diagnostics']} >= {
        'episode_dependency_unconfirmed', 'episode_outside_window','residence_transition_invalid'}
    book = build(before, after, [hist])
    assert any(r['label']=='Ученик гончара' for r in book['timeline'])
    assert 'Переплётчик' not in json.dumps(book,ensure_ascii=False)


def test_isolated_scene_cannot_advance_several_months_even_when_dated_at_the_endpoint():
    from backend.runtime_v3.models import ScheduledEvent
    before = fixture()
    state = before['world_state']
    start = state['meta']['world_time']
    state['meta']['calendar'].update(start_date='2026-07-10', start_minute=start)
    state['scheduled_events']['delivery'] = ScheduledEvent(
        id='delivery', description='Заказ мастерской', character_ids=['b'],
        due_minute=start + 137*1440, commitment=True).model_dump()

    def provide(stage, messages):
        if stage=='long_term_narrative':
            current = next(m['content'] for m in messages if m['content'].startswith('Текущий ввод\n'))
            window = json.loads(json.loads(current.split('\n', 1)[1])['player_input'].splitlines()[0])
            assert window['minutes'] == 137*1440
            return dict(plan=[dict(line='Продолжение заказа')], episodes=[dict(day=137, actor_ids=['b'],
                        text='Дежурная закрыла мастерскую и пошла домой.')])
        return dict(coverage='isolated_scene',episodes=[dict(episode=1, delta={})])
    after, _, report = run_interval(before, dict(amount=3,unit='years',max_llm_calls=2), provide)
    assert report['review_reason']=='isolated_scene'
    assert report['stop_reason']=='story_review' and report['resumable'] and not report['periods']
    assert after['world_state']['meta']['world_time']==before['world_state']['meta']['world_time']
    assert report['llm_calls']==2


def test_witnessed_alternative_explains_desired_outcome_without_creating_partnership():
    before = household(fixture())
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=[dict(line='Дружба после разговора')],episodes=[dict(day=1,actor_ids=['sonya','ilya'],
                text='После обсуждений Соня предложила остаться друзьями. Илья услышал её ответ.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            hero_agency=dict(domains=[],choice='external',conflicts_with_limits=False),
            scene_steps=[dict(id='answer',kind='occurrence',actor_ids=['sonya','ilya'],witnesses=['ilya'],
                              text='Соня попросила остаться друзьями.')],
            wish_outcomes=[dict(wish_id='w1',status='unfulfilled',obstacle='declined',
                                evidence=[dict(kind='event',value='answer')])]))])
    after, history, report = run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2,autonomy='natural',
        wish_mode='desired',wishes='Илья и Соня начинают встречаться.'),provide)
    assert report['wish_threads'][0]['obstacle']['kind']=='declined'
    assert all(r['kind']!='partner' for r in after['world_state']['objective_relations'].values())
    wish = build(before,after,[history])['wishes'][0]
    assert wish['status']=='unfulfilled' and 'друзьями' in wish['reason']


def test_npc_departure_removes_stale_arrival_cast_without_moving_player():
    from backend.runtime_v3.models import Location
    before = fixture()
    state = before['world_state']
    state['locations']['studio'] = Location(id='studio', name='Мастерская').model_dump()
    state['camera']['present_character_ids']=['a','b']
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=[dict(line='Работа в мастерской')],episodes=[dict(day=1,actor_ids=['b'],
                        text='Сосед переехал работать в студию и оставался там до конца недели.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(scene_steps=[
            dict(kind='movement',id='trip',actor_ids=['b'],assertion='completed_arrival',endpoint='studio',text='Сосед добрался до студии.')]))])
    after, _, report = run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert after['world_state']['characters']['b']['location_id']=='studio', report['diagnostics']
    camera = after['world_state']['camera']
    assert camera['location_id']=='home' and camera['present_character_ids']==['a']


@pytest.mark.parametrize('event_mode',['predictable','balanced','unpredictable','fateful'])
@pytest.mark.parametrize('autonomy',['player_controlled','natural','full'])
def test_interval_delegation_all_settings(autonomy, event_mode):
    before = fixture()
    request = dict(amount=2,unit='weeks',autonomy=autonomy,event_mode=event_mode,max_llm_calls=2)
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[dict(line='Новая профессия')],episodes=[dict(day=2,actor_ids=['a'],
                        text='После знакомства с мастерами герой записался на курсы.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            hero_agency=dict(domains=['career'],choice='significant',conflicts_with_limits=False),
            role_changes=[dict(actor_id='a',kind='education',title='Курсы керамики',perceived_by=['a'])]))])
    after, _, report = run_interval(before,request,provide)
    assert report['request']['event_mode']==event_mode
    if autonomy=='player_controlled':
        assert report['awaiting_decision'] and report['actual_target']==2*1440
        assert not after['world_state']['roles']
    else:
        assert not report['interruption']
        assert any(r['actor_id']=='a' and r['title']=='Курсы керамики' for r in after['world_state']['roles'].values())


def test_legacy_home_requires_disclosed_canonical_address_to_confirm_household():
    from types import SimpleNamespace
    from backend.runtime_v3 import advance_wishes
    from backend.runtime_v3.models import Fact, Residence
    before = household(fixture())
    state = before['world_state']
    for cid in ('murph','ilya'):
        state['residences'][cid]['fact_id']=None
        state['facts']['home-'+cid]['claim']=dict(subject_id=cid,predicate='residence',value='flat',scope='')
    import copy
    after = copy.deepcopy(state)
    after['facts']['move']=Fact(id='move',text='Соня переехала.',character_ids=['sonya']).model_dump()
    after['residences']['new']=Residence(id='new',actor_id='sonya',location_id='flat',fact_id='move').model_dump()
    w = advance_wishes.threads(before,WISH)[1]
    advance_wishes.bind_targets([w],[dict(wish_id=w['id'],evidence=[dict(kind='household',actor='sonya',
                                target='flat',co_residents=['ilya','murph'])])],state)
    advance_wishes.record([w],[],state,SimpleNamespace(state=after,history={'events':[]}),1,'period',False)
    assert w['complete']
    report = dict(interval_contract=True,wish_threads=[w])
    status = lambda known: advance_wishes.public_results(report,after,set(known),{})[0]['status']
    assert status(['move','home-ilya'])=='partial'
    assert status(['move','home-ilya','home-murph'])=='fulfilled'


def test_missing_reciprocity_does_not_erase_an_independent_npc_career_in_same_episode():
    before = household(fixture())
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=[dict(line='Курсы музея')],episodes=[dict(day=1,actor_ids=['ilya','sonya','murph'],
                text='Соня обдумывала приглашение на свидание. В этот же день в музее приняли Мёрф на курсы.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            hero_agency=dict(domains=['relationships'],choice='significant',conflicts_with_limits=False,assent_steps=[]),
            social_relation_changes=[dict(source_id='ilya',target_id='sonya',kind='partner')],
            role_changes=[dict(actor_id='murph',kind='education',title='Курсы музея',perceived_by=['murph'])]))])
    after, _, report = run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert all(r['kind']!='partner' for r in after['world_state']['objective_relations'].values())
    assert any(r['title']=='Курсы музея' for r in after['world_state']['roles'].values())
    assert any(d['code']=='lta_npc_assent_missing' and d['episode']==1 and d['period_id'] for d in report['diagnostics'])


@pytest.mark.parametrize('first_answer_has_assessment', [False, True])
def test_period_accepts_dated_episode_and_assessment_returned_beside_delta(first_answer_has_assessment):
    """Shape of the real three-call stop, with an unrelated cast and no private prose."""
    from backend.runtime_v3.models import Thread
    before = fixture()
    before['world_state']['threads']['gathering'] = Thread(
        id='gathering', description='Подготовка встречи', character_ids=['a','b'], state='Подготовка').model_dump()
    scene = dict(offset_minutes=30, actor_ids=['a','b'], text='Гость гордится поручением. Подготовка встречи завершилась.')
    delta = dict(scene=dict(situation='Встреча началась.', elapsed_minutes=45),
                 character_changes=[dict(id='b', emotion='гордость', evidence='Гость получил поручение.')],
                 thread_changes=[dict(id='gathering', state='Подготовка завершилась.', relevance=0.9)])
    assessment = dict(domains=[], choice='routine', conflicts_with_limits=False, assent_steps=[])
    calls = []
    def provide(stage, messages):
        calls.append(stage)
        if stage == 'long_term_narrative':
            return dict(plan=['Встреча'], episodes=[scene])
        schema = json.loads(next(m['content'] for m in messages if m['content'].startswith('JSON Schema\n')).split('\n',1)[1])
        fields = schema['properties']['episodes']['items']['properties']['delta']['properties']
        assert fields['scene']['properties']['elapsed_minutes']['const'] == 0
        assert 'hero_agency' in fields
        entry = dict(episode=1, delta=delta)
        if first_answer_has_assessment or stage == 'long_term_repair':
            entry['hero_agency'] = assessment
        return dict(coverage='interval', episodes=[entry])
    after, history, report = run_interval(before, dict(amount=2,unit='weeks',max_llm_calls=12,autonomy='natural'), provide)
    assert after['world_state']['characters']['b']['emotion'] == 'гордость', report['diagnostics']
    assert after['world_state']['threads']['gathering']['state'] == 'Подготовка завершилась.'
    assert len(report['periods']) == 1 and report['actual_target'] == report['requested_target']
    assert report['periods'][0]['episodes'][0]['minute'] == report['start'] + 30
    assert calls == ['long_term_narrative','long_term_extraction'] + ([] if first_answer_has_assessment else ['long_term_repair'])
    assert report['coverage']['rejected_causes'] == 0
    assert not build(before, after, [history])['rejected']


def test_conflicting_assessments_do_not_authorize_episode_or_block_independent_episode():
    scene = dict(day=0,actor_ids=['a'],text='Мастер рассматривает предложение сменить профессию.')
    independent = dict(day=1, actor_ids=['b'], text='Сосед устроился на работу реставратором.')
    def provide(stage, _):
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[scene, independent])
        external = dict(domains=[],choice='routine',conflicts_with_limits=False)
        return dict(coverage='interval', episodes=[
            dict(episode=1, hero_agency=external, delta=dict(hero_agency=dict(external,conflicts_with_limits=True),
                 role_changes=[dict(actor_id='a',kind='employment',title='Охранник')])),
            dict(episode=2, delta=dict(role_changes=[dict(actor_id='b',kind='employment',title='Реставратор')]))])
    after, _, report = run_interval(fixture(), dict(amount=2,unit='weeks',max_llm_calls=2,autonomy='natural'), provide)
    assert {r['title'] for r in after['world_state']['roles'].values()} == {'Реставратор'}
    assert any(d.get('code')=='conflicting_episode_agency' for d in report['diagnostics'])


@pytest.mark.parametrize('mode', ['desired', 'authored'])
def test_two_quiet_periods_revisit_desired_or_pause_authored_line(mode):
    before = household(fixture())
    author_prompts = []
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            author_prompts.append(messages[-1]['content'])
            return dict(plan=['Общая жизнь'], episodes=[], quiet_reason='Герои продолжали учиться в разных городах.')
        return dict(coverage='quiet',episodes=[])
    after, history, report = run_interval(before, dict(amount=3,unit='years',wishes=WISH,wish_mode=mode,
                                                     autonomy='natural',max_llm_calls=12),provide)
    book = build(before, after, [history])
    if mode == 'authored':
        assert report['llm_calls'] == 4 and len(report['periods']) == 2
        assert book['review_reason'] == ui_view(after,history)['last_long_term_advance']['review_reason'] == 'authored_stalled'
    else:
        assert len(report['periods']) > 2 and 'revisit_wishes' in author_prompts[2]
        assert book['stop'] != 'story_review' and not any(w['complete'] for w in report['wish_threads'])


def test_unconfirmed_first_period_reports_actual_review_reason_at_three_of_twelve():
    before = fixture()
    def provide(stage, _):
        if stage == 'long_term_narrative':
            return dict(plan=['Совместная работа'],episodes=[dict(day=1,actor_ids=['a'],text='Герой обсудил работу.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(scene=dict(elapsed_minutes=45)))])
    after, history, report = run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=12),provide)
    assert (report['llm_calls'], report['max_llm_calls'], report['periods']) == (3,12,[])
    assert report['actual_target'] == report['start'] and report['resumable']
    assert build(before,after,[history])['review_reason'] == 'unconfirmed_episodes'
    assert ui_view(after,history)['last_long_term_advance']['review_reason'] == 'unconfirmed_episodes'


@pytest.mark.parametrize('mode,operation,significance,pauses', [
    ('natural','replace','major',True), ('natural','replace',None,True),
    ('natural','replace','routine',False), ('natural','close','major',True),
    ('natural','dismiss','major',False), ('full','replace','major',False),
    ('player_controlled','replace','routine',True),
])
def test_career_decision_at_interval_boundary(mode, operation, significance, pauses):
    from backend.runtime_v3.models import NarrativeRole
    before = fixture()
    before['world_state']['roles']['job'] = NarrativeRole(id='job',actor_id='a',kind='employment',title='Учитель').model_dump()
    proposal = dict(actor_id='a',kind='employment',title='Новая работа',replaces='current') if operation=='replace' else dict(id='job',status='closed')
    if operation=='dismiss':
        proposal.update(transition='external',decision_actor_id='b')
    if significance:
        proposal['significance'] = significance
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['a','b'],text='В мастерской обсудили дальнейшую работу героя.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(role_changes=[proposal],
                    hero_agency=dict(choice='external',domains=[],conflicts_with_limits=False)))])
    after, history, report = run_interval(before,dict(amount=1,unit='months',autonomy=mode,max_llm_calls=2),provide)
    assert bool(report.get('interruption')) == pauses, report['diagnostics']
    assert after['world_state']['roles']['job']['status'] == ('active' if pauses else 'closed')
    if pauses:
        assert report['interruption']['kind']=='hero_decision' and report['decisions'][-1]['domains']==['career']
        assert not any(r.get('kind')=='roles' for r in history['state_changes'])


def test_resume_can_refine_unknown_relation_kind_only_for_the_original_pair():
    from types import SimpleNamespace
    from backend.runtime_v3 import advance_wishes

    before = household(fixture())
    state = before['world_state']
    wish = advance_wishes.threads(before, WISH)[0]
    def relation(a, b, value):
        return advance_wishes.Evidence(kind='relation', actor=a, target=b, value=value).model_dump()
    def declare(*refs):
        advance_wishes.bind_targets([wish], [dict(wish_id=wish['id'], evidence=list(refs))], state)

    unknown = relation('ilya','sonya','romantic_relationship')
    # Previously saved author plans bound both directions even for a symmetric relation.
    legacy = [unknown, relation('sonya','ilya','romantic_relationship')]
    declare(*legacy)
    wish['targets'] = json.loads(json.dumps(wish['targets']))
    assert wish['targets'] == legacy
    declare(relation('ilya','murph','friend'))
    declare(relation('ilya','sonya','spouse'), relation('ilya','sonya','partner'))
    assert wish['targets'] == legacy
    declare(relation('ilya','sonya','partner'))
    declare(relation('ilya','sonya','spouse'))
    assert [r['value'] for r in wish['targets']] == ['partner', 'partner']
    advance_wishes.record([wish], [], state, SimpleNamespace(state=state,history={'events':[]}), 1, 'period', False)
    assert not wish['complete'] and not wish['proofs']
