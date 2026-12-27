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


def test_period_recall_uses_recent_known_results_and_current_thread_state():
    from backend.runtime_v3.long_term_interval import period_recall
    state = dict(knowledge={'b:book': dict(status='known'), 'c:note': dict(status='known')})
    news = dict(text='Выбрали снимок для обложки.', fact_id='book', recipients={'b': 'known'})
    note = dict(text='Записка осталась у соседа.', fact_id='note', recipients={'c': 'known'})
    confirmed = [dict(text='Закончили альбом.'), dict(claims=[news, news, note])]
    threads = [dict(description='Купить бумагу.', state='Найти типографию.')]
    query = period_recall('Подарок', confirmed, threads, state, 'b')
    assert query.splitlines() == ['Подарок', 'Закончили альбом.', news['text'], 'Найти типографию.']
    state['knowledge'].pop('b:book')
    assert news['text'] not in period_recall('', confirmed, [], state, 'b')


def test_period_references_bind_the_same_promoted_character_in_both_audiences():
    from backend.runtime_v3.long_term_promotions import remap_references
    row = dict(perceived_by=['b', 'guest', 'c'], agreed_by=['b', 'guest'], text='guest')
    assert remap_references(row, {'guest':'person'}) == dict(
        perceived_by=['b', 'person', 'c'], agreed_by=['b', 'person'], text='guest')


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


@pytest.mark.parametrize('failed',[False,True])
def test_zero_reference_to_first_episode_keeps_the_dependency(failed):
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=['Работа'],episodes=[
                dict(day=1,actor_ids=['b'],text='Сосед стал реставратором.'),
                dict(day=2,actor_ids=['b'],text='Сосед стал также преподавать.',depends_on=[0])])
        first = dict(role_changes=[dict(actor_id='b',kind='employment',title='Реставратор')])
        if failed:
            first = dict(residence_changes=[dict(actor_ids=['b'],location_id='missing')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=first),dict(episode=2,delta=dict(
            role_changes=[dict(actor_id='b',kind='employment',title='Учитель')]))])
    after,_,report=run_interval(fixture(),dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert any(r['code']=='first_episode_index_normalized' for r in report['diagnostics'])
    assert any(r['title']=='Учитель' for r in after['world_state']['roles'].values()) is not failed


@pytest.mark.parametrize('bad_dependency', [False, True])
def test_first_episode_self_reference_cannot_discard_the_chain(bad_dependency):
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[
                dict(day=0, actor_ids=['b'], text='Сосед стал реставратором.', depends_on=[1]),
                dict(day=2, actor_ids=['b'], text='Сосед стал преподавать.', depends_on=[1])])
        return dict(coverage='interval', episodes=[
            dict(episode=1, depends_on=[2] if bad_dependency else [], delta=dict(
                role_changes=[dict(actor_id='b', kind='employment', title='Реставратор')])),
            dict(episode=2, depends_on=[1], delta=dict(
                role_changes=[dict(actor_id='b', kind='employment', title='Учитель')]))])
    after, _, report = run_interval(fixture(), dict(amount=2, unit='weeks', autonomy='natural', max_llm_calls=2), provide)
    assert any(r['code']=='first_episode_self_reference_omitted' for r in report['diagnostics'])
    assert any(r['title']=='Учитель' for r in after['world_state']['roles'].values()) is not bad_dependency


@pytest.mark.parametrize('days,author,extracted,accepted', [
    ([2,14,28], [14], [2], True), ([2,14,28], [2], [14], True),
    ([2,14,28], [14], [1], False), ([14,14,28], [14], [1], False),
    ([2,14,28], [14], [], False)])
def test_dependency_day_needs_unambiguous_confirmation(days, author, extracted, accepted):
    from backend.runtime_v3.long_term_interval import reconcile_episode_dependencies
    deps = reconcile_episode_dependencies([dict(day=d) for d in days], 3, author, extracted, [])
    assert (set(deps) == {2}) is accepted


@pytest.mark.parametrize('label,ordinal,accepted',[('Письмо',1,True),('Другое',1,False),('Письмо',9,False)])
def test_plan_line_with_extracted_episode_reference(label,ordinal,accepted):
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[dict(line='Письмо')],episodes=[
                dict(day=0,actor_ids=['b'],text='Пришло письмо.'),
                dict(day=1,actor_ids=['b'],text='Прочитал письмо.',depends_on=[label])])
        return dict(coverage='interval',episodes=[
            dict(episode=1,delta=dict(scene=dict(situation='Письмо пришло.'))),
            dict(episode=2,depends_on=[ordinal],delta=dict(scene=dict(situation='Письмо прочитано.')))])
    _,_,report=run_interval(fixture(),dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert bool(report['unresolved']) is not accepted
    if accepted:
        assert report['accepted_memory'][-1]['text']=='Письмо прочитано.'


def test_period_uses_repeated_unambiguous_day_references_without_renumbering_valid_ordinals():
    from backend.runtime_v3.long_term_interval import repeated_day_references, reconcile_episode_dependencies
    scenes = [dict(day=d, depends_on=refs) for d, refs in
              [(0, []), (4, []), (8, [4]), (12, [8]), (14, [4])]]
    refs = repeated_day_references(scenes, {3:[4], 4:[8], 5:[4]})
    assert refs == {(3,4):2, (4,8):3}
    assert set(reconcile_episode_dependencies(scenes,3,[4],[4],[],day_refs=refs)) == {2}
    assert set(reconcile_episode_dependencies(scenes,5,[4],[4],[],day_refs=refs)) == {4}
    assert not repeated_day_references(scenes, {3:[4],4:[]})


@pytest.mark.parametrize('bad', [False, True])
def test_self_reference_is_redundant_only_if_prior_episodes_succeeded(bad):
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, actor_ids=['b'], text='Поездка.'),
                dict(day=1, actor_ids=['b'], text='Работа.', depends_on=[2]),
                dict(day=2, actor_ids=['b'], text='Занятия.', depends_on=[2])])
        first = dict(scene=dict(situation='Поездка.'))
        if bad:
            first['residence_changes'] = [dict(actor_id='b',location_id='absent')]
        return dict(coverage='interval', episodes=[dict(episode=1,delta=first),
            dict(episode=2,delta=dict(scene=dict(situation='Работа.'))),
            dict(episode=3,delta=dict(role_changes=[dict(actor_id='b',kind='education',title='Курсы')]))])
    after,_,report = run_interval(fixture(),dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert bool(report['unresolved']) is bad
    assert any(r['title']=='Курсы' for r in after['world_state']['roles'].values()) is not bad


def test_dated_meeting_creates_new_participant_without_inventing_a_job():
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=['Ремонт лодки'],episodes=[dict(day=1,actor_ids=['b','guest'],
                        text='Николай попросил соседа посмотреть мотор.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            promotions=[dict(id='guest',name='Николай')],
            scene_steps=[dict(kind='interaction',actor_id='guest',target_ids=['b'],
                              outcome='completed',text='Николай обратился за помощью.')]))])
    before=fixture()
    after,batch,report=run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    new=set(after['world_state']['characters'])-set(before['world_state']['characters'])
    assert len(new)==1,report['diagnostics']
    assert any(new <= set(e['participants']) for e in batch['events'])
    assert after['world_state']['roles']==before['world_state']['roles']


def test_extraction_calendar_crosses_midnight_and_does_not_move_invalid_days():
    from backend.runtime_v3.long_term_interval import episode_source
    state = fixture()['world_state']
    state['meta']['calendar'].update(start_date='2026-12-31',start_minute=1380)
    def source(**fields):
        return episode_source(dict(text='Смена', **fields),1,state,1380,2880,11)
    assert source(day=0,offset_minutes=61)['episode_date']=='2027-01-01'
    assert source(offset_minutes=1500)['episode_time']=='00:00'
    assert 'episode_time' not in source(day=1)
    assert 'episode_date' not in source(day=2)
    assert 'episode_date' not in source(day=0,offset_minutes=1500)


def test_calendar_episode_uses_wall_time_for_both_extraction_and_persistence():
    from backend.runtime_v3.calendar import current_time
    before=fixture()
    state=before['world_state']
    state['meta'].update(world_time=1340)
    state['meta']['calendar'].update(start_date='2030-09-03',start_minute=1340)
    def provide(stage, messages):
        if stage=='long_term_narrative':
            assert 'YYYY-MM-DD' in messages[0]['content']
            return dict(plan=[],episodes=[dict(date='2030-09-04',time='9:00',actor_ids=['b'],text='Первая смена.')])
        assert any('Действующие занятия к началу периода' in m['content'] for m in messages)
        assert any('observed_roles' in m['content'] for m in messages)
        content = next(m['content'] for m in messages if m['content'].startswith('completed_narrative\n'))
        source, = json.loads(json.loads(content.split('\n',1)[1]))['episodes']
        assert (source['episode_date'],source['episode_time'])==('2030-09-04','09:00')
        assert source['episode_weekday']=='среда'
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Первая смена.')]))])
    after,h,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    stamp=current_time(after['world_state'],h['events'][0]['minute'])
    assert (stamp['date'],stamp['time'])==('2030-09-04','09:00')


def test_full_period_delivery_uses_clock_even_without_a_separate_pregnancy_receipt():
    from test_reproduction import conceive, snap
    before = snap(conceive().state)
    pregnancy, = before['world_state']['pregnancies'].values()
    child, = pregnancy['children']
    assert 'a:'+pregnancy['fact_id'] not in before['world_state']['knowledge']
    note = 'В полночь родился ребёнок.'
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            direction = json.loads(messages[-1]['content'].split('\n',1)[1])['player_input']
            assert child['id'] in direction and '2026-01-02' in direction
            assert '"sex":"'+child['sex']+'"' in direction
            return dict(plan=[], episodes=[dict(date='2026-01-02', time='00:00', text=note)])
        delta = dict(hero_agency=dict(domains=[], choice='external', conflicts_with_limits=False),
                     scene_steps=[dict(id='delivery', kind='occurrence', actor_ids=['a'], text=note)],
                     births=[dict(pregnancy_id=pregnancy['id'], source_event_id='delivery', assertion='birth_completed')])
        return dict(coverage='interval', episodes=[dict(episode=1, delta=delta)])
    after, _, report = run_interval(before, dict(amount=2, unit='weeks', autonomy='full', max_llm_calls=2), provide)
    world = after['world_state']
    assert world['pregnancies'][pregnancy['id']]['birth_minute'] == pregnancy['due_minute'], report['diagnostics']
    assert world['characters'][child['id']]['birth_date'] == '2026-01-02'
    assert 'c:'+pregnancy['fact_id'] not in world['knowledge']


def test_delivery_episode_date_is_preserved_instead_of_the_estimated_deadline():
    from backend.runtime_v3.calendar import current_time
    from test_reproduction import conceive, snap, state
    initial = state()
    initial['reproduction_policy']['gestation_days'] = 280
    before = snap(conceive(initial).state)
    world = before['world_state']
    pregnancy, = world['pregnancies'].values()
    child, = pregnancy['children']
    due = pregnancy['due_minute']
    world['meta']['world_time'] = due - 5*1440
    actual = due - 3*1440 + 255
    day = current_time(world,actual)['date']
    delivered = False
    def provide(stage, messages):
        nonlocal delivered
        if delivered:
            if stage == 'long_term_narrative':
                return dict(plan=[], episodes=[], quiet_reason='Семья отдыхает после родов.')
            return dict(coverage='quiet', episodes=[])
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(date=day,time='04:15',actor_ids=['a',child['id']],text='Родился ребёнок.')])
        delivered = True
        delta = dict(hero_agency=dict(domains=[],choice='external',conflicts_with_limits=False),
                     sex_observations=[dict(child_id=child['id'],sex=child['sex'],perceived_by=['a'])],
                     births=[dict(pregnancy_id=pregnancy['id'], assertion='birth_completed',
                                  perceived_by=['a'], evidence='Родился ребёнок.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=delta)])
    after,_,report = run_interval(before,dict(amount=2,unit='weeks',autonomy='full',max_llm_calls=12),provide)
    result = after['world_state']
    process = result['pregnancies'][pregnancy['id']]
    assert process['birth_minute'] == actual and process['due_minute'] == due, report['diagnostics']
    assert result['characters'][child['id']]['birth_date'] == day
    assert result['knowledge']['a:'+pregnancy['sex_fact_ids'][child['id']]]['status'] == 'known'
    assert 'b:'+pregnancy['sex_fact_ids'][child['id']] not in result['knowledge']
    assert not report['unresolved'], report['diagnostics']
    assert result['scheduled_events'][pregnancy['id']]['status'] == 'resolved'
    assert not report['interruption'] and report['actual_target'] == report['requested_target']
    assert {e['since'] for e in result['objective_relations'].values() if e['target_id']==child['id']} == {actual}


def test_internal_cut_keeps_evening_on_the_last_day_of_a_long_period():
    from backend.runtime_v3.long_term import destination, period_budget, AdvanceRequest
    from backend.runtime_v3.calendar import current_time
    before = fixture()
    state = before['world_state']
    state['meta'].update(world_time=963)
    state['meta']['calendar'].update(start_minute=963,start_date='2053-08-02')
    request = dict(amount=18, unit='years', autonomy='full', max_llm_calls=2)
    target = destination(before,AdvanceRequest.model_validate(request))
    count,_ = period_budget(before,963,target,dict(CONFIG,_lta_interval=True))
    cut = 963 + (target-963+count-1)//count
    day = current_time(state,cut)['date']
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[dict(date=day,time='23:59',text='Семья зажгла свечи.',actor_ids=['b'])])
        step = dict(kind='occurrence',actor_ids=['b'],text='Семья зажгла свечи.')
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(scene_steps=[step]))])
    _,history,report = run_interval(before,request,provide)
    assert history['events'][0]['minute'] == cut//1440*1440+1439 == report['actual_target']
    assert report['requested_target']==target


def test_author_calendar_includes_weekday_of_partial_final_day_and_ages():
    from backend.runtime_v3.long_term_calendar import episode_calendar
    state = fixture()['world_state']
    state['meta'].update(world_time=1380)
    state['meta']['calendar'].update(start_minute=1380,start_date='2032-01-01')
    state['characters']['a'].update(birth_date='2030-06-02')
    state['characters']['b'].update(birth_date='1992-06-29',life_status='dead')
    state['characters']['c'].update(birth_date='2024-02-29')
    ref = episode_calendar(state,1380,202*1440+12,{'a','b','c'})
    assert 21 in ref['days']['2032-07']['среда']
    assert 29 in ref['days']['2032-02']['воскресенье']
    assert 3 in ref['days']['2032-06']['четверг']
    assert ref['birthdays']=={'a':{'2032-06-02':2}, 'c':{'2032-02-29':8}}
    assert ref['ages']['a']==dict(start=1,end=2)
    span = episode_calendar(state,1380,800*1440,{'a'})
    assert sum(len(days) for month in span['days'].values() for days in month.values()) == 801
    assert span['birthdays']['a']=={'2032-06-02':2, '2033-06-02':3}
    state['meta']['calendar'].update(start_weekday=1, start_date='2032-01-30',
                                     profile=dict(system='custom', month_lengths=[30]*12,weekday_names=['А','Б','В']))
    custom = episode_calendar(state,1380,1450,{'a'})
    assert custom['days']=={'2032-01':{'Б':[30]},'2032-02':{'В':[1]}}


def test_author_relative_days_use_civil_calendar_and_keep_explicit_dates():
    from backend.runtime_v3.long_term_interval import resolve_relative_dates
    state = fixture()['world_state']
    raw = [dict(date='2040-02-16'), dict(after_episode=1, after_days=14, time='09:00'),
           dict(after_episode=2, after_days=2), dict(date='2040-03-08', after_episode=3, after_days=1),
           dict(after_episode=9, after_days=2)]
    result = resolve_relative_dates(raw, state)
    assert [row.get('date') for row in result] == ['2040-02-16','2040-03-01','2040-03-03','2040-03-08',None]
    assert result[1]['time']=='09:00' and 'date' not in raw[1]


def test_civil_dates_work_with_custom_months_and_unfinished_last_days():
    from backend.runtime_v3.long_term_interval import dated_offset, episode_source
    state=fixture()['world_state']
    state['meta']['calendar'].update(start_date='2028-01-30',start_minute=1340,
                                    profile=dict(system='custom',month_lengths=[30]*12))
    # The next day in this world belongs to the next month.
    assert dated_offset(dict(date='2028-02-01',time='00:15'),state,1340,1500,11)==115
    source = episode_source(dict(date='2028-02-01', text='Продолжили работу.'),1,state,1340,1500,11)
    assert source['episode_date']=='2028-02-01' and 'episode_time' not in source
    assert 'episode_date' not in episode_source(dict(date='2028-02-02'),1,state,1340,1500,11)


def test_period_search_uses_the_request_and_confirmed_memory_without_protocol(monkeypatch):
    from backend.runtime_v3.semantic import Retrieval
    queries = []
    frames = []
    directions = []
    def retrieve(snapshot, history, query):
        queries.append(query)
        return Retrieval()
    monkeypatch.setattr('backend.runtime_v3.semantic.retrieve', retrieve)
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            assert 'max_day' in messages[-1]['content']
            directions.append(messages[-1]['content'])
            current = next(m['content'] for m in messages if m['content'].startswith('Текущее состояние / GM-only\n'))
            frames.append(json.loads(current.split('\n',1)[1])['camera'].get('situation'))
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['b'],text='Сосед нашёл жетон.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Сосед нашёл жетон.')]))])
    reason = 'Что стало с подарком прошлой осени?'
    before = fixture()
    before['world_state']['camera']['situation'] = 'Ждём за столом.'
    for actor in before['world_state']['characters'].values():
        actor['situation'] = 'Ждём за столом.'
    run_interval(before,dict(amount=4,unit='months',reason=reason,max_llm_calls=12),provide)
    assert before['world_state']['camera']['situation'] == 'Ждём за столом.'
    assert frames[0] == 'Ждём за столом.' and not any(frames[1:])
    assert len(queries) >= 2 and all(q.startswith(reason) and 'world_time' not in q for q in queries)
    assert 'Сосед нашёл жетон.' in queries[1]
    assert 'от origin до target' not in directions[0]
    assert 'от origin до target' in directions[1] and 'Сосед нашёл жетон.' in directions[1]


def test_interval_extraction_receives_only_editable_schedule_ids():
    from backend.runtime_v3.models import ScheduledEvent
    before = fixture()
    plans = before['world_state']['scheduled_events']
    for pid, status in (('current_shift','pending'), ('last_year_shift','resolved')):
        plans[pid] = ScheduledEvent(id=pid, description='Дежурство в порту.', character_ids=['a','b'],
                                   commitment=True, status=status, time_semantics='explicit').model_dump()
    seen = []
    def provide(stage, messages):
        data = next(m['content'] for m in messages if m['content'].startswith('Текущее состояние / GM-only\n'))
        seen.append({p['id'] for p in json.loads(data.split('\n',1)[1])['scheduled_events']})
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=1,actor_ids=['b'],text='Дежурство в порту.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta={})])
    run_interval(before,dict(amount=2,unit='weeks',reason='Дежурство в порту.',max_llm_calls=2),provide)
    assert 'last_year_shift' in seen[0] and 'last_year_shift' not in seen[1]
    assert 'current_shift' in seen[1] and plans['last_year_shift']['status']=='resolved'


def test_temporary_actor_id_follows_one_advance_across_periods():
    before = fixture()
    periods = []
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            periods.append(messages)
            return dict(plan=['Ремонт'],episodes=[dict(day=0,actor_ids=['b','guest'],text='Николай зашёл за мотором.')])
        delta = dict(scene_steps=[dict(kind='interaction', actor_id='guest', target_ids=['b'],
                                       outcome='completed',text='Николай обсуждает ремонт.')])
        if len(periods) <= 2:
            delta['promotions'] = [dict(id='guest', name='Николай')]
        return dict(coverage='interval',episodes=[dict(episode=1, delta=delta)])
    after, history, report = run_interval(before,dict(amount=4,unit='months',max_llm_calls=12),provide)
    assert len(periods) >= 3 and not report['unresolved'], report['diagnostics']
    guest, = set(after['world_state']['characters']) - set(before['world_state']['characters'])
    assert report['episode_actor_ids'] == {'guest': guest}
    assert len([e for e in history['events'] if guest in e['participants']]) == len(periods)


def dated(before, *deltas):
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=i, actor_ids=['b'], text='Работа в мастерской.',
                        depends_on=[i] if i else []) for i in range(len(deltas))])
        return dict(coverage='interval', episodes=[dict(episode=i,delta=d) for i,d in enumerate(deltas,1)])
    return run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)


def test_unknown_endpoint_does_not_consume_a_dated_scene_or_move_the_cast():
    before = fixture()
    after, _, report = dated(before, dict(scene=dict(situation='Записался на курсы.',
        ending=dict(location_id=None,present_ids=['b']))),dict(role_changes=[
            dict(actor_id='b',kind='education',title='Курсы')]))
    assert not report['unresolved'], report['diagnostics']
    assert after['world_state']['characters']['b']['location_id'] == before['world_state']['characters']['b']['location_id']
    assert any(r['title']=='Курсы' for r in after['world_state']['roles'].values())


def test_observer_of_principal_keeps_fact_and_audience_in_next_period_memory():
    fact = dict(id='letter',text='Сосед спрятал письмо.',character_ids=['b'],visibility='secret')
    claim = dict(fact_id='letter', assertion='observation', status='known', perceived_by=['c'],
                 expected_revisions={'letter':1})
    after, _, report = dated(fixture(),dict(facts=[fact],information=[dict(kind='information',claims=[claim])]))
    assert not report['unresolved'], report['diagnostics']
    assert 'c:letter' in after['world_state']['knowledge'] and 'b:letter' not in after['world_state']['knowledge']
    message, = [e for e in report['accepted_memory'] if e.get('section')=='information']
    assert message['claims']==[dict(text=fact['text'],fact_id='letter',assertion='observation',recipients={'c':'known'})]


def test_witness_experience_and_npc_departure_do_not_discard_the_following_episode():
    before=fixture()
    before['world_state']['characters']['c']['location_id']='home'
    scene=dict(scene_steps=[
        dict(kind='occurrence',id='loss',text='Сосед потерял ключ.', actor_ids=['c'],witnesses=['b']),
        dict(kind='movement',actor_ids=['c'],assertion='departure',endpoint=None,text='Сосед ушёл.')],
        development_evidence=[
            dict(actor_id='b',source_event_id='loss',kind='experience',meaning='Увидела, как сосед потерял ключ.'),
            dict(actor_id='b',source_kind='milestone',kind='experience',meaning='Вспомнила первый переезд.')])
    after,h,report=dated(before,scene,dict(scene=dict(situation='Начали поиски.')))
    assert not report['unresolved'],report['diagnostics']
    experience=after['world_state']['characters']['b']['personality']['evidence']
    assert {e['meaning'] for e in experience.values()} == {e['meaning'] for e in scene['development_evidence']}
    assert not any(e['player_owned'] for e in experience.values())
    assert after['world_state']['characters']['c']['location_id'] is None
    assert report['accepted_memory'][-1]['text']=='Начали поиски.'


def test_local_event_marked_as_milestone_keeps_personal_growth_and_dependent_episode():
    delta = dict(scene_steps=[dict(kind='occurrence', id='exam', actor_ids=['b'], text='Сдала экзамен.')],
                 development_evidence=[dict(actor_id='b', source_event_id='exam', source_kind='milestone',
                                            kind='turning_point', meaning='Преодолела страх перед экзаменом.')])
    after, _, report = dated(fixture(), delta, dict(scene=dict(situation='Отметили сдачу экзамена.')))
    assert not report['unresolved'], report['diagnostics']
    experience, = after['world_state']['characters']['b']['personality']['evidence'].values()
    assert experience['meaning'] == 'Преодолела страх перед экзаменом.'
    assert report['accepted_memory'][-1]['text'] == 'Отметили сдачу экзамена.'


def test_milestone_label_is_a_turning_point_and_does_not_break_the_next_episode():
    delta=dict(scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Впервые пошла сама.')],
               development_evidence=[dict(actor_id='b',kind='milestone',meaning='Первые шаги.')])
    after,_,report=dated(fixture(),delta,dict(scene=dict(situation='Вспомнили прогулку.')))
    assert not report['unresolved'], report['diagnostics']
    experience, = after['world_state']['characters']['b']['personality']['evidence'].values()
    assert experience['kind']=='turning_point'
    assert report['accepted_memory'][-1]['text']=='Вспомнили прогулку.'


def test_own_reaction_after_another_persons_call_does_not_grant_access_to_the_call():
    before = fixture()
    cast = before['world_state']['characters']
    cast['d'] = dict(cast['c'], id='d')
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, actor_ids=['b','c','d'], text='После звонка она не стала расспрашивать.')])
        delta = dict(scene_remote_interactions=None, scene_steps=[
            dict(kind='interaction', id='call', actor_id='c', target_ids=['d'], channel='call',
                 outcome='completed', text='Обсудили письмо по телефону.')],
            development_evidence=[dict(actor_id='b', source_event_id='call', perceived_by=['b'],
                                       kind='behavior', meaning='Не стала расспрашивать о звонке.')])
        return dict(coverage='interval', episodes=[dict(episode=1, delta=delta)])
    after, history, report = run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert not report['unresolved'], report['diagnostics']
    experience, = after['world_state']['characters']['b']['personality']['evidence'].values()
    assert experience['meaning'] == 'Не стала расспрашивать о звонке.'
    call = next(e for e in history['events'] if e['text']=='Обсудили письмо по телефону.')
    assert 'b' not in call['participants'] + call['witnesses']
    assert after['world_state']['knowledge'] == before['world_state']['knowledge']


def test_item_delivered_by_npc_uses_explicit_recipient_without_transferring_ownership():
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=0,actor_ids=['a','b'],text='Принёс ёлку.'),
                dict(day=1,actor_ids=['a','b'],text='Принесли игрушки.',depends_on=[1])])
        delta=dict(hero_agency=dict(domains=[],choice='routine',conflicts_with_limits=False),
            scene_steps=[dict(id='tree',kind='occurrence',actor_ids=['b'],witnesses=['a'],
                              text='Сосед принёс ёлку на пробу.')],
            possession_deltas=[dict(item_id='fir',operation='introduce',kind='дерево',name='Ёлка',
                expected_revision=0,decision_actor_id='b',updates=dict(holder_id='a',location_id='home',status='available'),
                transition='voluntary',assertion='completed_outcome',significance='continuity_required',
                source_event_id='tree',fact_id='delivery')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=delta),
                    dict(episode=2,delta=dict(scene=dict(situation='Принесли игрушки.'),
                                             hero_agency=delta['hero_agency']))])
    after,_,report=run_interval(fixture(),dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    fir=after['world_state']['possessions']['fir']
    assert fir['holder_id']=='a' and not fir['owner_id']
    assert report['accepted_memory'][-1]['text']=='Принесли игрушки.'


@pytest.mark.parametrize('source', [{}, dict(source_event_id='drawing')])
def test_dated_first_custody_survives_without_a_duplicate_step(source):
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, actor_ids=['a','b'], text='Рисунок убран в папку.'),
                dict(day=1, actor_ids=['a','b'], text='Сверили график.', depends_on=[1])])
        assert stage == 'long_term_extraction'
        item = dict(item_id='picture', operation='introduce', name='Паром', kind='рисунок',
                    updates=dict(holder_id='a',status='available'), transition='voluntary',
                    evidence='Убрал рисунок в папку.', **source)
        agency = dict(domains=['family'],choice='routine',conflicts_with_limits=False,assent_steps=[])
        return dict(coverage='interval', episodes=[
            dict(episode=1, results=[dict(learned='Выбрали синий паром.', perceived_by=['b'])],
                 delta=dict(possession_deltas=[item],hero_agency=agency)),
            dict(episode=2, delta=dict(scene=dict(situation='Сверили график.'), hero_agency=agency))])
    after, history, report = run_interval(fixture(),dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    state = after['world_state']
    item = state['possessions']['picture']
    assert item['holder_id']=='a' and not item['owner_id']
    event = next(e for e in history['events'] if e['id']==item['source_event_id'])
    assert item['fact_id'] in event['fact_ids'] and event['witnesses'] == ['a']
    assert 'a:'+item['fact_id'] in state['knowledge']
    assert 'b:'+item['fact_id'] not in state['knowledge']
    assert report['accepted_memory'][-1]['text']=='Сверили график.'


def test_named_giver_watching_recipient_take_keepsake():
    delta = dict(possession_deltas=[dict(item_id='tool', operation='introduce', name='Отвёртка',
                 kind='инструмент', updates=dict(holder_id='b', owner_id='b'), transition='voluntary',
                 decision_actor_id='c', source_event_id='take')],
                 scene_steps=[dict(id='take', kind='occurrence', actor_ids=['b'], witnesses=['c'],
                                   text='Взял отвёртку на память.')])
    after, history, report = dated(fixture(), delta)
    assert not report['unresolved'], report['diagnostics']
    assert after['world_state']['possessions']['tool']['owner_id']=='b'
    assert history['events'][0]['participants']==['b']


def test_joint_scene_with_a_voluntary_first_holder_and_repeated_introduction():
    def episode():
        return dict(possession_deltas=[dict(item_id='folder', operation='introduce', name='Папка',
                    kind='документ', updates=dict(holder_id='b'), transition='voluntary', source_event_id='folder_step')],
                    scene_steps=[dict(id='folder_step', kind='occurrence', actor_ids=['b','c'],
                                      witnesses=['b','c'], text='Папка осталась у дочери.')])
    after, _, report = dated(fixture(), episode(), episode())
    assert not report['unresolved'], report['diagnostics']
    item = after['world_state']['possessions']['folder']
    assert item['revision'] == 1 and item['holder_id'] == 'b' and item['owner_id'] is None


def test_explicit_handoff_uses_unnamed_occurrence_without_inventing_ownership():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, actor_ids=['b'], text='Нашёл папку.'),
                dict(day=1, actor_ids=['b','c'], text='Передал папку.', depends_on=[1])])
        first = dict(item_id='folder', operation='introduce', name='Папка', kind='архив',
                     updates=dict(holder_id='b'), transition='voluntary', evidence='У него папка.')
        second = dict(item_id='folder', operation='transfer', updates=dict(holder_id='c'),
                      transition='voluntary', source_event_id='transfer')
        return dict(coverage='interval', episodes=[
            dict(episode=1, delta=dict(possession_deltas=[first])),
            dict(episode=2, delta=dict(possession_deltas=[second], scene_steps=[
                dict(kind='occurrence', actor_ids=['b','c'], witnesses=['c'], text='Передал папку.')]))])
    after, _, report = run_interval(fixture(), dict(amount=2,unit='weeks',max_llm_calls=2), provide)
    assert not report['unresolved'], report['diagnostics']
    item = after['world_state']['possessions']['folder']
    assert item['holder_id'] == 'c' and item['owner_id'] is None


def test_item_repair_sees_the_first_episodes_holder_without_an_extra_request():
    calls = []
    def provide(stage, messages):
        calls.append(stage)
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0,actor_ids=['b'],text='Нашёл ключ от дома.'),
                dict(day=1,actor_ids=['c'],text='Нашла ключ от склада.')])
        def find(number, holder, name, key):
            item = dict(item_id=key, operation='introduce', name=name, kind='ключ',
                        updates=dict(holder_id=holder), transition='voluntary', evidence=name)
            item['source_event_id'] = 'found'
            step = dict(kind='occurrence',id='found',actor_ids=[holder],witnesses=[holder],text=name)
            return dict(episode=number,delta=dict(possession_deltas=[item],scene_steps=[step]))
        if stage == 'long_term_repair':
            text = '\n'.join(m['content'] for m in messages)
            assert 'current_custody' in text and 'Ключ от дома' in text and 'holder_id' in text
            return dict(coverage='interval',episodes=[find(2,'c','Ключ от склада','warehouse')])
        return dict(coverage='interval',episodes=[find(1,'b','Ключ от дома','key'),
                                                find(2,'c','Ключ от склада','key')])
    after,_,report=run_interval(fixture(),dict(amount=2,unit='weeks',max_llm_calls=3),provide)
    assert calls == ['long_term_narrative','long_term_extraction','long_term_repair']
    assert not report['unresolved'],report['diagnostics']
    items = after['world_state']['possessions']
    assert items['key']['holder_id']=='b' and items['warehouse']['holder_id']=='c'


@pytest.mark.parametrize('witnesses', [[], ['a','b']])
def test_joint_purchase_introduces_distinct_items_with_one_occurrence_and_no_invented_owner(witnesses):
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=0,actor_ids=['a','b'],text='Купили кроватку и матрас.')])
        delta=dict(hero_agency=dict(domains=['family'],choice='routine',conflicts_with_limits=False),
            scene_steps=[dict(id='sale',kind='occurrence',actor_ids=['a','b'],witnesses=witnesses,
                              text='Купили кроватку и матрас.')],
            possession_deltas=[dict(item_id=key,operation='introduce',kind='мебель',name=name,expected_revision=0,
                updates=dict(holder_id='a',location_id='home',status='available'),transition='voluntary',
                assertion='completed_outcome',significance='continuity_required',source_event_id='sale',fact_id='purchase')
                for key,name in [('bed','Кроватка'),('mattress','Матрас')]])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=delta)])
    after,_,report=run_interval(fixture(),dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    items = after['world_state']['possessions']
    assert not report['unresolved'],report['diagnostics']
    assert items['bed']['fact_id']!=items['mattress']['fact_id']
    assert all(items[k]['owner_id'] is None for k in ('bed','mattress'))


def test_confirmed_move_survives_two_unspecified_previous_residences():
    from backend.runtime_v3.models import Location, Residence
    before=fixture()
    state=before['world_state']
    for lid in ('town','flat','new_home'):
        state['locations'][lid]=Location(id=lid,name=lid).model_dump()
    for lid in ('town','flat'):
        state['residences'][lid]=Residence(id=lid,actor_id='b',location_id=lid).model_dump()
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['b'],text='Мира переехала в новую квартиру.')])
        row=dict(actor_id='b',location_id='new_home',replaces='current',perceived_by=['b'])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(residence_changes=[row]))])
    after,_,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    assert any(d['code']=='ambiguous_previous_residence' for d in report['diagnostics'])
    assert {v['location_id'] for v in after['world_state']['residences'].values()
            if v['status']=='active' and v['actor_id']=='b'} == {'town','flat','new_home'}


def test_same_named_belongings_with_independent_custodians_survive_a_family_transition():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0,actor_ids=['c'],text='Купила кроватку.'),
                                           dict(day=1,actor_ids=['a','b'],text='Б привёз А новую кроватку.')])
        def purchase(n, item, holder, step):
            change = dict(item_id=item, operation='introduce', name='Кроватка', kind='мебель',
                          updates=dict(holder_id=holder), transition='voluntary', source_event_id='buy')
            return dict(episode=n, delta=dict(possession_deltas=[change], scene_steps=[dict(step,id='buy')],
                        hero_agency=dict(domains=[],choice='external',conflicts_with_limits=False)))
        return dict(coverage='interval',episodes=[
            purchase(1,'first','c',dict(kind='occurrence',actor_ids=['c'],text='Купила кроватку.')),
            purchase(2,'second','a',dict(kind='interaction',actor_id='b',target_ids=['a'],
                                         outcome='completed',channel='physical',text='Б привёз А новую кроватку.'))])
    after,_,report=run_interval(fixture(),dict(amount=2,unit='weeks',autonomy='full',max_llm_calls=2),provide)
    assert not report['unresolved'], report['diagnostics']
    items = after['world_state']['possessions']
    assert {k:v['holder_id'] for k,v in items.items()} == {'first':'c','second':'a'}


def test_moved_past_appointment_waits_for_a_new_date_instead_of_reusing_the_old_one():
    from backend.runtime_v3.calendar import scheduled_due
    plan=dict(id='doctor',description='Приём',character_ids=['b'],assertion='agreed',
              temporal=dict(day_offset=0,time='12:00'),evidence='Сегодня в полдень.')
    update=dict(id='doctor',assertion='rescheduled',temporal=dict(day_period='morning'),
                description='Перенесли на одно из следующих утр.',evidence='Дату ещё уточнят.')
    after,_,report=dated(fixture(),dict(scheduled_event_changes=[plan]),dict(scheduled_event_changes=[update]))
    assert not report['unresolved'],report['diagnostics']
    state=after['world_state']
    assert state['scheduled_events']['doctor']['status']=='pending'
    assert scheduled_due(state,state['scheduled_events']['doctor']) is None


@pytest.mark.parametrize('known_in_advance', [False, True])
def test_authored_appointment_does_not_cut_off_its_own_result_or_next_episode(known_in_advance):
    from backend.runtime_v3.models import ScheduledEvent
    before=fixture()
    plan=dict(id='exam',description='Экзамен',character_ids=['b'],temporal=dict(day_offset=1,time='10:00'))
    first=dict(scene=dict(situation='Готовится.'))
    if known_in_advance:
        before['world_state']['scheduled_events']['exam']=ScheduledEvent(**plan,commitment=True,
            time_reference_minute=before['world_state']['meta']['world_time']).model_dump()
    else:
        first['scheduled_event_changes']=[dict(plan, assertion='agreed',evidence='Договорились.')]
    after,_,report=dated(before,first,dict(scene=dict(situation='Идёт экзамен.')),
                        dict(scheduled_event_changes=[dict(id='exam',assertion='occurred',evidence='Сдал.')]),
                        dict(role_changes=[dict(actor_id='b',kind='education',title='Выпускник')]))
    assert not report['unresolved'], report['diagnostics']
    assert after['world_state']['scheduled_events']['exam']['status']=='resolved'
    assert any(r['title']=='Выпускник' for r in after['world_state']['roles'].values())


def test_summary_alone_keeps_dated_continuity_without_granting_knowledge():
    before = fixture()
    summary = 'Сосед нашёл чужой ящик.'
    after, _, report = dated(before,dict(scene=dict(situation=summary,elapsed_minutes=0)),
                             dict(scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Сосед запер сарай.')]))
    assert not report['unresolved'], report['diagnostics']
    assert [r['text'] for r in report['accepted_memory']] == [summary,'Сосед запер сарай.']
    assert after['world_state']['knowledge'] == before['world_state']['knowledge']
    assert summary not in json.dumps(ui_view(after, {}),ensure_ascii=False)
    _, _, broken = dated(before,dict(scene=dict(situation=summary),residence_changes=[dict(actor_id='b',location_id='bad')]),
                         dict(scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Сосед запер сарай.')]))
    assert not broken['accepted_memory']
    assert any(d.get('missing_episodes') == [1] for d in broken['diagnostics'])


def test_visit_with_new_location_keeps_episode_summary_without_inventing_witnesses():
    before = fixture()
    summary = 'Сосед навестил дочь и помог починить шкаф.'
    visit = dict(scene=dict(situation=summary, elapsed_minutes=0,
                            ending=dict(location_id='city', present_ids=['b'])),
                 locations=[dict(id='city', name='Архангельск', description='Город дочери.')])
    after, _, report = dated(before, visit)
    assert not report['unresolved'], report['diagnostics']
    assert 'city' in after['world_state']['locations']
    assert [r.get('text') for r in report['accepted_memory']] == [summary]
    assert after['world_state']['knowledge'] == before['world_state']['knowledge']


@pytest.mark.parametrize('observers', [[], ['a']])
def test_temporary_condition_resolved_in_one_episode_keeps_the_following_event(observers):
    illness = dict(id='pain', actor_id='b', description='К вечеру боль стихла.',
                   status='resolved', duration='temporary', evidence='Утром болела спина, к вечеру прошла.')
    delta = dict(condition_changes=[illness])
    if observers:
        illness['perceived_by'] = observers
        delta['hero_agency'] = dict(domains=[], choice='external', conflicts_with_limits=False, assent_steps=[])
    after, _, report = dated(fixture(), delta,
                             dict(scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Снова в мастерской.')]))
    assert not report['unresolved'], report['diagnostics']
    record = after['world_state']['conditions']['pain']
    assert record['status'] == 'resolved' and record['since'] == record['until']
    if observers:
        fid = record['fact_id']
        assert after['world_state']['facts'][fid]['text'] == illness['evidence']
        assert 'a:'+fid in after['world_state']['knowledge'] and 'b:'+fid not in after['world_state']['knowledge']
    assert any(r.get('text') == 'Снова в мастерской.' for r in report['accepted_memory'])


@pytest.mark.parametrize('ongoing', [False, True])
def test_observed_job_can_be_recorded_without_inventing_a_hiring_date(ongoing):
    before = fixture()
    before['world_state']['meta']['calendar'].update(start_date='2030-12-04',start_minute=0)
    evidence = 'Вернулась со смены.' if ongoing else 'Вышла на первую смену.'
    role = dict(actor_id='b', kind='employment', title='Работа в библиотеке',
                evidence=evidence, perceived_by=['b'])
    if ongoing:
        role['already_active'] = True
    after, _, report = dated(before, dict(role_changes=[role]))
    assert not report['unresolved'], report['diagnostics']
    state = after['world_state']
    job, = [r for r in state['roles'].values() if r['title']==role['title']]
    assert job['status']=='active' and job['evidence']==evidence
    assert (job['since'] is None) is ongoing and (job['since_date'] is None) is ongoing
    assert 'already_active' not in job
    assert 'b:'+job['fact_id'] in state['knowledge'] and 'a:'+job['fact_id'] not in state['knowledge']


@pytest.mark.parametrize('started', [True, False])
def test_role_is_bound_once_to_observation_without_rewriting_draft(started):
    from copy import deepcopy
    from backend.runtime_v3.long_term_interval import bind_observed_roles
    note = dict(episode=1, started_here=started, actor_id='b', kind='employment', title='Работа в библиотеке',
                evidence='Первая смена.' if started else 'Вернулась со смены.', perceived_by=['b'])
    wire = dict(coverage='interval', observed_roles=[note, dict(note, episode=2), dict(note, episode=8)],
                episodes=[dict(episode=i, delta=dict(scene_steps=[
                    dict(kind='occurrence',actor_ids=['b'],text='Закончила работу.')])) for i in (1, 2)])
    original = deepcopy(wire)
    indexed = {e['episode']:e for e in wire['episodes']}
    bind_observed_roles(wire, indexed, fixture()['world_state'], [])
    assert wire == original and 'role_changes' not in indexed[2]['delta']
    assert indexed[1]['delta']['role_changes'][0]['already_active'] is not started

    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=i, actor_ids=['b'], text=note['evidence']) for i in (1,2)])
        return wire
    after, _, report = run_interval(fixture(), dict(amount=2,unit='weeks',max_llm_calls=2), provide)
    assert not report['unresolved'], report['diagnostics']
    assert any(d['code']=='invalid_role_observation' for d in report['diagnostics'])
    role, = [r for r in after['world_state']['roles'].values() if r['title']==note['title']]
    assert (role['since'] is not None) is started


def test_job_offer_is_known_before_first_shift_without_starting_employment_early():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=i, actor_ids=['b'], text=t)
                         for i,t in enumerate(('Предложили работу.', 'Началась первая смена.'))])
        role = dict(actor_id='b', kind='employment', title='Библиотекарь', perceived_by=['b'])
        return dict(coverage='interval', observed_roles=[
            dict(role, episode=1, phase='prospective', evidence='Предложили работу в библиотеке.'),
            dict(role, episode=2, phase='started', evidence='Первая смена в библиотеке.')],
            episodes=[dict(episode=i, delta=dict(scene=dict(situation='В библиотеке.'))) for i in (1,2)])
    after, _, report = run_interval(fixture(), dict(amount=2,unit='weeks',max_llm_calls=2), provide)
    assert not report['unresolved'], report['diagnostics']
    state = after['world_state']
    role, = [r for r in state['roles'].values() if r['title']=='Библиотекарь']
    assert role['since'] == report['periods'][0]['episodes'][1]['minute']
    fid, = [k for k,v in state['facts'].items() if v['text']=='Предложили работу в библиотеке.']
    assert 'b:'+fid in state['knowledge'] and 'a:'+fid not in state['knowledge']


def test_result_is_knowledge_only_for_its_audience_and_old_event_can_survive_bad_metadata():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=1,actor_ids=['b'],text='Ответили.'),
                                            dict(day=2,actor_ids=['b'],text='Получили письмо.',depends_on=[1])])
        assert any('"results"' in m['content'] for m in messages)
        schema=json.loads(next(m['content'].split('\n',1)[1] for m in messages if m['content'].startswith('JSON Schema\n')))
        delta=schema['properties']['episodes']['items']['properties']['delta']
        options=delta['properties']['scene_steps']['items']['oneOf']
        info=next(s['properties'] for s in options if s['properties']['kind']['const']=='information')
        assert 'fact_id' in info['claims']['items']['required']
        assert 'fact' not in info['claims']['items']['properties']
        assert 'text' not in info['claims']['items']['properties']
        claim = dict(episode=1,text='Опись подписана.',perceived_by=['b','missing'],assertion='observation')
        return dict(coverage='interval',results=[claim,claim,
            dict(episode=2,text='Возможно, ключ нашли.',assertion='rumor',perceived_by=['c']),
            dict(episode=7,text='Другой период.',perceived_by=['b'])],
            episodes=[dict(episode=1,delta=dict(character_changes=[dict(id='b',situation='Дело закрыто.',
                        obligations_updates=[dict(id='missing',status='still_active',evidence='Проверяют.')],
                        evidence='Уведомили.')],scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Принесли бумаги.')])),
                      dict(episode=2,delta={})])
    after, history, report = run_interval(fixture(),dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    state = after['world_state']
    assert not report['unresolved'], report['diagnostics']
    assert state['characters']['b']['situation']=='Дело закрыто.'
    assert {'inactive_motivation_echo','unknown_result_episode','result_recipients_trimmed'} <= {
        d['code'] for d in report['diagnostics']}
    assert len(history['knowledge_acquisitions']) == 2
    assert not any(f['text']=='Другой период.' for f in state['facts'].values())
    for text, actor, status in [('Опись подписана.','b','known'), ('Возможно, ключ нашли.','c','suspected')]:
        fid, = [k for k,f in state['facts'].items() if f['text']==text and f['visibility']=='secret']
        row, = [k for k in state['knowledge'].values() if k['fact_id']==fid]
        assert row['actor_id']==actor and row['status']==status
        assert any(e['id']==row['source_event_id'] and fid in e['fact_ids'] for e in history['events'])


def test_only_explicit_parties_get_a_plan_and_hearing_an_offer_is_not_agreement():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['b','c'],text='Договорились о встречах.')])
        return dict(coverage='interval', standing_agreements=[
            dict(episode=1, text='Будут встречаться по средам, если смогут.',repeats_when='по средам',agreed_by=['b','c']),
            dict(episode=1, text='Готовились вместе.', repeats_when='ежедневно до экзамена',
                 continues_after_period=False, agreed_by=['b','c']),
            dict(episode=1, text='Сходили на праздник.', repeats_when=None, agreed_by=['b','c'])], results=[
            dict(episode=1, text='Предложили встречаться и в пятницу.',source_actor_id='b',perceived_by=['c'])],
            episodes=[dict(episode=1,delta={})])
    before=fixture()
    after,_,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    plans=after['world_state']['scheduled_events']
    plan, = [p for k,p in plans.items() if k not in before['world_state']['scheduled_events']]
    assert plan['status']=='pending' and plan['character_ids']==['b','c']
    assert plan['description']=='Будут встречаться по средам, если смогут.'
    assert plan['condition']=='по средам'
    assert any(v['text']=='Сходили на праздник.' for v in after['world_state']['facts'].values())
    assert any(v['text']=='Готовились вместе. (ежедневно до экзамена)' for v in after['world_state']['facts'].values())
    assert plan['temporal'] is None and plan['due_minute'] is None


@pytest.mark.parametrize('grouped', [False, True, 'embedded', 'learned'])
def test_one_episode_can_split_a_delivery_private_reading_and_relay(grouped):
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['b','c','d'],
                        text='Сосед передал письмо. Получатель сообщил другу только о закрытии дела.')])
        schema=json.loads(next(m['content'].split('\n',1)[1] for m in messages if m['content'].startswith('JSON Schema\n')))
        assert 'results' not in schema['properties']
        fields=schema['properties']['episodes']['items']['properties']
        result=fields['results']['items']['properties']
        assert 'perceived_by' in result and 'episode' not in result
        assert 'learned' in result and 'text' not in result
        assert 'episode' not in fields['observed_roles']['items']['properties']
        claims=[dict(text='Письмо передано.',perceived_by=['b','c']),
                dict(text='Можно оставить копии.',perceived_by=['c']),
                dict(text='Дело закрыто.',assertion='testimony',source_actor_id='c',perceived_by=['d'])]
        results=([dict(episode=1,claims=claims)] if grouped else [dict(episode=1,**c) for c in claims])
        if grouped=='learned':
            for claim in claims:
                claim['learned']=claim.pop('text')
        if grouped in ('embedded','learned'):
            return dict(coverage='interval',episodes=[dict(episode=1,results=claims)])
        return dict(coverage='interval',episodes=[dict(episode=1,delta={})],results=results)
    before=fixture()
    cast=before['world_state']['characters']
    cast['d']=dict(cast['c'],id='d')
    after,_,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    world=after['world_state']
    audience={f['text']:{k['actor_id'] for k in world['knowledge'].values() if k['fact_id']==fid}
              for fid,f in world['facts'].items() if fid not in before['world_state']['facts']}
    assert audience=={'Письмо передано.':{'b','c'}, 'Можно оставить копии.':{'c'}, 'Дело закрыто.':{'d'}}


def test_invalid_claim_does_not_drop_sibling_knowledge_or_transfer_the_group_audience():
    from backend.runtime_v3.long_term_interval import episode_results
    heard=dict(text='В письме указан адрес.',perceived_by=['c'])
    diagnostics=[]
    result=episode_results(dict(episodes=[dict(episode=1)],results=[
        dict(episode=1,perceived_by=['b','c'],claims=[None,heard])]),diagnostics)
    assert result=={1:[heard]}
    assert [row['code'] for row in diagnostics]==['invalid_result']


def test_one_result_can_record_a_routine_without_committing_the_bystander():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['b','c'],text='Договорились о встречах.')])
        return dict(coverage='interval', results=[dict(episode=1, text='Будут встречаться.',
            perceived_by=['b','c','d'], agreed_by=['b','c'], continues_after_period=True,
            repeats_when='по средам')], episodes=[dict(episode=1,delta={})])
    before=fixture()
    cast = before['world_state']['characters']
    cast['d'] = dict(cast['c'],id='d')
    after,_,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'],report['diagnostics']
    state=after['world_state']
    plan, = [v for k,v in state['scheduled_events'].items() if k not in before['world_state']['scheduled_events']]
    assert plan['character_ids']==['b','c']
    fid, = [k for k,v in state['facts'].items() if v['text']=='Будут встречаться. (по средам)']
    assert all(cid+':'+fid in state['knowledge'] for cid in ('b','c','d'))


def test_reconfirmed_agreement_keeps_one_calendar_entry_and_records_the_confirmation():
    from backend.runtime_v3.long_term_interval import bind_results
    from backend.runtime_v3.models import ScheduledEvent
    state=fixture()['world_state']
    state['scheduled_events']['library']=ScheduledEvent(id='library',description='Занятия.',
        character_ids=['b','c'],time_semantics='explicit',commitment=True).model_dump()
    delta, diagnostics = {}, []
    bind_results(delta,[dict(agreement_id='library',text='Оставили прежние дни.',perceived_by=['b','c'],
                 repeats_when='по субботам', agreed_by=['b','c'])],1,state,diagnostics)
    assert not diagnostics and 'scheduled_event_changes' not in delta
    assert delta['scene_steps'][0]['claims'][0]['fact']['text']=='Оставили прежние дни. (по субботам)'


def test_reported_return_completes_trip_without_start_receipt_and_keeps_later_episode():
    from backend.runtime_v3.models import ScheduledEvent
    before=fixture()
    state=before['world_state']
    state['meta']['calendar'].update(start_date='2032-07-21', start_minute=state['meta']['world_time'])
    state['scheduled_events']['trip']=ScheduledEvent(id='trip',description='Поездка.',
        character_ids=['b'],temporal=dict(date='2032-07-15'),end_temporal=dict(date='2032-07-21'),
        commitment=True,time_semantics='explicit').model_dump()
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=0,actor_ids=['b'],text='Вернулась.'),
                dict(day=1,actor_ids=['b'],text='Уже вернулась.',depends_on=[1]),
                dict(day=2,actor_ids=['b'],text='Начала работать.',depends_on=[2])])
        assert stage=='long_term_extraction'
        return dict(coverage='interval',episodes=[
            dict(episode=1,delta=dict(scheduled_event_changes=[
                dict(id='trip',assertion='ended',evidence='Вернулась.')])),
            dict(episode=2,delta=dict(scheduled_event_changes=[
                dict(id='trip',assertion='ended',evidence='Уже вернулась.')])),
            dict(episode=3,delta=dict(scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Начала работать.')],
                scheduled_event_changes=[dict(id='trip',assertion='ended',evidence='Снова упомянула возвращение.')]))])
    after,_,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'] and len(report['accepted'])==2, report['diagnostics']
    plan=after['world_state']['scheduled_events']['trip']
    assert plan['status']=='resolved' and plan['outcome']=='fulfilled' and plan['started_minute'] is None
    assert plan['evidence']=='Вернулась.'
    assert state['scheduled_events']['trip']['status']=='pending'


def test_approved_dates_from_one_result_create_one_interval_and_respect_the_listener():
    before=fixture()
    before['world_state']['meta']['calendar'].update(start_date='2032-05-01',start_minute=0)
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['b','c'],text='Директор согласовал отпуск.')])
        result=dict(text='Согласован отпуск с 15 по 28 июля.',source_actor_id='c',perceived_by=['b'],
                    starts_on='2032-07-15',ends_on='2032-07-28',scheduled_for=['b'])
        return dict(coverage='interval',episodes=[dict(episode=1,results=[result,result],delta={})])
    after,_,r=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not r['unresolved'],r['diagnostics']
    state=after['world_state']
    plan, = [v for k,v in state['scheduled_events'].items() if k not in before['world_state']['scheduled_events']]
    assert plan['temporal']['date']=='2032-07-15' and plan['end_temporal']['date']=='2032-07-28'
    assert plan['temporal']['time'] is None and plan['end_temporal']['time'] is None
    assert plan['character_ids']==['b'] and plan['status']=='pending'
    from backend.runtime_v3.long_term_interval import bind_results
    echo={}
    bind_results(echo,[dict(text=plan['description'],starts_on='2032-07-15',ends_on='2032-07-28',
                            scheduled_for=['b'])],1,state,[])
    assert not echo.get('scheduled_event_changes')
    fid, = set(state['facts'])-set(before['world_state']['facts'])
    assert set(k for k in state['knowledge'] if k.endswith(':'+fid)) == {'b:'+fid}


@pytest.mark.parametrize('fields',[{},dict(agreed_by=['c']),dict(scheduled_for=['b'],starts_on='2032-02-31'),
                                   dict(scheduled_for=['b'],continues_after_period=False)])
def test_unbound_dates_do_not_turn_a_listener_into_a_party_or_erase_the_report(fields):
    from backend.runtime_v3.long_term_interval import bind_results
    state=fixture()['world_state']
    state['meta']['calendar'].update(start_date='2032-05-01',start_minute=0)
    delta={}
    heard=dict(text='Обсуждали отпуск.',perceived_by=['b'],starts_on='2032-07-15')
    bind_results(delta,[dict(heard,**fields)],1,state,[])
    assert not delta.get('scheduled_event_changes')
    assert delta['scene_steps'][0]['claims'][0]['perceived_by']==['b']


def test_dated_result_uses_the_same_episodes_explicit_booking_only_once():
    from backend.runtime_v3.long_term_interval import bind_results, episode_delta
    state=fixture()['world_state']
    state['meta']['calendar'].update(start_date='2032-05-01',start_minute=0)
    trip=dict(id='trip',assertion='agreed',description='Едут в город.',
              character_ids=['c','b'],temporal=dict(date='2032-07-15'))
    result=dict(text='Договорились съездить за книгами.',perceived_by=['b','c'],
                scheduled_for=['b','c'],starts_on='2032-07-15')
    delta=dict(scheduled_event_changes=[trip])
    aliases=bind_results(delta,[result,result],1,state,[])
    assert delta['scheduled_event_changes']==[trip]
    assert len(delta['scene_steps'])==1
    alias,=aliases
    later=dict(episode=2,delta=dict(scheduled_event_changes=[dict(id=alias,assertion='occurred')]))
    resolved=episode_delta(later,[],version=11,state=state,agreement_ids=aliases)
    assert resolved['scheduled_event_changes']==[dict(id='trip',assertion='occurred')]
    other=dict(result,text='Вечером вместе идут в театр.')
    independent={}
    bind_results(independent,[result,other],1,state,[])
    assert len(independent['scheduled_event_changes'])==2
    timed=dict(scheduled_event_changes=[dict(trip, temporal=dict(date='2032-07-15',time='12:30'))])
    bind_results(timed,[other],1,state,[])
    assert len(timed['scheduled_event_changes'])==2


def test_typed_reschedule_owns_the_calendar_when_repeated_in_the_episode_result():
    from backend.runtime_v3.long_term_interval import bind_results, episode_delta
    state=fixture()['world_state']
    existing=dict(id='weekly',assertion='rescheduled',description='Новые дни работы.',
                  character_ids=['c','b'],condition='по субботам')
    delta=dict(scheduled_event_changes=[existing])
    result=dict(text='Вместе решили перенести смены.',agreed_by=['b','c'],repeats_when='по субботам')
    bindings=bind_results(delta,[result],1,state,[])
    assert delta['scheduled_event_changes']==[existing]
    assert len(delta['scene_steps'])==1
    alias,=bindings
    later=dict(episode=2,delta=dict(scheduled_event_changes=[dict(existing,id=alias)]))
    revised=episode_delta(later,[],version=11,state=state,agreement_ids=bindings)
    assert revised['scheduled_event_changes']==[existing]
    assert later['delta']['scheduled_event_changes'][0]['id']==alias
    assert episode_delta(later,[],version=11,state=state)==later['delta']
    bind_results(delta,[dict(result, repeats_when='по четвергам')],1,state,[])
    assert len(delta['scheduled_event_changes'])==2


def test_next_request_remembers_previous_period_outcome_from_this_branch_only():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[],episodes=[dict(day=1,actor_ids=['a','b'],text='Ведомость подписана.')])
        return dict(coverage='interval',results=[
            dict(episode=1,text='Ведомость подписана.',perceived_by=['a','b']),
            dict(episode=1,text='Секрет второго.',perceived_by=['b'])],
            episodes=[dict(episode=1,delta=dict(hero_agency=dict(
                domains=[],choice='external',conflicts_with_limits=False,assent_steps=[])))])
    request=dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2)
    after,h,report=run_interval(fixture(),request,provide)
    assert not report['unresolved'], report['diagnostics']
    from backend.runtime_v3.long_term_periods import previous_outcomes
    assert not previous_outcomes(after,{},'a')
    seen=[]
    def repeat(stage, messages,*args,**kwargs):
        if stage=='long_term_narrative':
            seen.extend(m['content'] for m in messages if m['content'].startswith('Итоги прошлого перехода'))
        return [json.dumps(provide(stage, messages),ensure_ascii=False)]
    run(after,request,generate=repeat,history=h,config=dict(CONFIG,_lta_contract=4,_lta_interval=True,
        _lta_recovery=True,long_term_advance=request))
    assert len(seen)==1 and 'Ведомость подписана.' in seen[0] and 'Секрет второго.' not in seen[0]


def test_first_report_of_graduation_does_not_invent_enrollment_date():
    role = dict(id='course', actor_id='b', kind='education', title='Курсы механиков', status='closed',
                outcome='completed', perceived_by=['b'], evidence='Окончил курсы.')
    after, _, report = dated(fixture(), dict(role_changes=[role]))
    assert not report['unresolved'], report['diagnostics']
    world = after['world_state']
    record = world['roles']['course']
    assert record['status']=='closed' and record['since'] is record['since_date'] is None
    assert record['until'] is not None and record['fact_id'] is None
    assert 'b:'+record['closure_fact_id'] in world['knowledge']


@pytest.mark.parametrize('job', [dict(id='job'), dict(id='winter',kind='employment',title='Механик')])
def test_active_job_note_is_new_information_and_preserves_original_phase(job):
    from backend.runtime_v3.models import NarrativeRole
    before = fixture()
    role = NarrativeRole(id='job',actor_id='b',kind='employment',title='Механик',context='Ремонт парома.').model_dump()
    before['world_state']['roles']['job'] = role
    note = 'Работу разрешили с испытательным сроком.'
    after, _, report = dated(before,dict(role_changes=[dict(**job,actor_id='b',status='active',
                                context=note,evidence=note,perceived_by=['b'])]),
                              dict(scene_steps=[dict(kind='occurrence',actor_ids=['b'],text='Механик вышел в смену.')]))
    state = after['world_state']
    assert not report['unresolved'], report['diagnostics']
    assert state['roles']['job'] == role
    fid, = [f for f,v in state['facts'].items() if v['text']==note]
    assert 'b:'+fid in state['knowledge'] and 'a:'+fid not in state['knowledge']


@pytest.mark.parametrize('period', [None, 'evening'])
def test_undated_trip_can_remain_undated_after_another_discussion(period):
    from backend.runtime_v3.calendar import scheduled_due
    plan = dict(id='trip', assertion='agreed', description='Поездка', character_ids=['b'], evidence='Поедем.')
    update = dict(id='trip', assertion='rescheduled', description='Поедем после смены.', evidence='Отложили.')
    if period:
        update['temporal'] = dict(day_period=period)
    after, _, report = dated(fixture(),dict(scheduled_event_changes=[plan]),dict(scheduled_event_changes=[update]))
    assert not report['unresolved'], report['diagnostics']
    state = after['world_state']
    assert state['scheduled_events']['trip']['description'] == update['description']
    assert scheduled_due(state,state['scheduled_events']['trip']) is None


def test_discussion_time_is_not_the_next_occurrence_of_an_undated_routine():
    from backend.runtime_v3.long_term_interval import episode_delta
    from backend.runtime_v3.models import ScheduledEvent
    state=fixture()['world_state']
    state['scheduled_events']['trip']=ScheduledEvent(id='trip',description='Поездка',commitment=True,
        time_semantics='explicit',condition='По средам').model_dump()
    update=dict(id='trip',assertion='rescheduled',condition='По субботам',temporal=dict(time='16:30'))
    entry=dict(episode=1,delta=dict(scheduled_event_changes=[update]))
    def compiled(time):
        return episode_delta(entry, [], version=11, state=state, episode_time=time)['scheduled_event_changes'][0]
    assert 'temporal' not in compiled('16:30')
    assert compiled('10:30')['temporal']==dict(time='16:30')
    state['scheduled_events']['trip']['temporal']=dict(date='2031-07-14')
    assert compiled('16:30')['temporal']==dict(time='16:30')


def test_agreed_episode_without_an_exact_date_never_gets_a_guessed_deadline():
    from backend.runtime_v3.calendar import scheduled_boundary
    plan = dict(id='trip', assertion='agreed', description='Поездка', condition='завтра утром',
                evidence='Договорились поехать.',character_ids=['b'],temporal=dict(date=None,time=None))
    after, _, report = dated(fixture(),dict(scheduled_event_changes=[plan]))
    assert not report['unresolved'], report['diagnostics']
    state = after['world_state']
    trip = state['scheduled_events']['trip']
    assert trip['status']=='pending' and scheduled_boundary(state,trip) is None
    assert any(d['code']=='undated_agreement' for d in report['diagnostics'])
    _, _, invalid = dated(fixture(),dict(scheduled_event_changes=[dict(plan,temporal=dict(date='invalid'))]))
    assert invalid['unresolved']


@pytest.mark.parametrize('participant',[True,False])
def test_departure_can_use_earlier_located_action_but_not_its_witness(participant):
    before = fixture()
    before['world_state']['characters']['b']['location_id'] = None
    steps = [dict(kind='occurrence', actor_ids=['b'] if participant else ['c'],
                  witnesses=[] if participant else ['b'], location_id='home', text='В доме открыли окно.'),
             dict(kind='movement',actor_ids=['b'],assertion='departure',endpoint=None,text='Сосед ушёл.')]
    after, h, report = dated(before,dict(scene_steps=steps))
    assert after['world_state']['characters']['b']['location_id'] is None
    assert bool(report['unresolved']) is not participant, report['diagnostics']
    assert [(m['from_location_id'],m['to_location_id']) for m in h['movements']] == ([('home',None)] if participant else [])


@pytest.mark.parametrize('channel', ['physical','call'])
def test_speaker_can_leave_after_talking_to_someone_who_stays_at_a_known_address(channel):
    before=fixture()
    before['world_state']['characters']['b']['location_id']=None
    before['world_state']['characters']['c']['location_id']='home'
    def provide(stage,messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=0,actor_ids=['b','c'],text='Обсудили опись, гость ушёл.')])
        delta=dict(scene=dict(ending=dict(location_id='home',present_ids=['c'])),scene_steps=[
            dict(kind='information',source_actor_id='b',target_ids=['c'],medium='conversation',channel=channel,
                 text='Гость рассказал о ящике.',claims=[dict(fact=dict(text='Ящик вернули.'), perceived_by=['c'])]),
            dict(kind='movement',actor_ids=['b'],assertion='departure',endpoint=None,text='Гость ушёл.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=delta)])
    after,h,report=run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    if channel=='physical':
        assert not report['unresolved'],report['diagnostics']
        assert [(m['from_location_id'],m['to_location_id']) for m in h['movements']]==[('home',None)]
    else:
        assert not h['movements']
    assert after['world_state']['characters']['b']['location_id'] is None


def test_observers_are_a_valid_link_for_a_thread_without_inventing_participants():
    after, history, report = dated(fixture(), dict(thread_changes=[
        dict(id='permit', description='Ответ получен.', perceived_by=['b'])]))
    assert not report['unresolved'], report['diagnostics']
    assert after['world_state']['threads']['permit']['discovered_by'] == ['b']
    event, = history['events']
    assert event['witnesses'] == ['b'] and not event['participants']


@pytest.mark.parametrize('assessed', [True, False])
def test_explicit_hero_recipient_missing_from_author_cast_needs_period_assessment(assessed):
    delta = dict(scene_steps=[dict(kind='information', source_actor_id='b', target_ids=['a'],
        claims=[dict(fact=dict(id='reply', text='Ответ получен.'), perceived_by=['a'], assertion='testimony')])])
    if assessed:
        delta['hero_agency'] = dict(domains=[], choice='external', conflicts_with_limits=False, assent_steps=[])
    after, _, report = dated(fixture(), delta)
    state = after['world_state']
    recipients = [k['actor_id'] for k in state['knowledge'].values() if state['facts'][k['fact_id']]['text']=='Ответ получен.']
    assert recipients == (['a'] if assessed else []), report['diagnostics']


@pytest.mark.parametrize('assessed', [True, False])
def test_missing_episode_cast_uses_explicit_occurrence_with_assessment(assessed):
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, text='Утро дома.'),
                dict(day=1, text='Встреча.', actor_ids=['b'], depends_on=[1])])
        delta = dict(scene_steps=[dict(kind='occurrence', actor_ids=['a','b'], text='Проснулись.')])
        if assessed:
            delta['hero_agency'] = dict(domains=[], choice='routine', conflicts_with_limits=False, assent_steps=[])
        return dict(coverage='interval', episodes=[dict(episode=1, delta=delta),
            dict(episode=2, delta=dict(scene_steps=[dict(kind='occurrence', actor_ids=['b'], text='Встреча.')]))])
    _, _, report = run_interval(fixture(), dict(amount=2, unit='weeks', autonomy='full', max_llm_calls=2), provide)
    assert len(report['accepted']) == (2 if assessed else 0), report['diagnostics']


def test_repaired_arrival_before_visit_only_shifts_event_ordinals():
    from types import SimpleNamespace
    from backend.runtime_v3.long_term import preserves_outcomes

    def resolved(*events):
        return SimpleNamespace(history=dict(events=list(events)), state={})

    visit = dict(id='visit', text='Встретились.', order=0, witnesses=['b'])
    talk = dict(id='talk', text='Обсудили учёбу.', order=1)
    original = resolved(visit, talk)
    arrival = dict(id='arrival', text='Приехал в город.', order=0)
    shifted = dict(visit, order=1)
    later = dict(talk, order=2)
    assert preserves_outcomes({}, original, resolved(arrival, shifted, later))
    assert not preserves_outcomes({}, original, resolved(arrival, later))
    assert not preserves_outcomes({}, original, resolved(arrival, dict(shifted, witnesses=[]), later))
    assert not preserves_outcomes({}, original, resolved(arrival, dict(shifted, order=3), later))


def test_interval_repair_sees_id_of_preceding_accepted_inline_fact():
    calls = []
    def relay(fid):
        return dict(episode=2, depends_on=[1], delta=dict(scene_steps=[dict(kind='information',
            claims=[dict(fact_id=fid, perceived_by=['b'])])]))
    def provide(stage, messages):
        calls.append(stage)
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, actor_ids=['b'], text='Получен ответ.'),
                                           dict(day=1, actor_ids=['b'], text='Ответ подтвердили.')])
        if stage == 'long_term_repair':
            import re
            prompt = '\n'.join(m['content'] for m in messages)
            assert 'earlier_episode_facts' in prompt
            fid, = set(re.findall(r'information-fact_[a-f0-9]{20}', prompt))
            return dict(coverage='isolated_scene', episodes=[relay(fid)])
        return dict(coverage='interval', episodes=[
            dict(episode=1, delta=dict(scene_steps=[dict(kind='information',
                claims=[dict(fact=dict(text='Ответ получен.'), perceived_by=['b'])])])),
            relay('nonexistent')])
    after, history, report = run_interval(fixture(), dict(amount=2, unit='weeks', max_llm_calls=3,
                                        autonomy='natural'), provide)
    assert calls == ['long_term_narrative','long_term_extraction','long_term_repair']
    assert not report['unresolved'], report['diagnostics']
    first, second = history['events']
    assert first['fact_ids'] == second['fact_ids']


def test_existing_active_plan_can_echo_assertion_in_status_without_dropping_situation():
    from backend.runtime_v3.models import Motivation
    before = fixture()
    before['world_state']['characters']['b']['intentions'] = [Motivation(id='porch',text='Покрасить крыльцо.').model_dump()]
    row = dict(id='b', situation='Крыльцо отремонтировано.', evidence='Осталось покрасить.',
               intentions_updates=[dict(id='porch', status='still_active', evidence='Осталось покрасить.')])
    after, _, report = dated(before, dict(character_changes=[row]))
    assert not report['unresolved'], report['diagnostics']
    actor = after['world_state']['characters']['b']
    assert actor['situation'] == row['situation']
    assert actor['intentions'][0]['status'] == 'active'


def test_episode_motivation_status_binds_exact_text_and_stable_id():
    from backend.runtime_v3.models import Motivation
    before = fixture()
    old = Motivation(id='old',text='Ждать решения.').model_dump()
    before['world_state']['characters']['b']['obligations'] = [old]
    row = dict(id='b',evidence='Разрешение получено.',obligations=[
        dict(text=old['text'],status='superseded'),dict(text='Заступать на смену.',status='active')])
    after, _, report = dated(before,dict(character_changes=[row]))
    assert not report['unresolved'], report['diagnostics']
    prior, new = after['world_state']['characters']['b']['obligations']
    assert prior['id']=='old' and prior['status']=='superseded' and new['status']=='active'
    assert old['status']=='active'


def test_repeated_fact_with_extra_subjects_does_not_change_its_identity():
    from backend.runtime_v3.models import Fact
    before = fixture()
    fact = Fact(id='notice',text='Справку запросили.',visibility='secret').model_dump()
    before['world_state']['facts']['notice'] = fact
    echo = dict(id='notice',text=fact['text'],visibility='secret',character_ids=['b'])
    after, _, report = dated(before,dict(facts=[echo]))
    assert not report['unresolved'], report['diagnostics']
    assert after['world_state']['facts']['notice']==fact
    assert 'b:notice' not in after['world_state']['knowledge']
    _, _, invalid = dated(before,dict(facts=[dict(echo,text='Справку отправили.')]))
    assert invalid['unresolved']


@pytest.mark.parametrize('ending', [True, False])
def test_chapter_inherits_explicit_shared_scene_not_a_shared_address(ending):
    before = fixture()
    before['world_state']['camera']['present_character_ids']=['a']
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=14,actor_ids=['a','b'],text='Соседи беседовали дома.')])
        delta = dict(hero_agency=dict(domains=[],choice='routine',conflicts_with_limits=False),
                     scene_steps=[dict(kind='occurrence',actor_ids=['a','b'],text='Соседи беседовали дома.')])
        if ending:
            delta['scene'] = dict(ending=dict(location_id='home',present_ids=['a','b']))
        return dict(coverage='interval',episodes=[dict(episode=1, delta=delta)])
    after, _, report = run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert not report['unresolved'], report['diagnostics']
    assert after['world_state']['camera']['present_character_ids']==(['a','b'] if ending else ['a'])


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


def test_addressed_npc_missing_from_author_cast_can_follow_up_in_the_same_episode():
    before = household(fixture())
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=1,actor_ids=['sonya'],
                text='Соня попросила Мёрф принести ведомость. Мёрф принесла её.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(scene_steps=[
            dict(kind='interaction', actor_id='sonya', target_ids=['murph'], outcome='completed',
                 text='Соня попросила Мёрф принести ведомость.'),
            dict(kind='occurrence', actor_ids=['murph'], text='Мёрф принесла ведомость.')]))])
    _, history, report = run_interval(before,dict(amount=2,unit='weeks',max_llm_calls=2),provide)
    assert not report['unresolved'], report['diagnostics']
    assert any(e['text']=='Мёрф принесла ведомость.' for e in history['events'])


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


@pytest.mark.parametrize('stage', ['adult', 'unknown', 'child'])
def test_explicit_interval_partnership_does_not_need_a_duplicate_dialogue_step(stage):
    def provide(stage, messages):
        if stage=='long_term_narrative':
            return dict(plan=[],episodes=[dict(day=0,actor_ids=['ilya','sonya'],text='Соня и Илья стали парой.')])
        return dict(coverage='interval',episodes=[dict(episode=1,delta=dict(
            hero_agency=dict(domains=['relationships'],choice='significant',conflicts_with_limits=False,assent_steps=[]),
            social_relation_changes=[dict(source_id='ilya',target_id='sonya',kind='partner',assertion='established',
                perceived_by=['sonya','ilya'],evidence='Соня и Илья согласились стать парой.')]))])
    before = household(fixture())
    npc = next(cid for cid in ('ilya','sonya') if cid != before['world_state']['camera']['controlled_actor_id'])
    before['world_state']['characters'][npc].update(developmental_stage=stage, birth_date=None)
    after,_,report=run_interval(before,dict(amount=2,unit='weeks',autonomy='natural',max_llm_calls=2),provide)
    assert any(r['kind']=='partner' for r in after['world_state']['objective_relations'].values()) == (stage!='child'),report['diagnostics']
    assert after['world_state']['characters'][npc]['developmental_stage'] == stage


def test_nested_dependency_preserves_order_and_does_not_mutate_saved_wire():
    from backend.runtime_v3.long_term_interval import episode_observations
    wire = dict(episodes=[dict(episode=3,depends_on=[1],delta=dict(depends_on=[1,2]))])
    assert episode_observations(wire)['episodes'] == [dict(episode=3,depends_on=[1,2],delta={})]
    assert wire['episodes'][0]['delta']['depends_on']==[1,2]


def test_domain_participants_exist_even_when_steps_are_compiled_later():
    from backend.runtime_v3.long_term_interval import episode_participants
    delta = dict(reproductive_events=[dict(gestational_actor_id='a', impregnating_actor_id='b')],
                 development_evidence=[dict(actor_id='c')])
    assert set(episode_participants(delta, {})) == {'a','b','c'}
    assert list(episode_participants(dict(births=[dict(pregnancy_id='p')]),
                dict(pregnancies={'p':dict(gestational_actor_id='a')}))) == ['a']


def test_nested_role_and_result_do_not_erase_the_move():
    def provide(stage, messages):
        if stage == 'long_term_narrative':
            return dict(plan=[], episodes=[dict(day=0, actor_ids=['b'], text='Начал учиться.')])
        return dict(coverage='interval', episodes=[dict(episode=1, delta=dict(
            scene_steps=[dict(kind='occurrence', actor_ids=['b'], text='Пришёл на занятия.')],
            results=[dict(learned='Получил расписание.', perceived_by=['b'])],
            observed_roles=[dict(actor_id='b', phase='started', kind='education',
                                 title='Колледж', evidence='Начал учиться.')]))])
    after, _, report = run_interval(fixture(),dict(amount=2, unit='weeks', max_llm_calls=2),provide)
    assert not report['unresolved'], report['diagnostics']
    assert any(r['title']=='Колледж' for r in after['world_state']['roles'].values())
    assert any(f['text']=='Получил расписание.' for f in after['world_state']['facts'].values())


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
