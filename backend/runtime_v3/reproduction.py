"""#41: accepted service events, deterministic outcomes, ordinary Characters.

This module extends StateResolver. It owns no persistence, knowledge store, clock,
random generator, genealogy or separate child model. Numbers are game policy.
"""
from copy import deepcopy
from hashlib import sha256
import json
from typing import Literal
from pydantic import Field
from backend.runtime_v3.models import (StrictModel, ReproductiveEvent, Pregnancy,
    NamingDecision, Character, Fact, ObjectiveRelation, PersonalityProfile,
    PersonalityItem, identity, fatal)
from backend.runtime_v3.space_time import pregnancy_deadline, projected_minute, actor_rate
from backend.runtime_v3.calendar import current_time, age_on, profile_of
from backend.runtime_v3.life import capabilities, _proof, _transition, validate_life_state
from backend.services.world_delta_errors import StructuralDeltaError


class ServiceClaim(StrictModel):
    id: str = Field(min_length=1, max_length=100)
    kind: Literal['sexual_intercourse', 'encounter_ended']
    source_event_id: str
    gestational_actor_id: str
    impregnating_actor_id: str
    protection: Literal['protected', 'unprotected', 'unknown'] = 'unknown'
    consent_actor_ids: list[str] = Field(max_length=2)
    parent_ids: list[str] = Field(default_factory=list, max_length=8)
    assertion: Literal['completed_consensual_adult_event']
    evidence: str = ""
    player_evidence: str = ''
    player_assertion: Literal['explicit_choice'] | None = None


class BirthSexObservation(StrictModel):
    """Extraction's reading of two texts, never a proposed canonical sex.

    An explicit null means no established disclosure (including speculation).
    Narrative and Event are assessed separately so fixing a summary cannot
    silently certify contradictory author prose.
    """
    child_id: str
    narrative_sex: Literal['male', 'female'] | None
    event_sex: Literal['male', 'female'] | None
    basis: Literal['not_disclosed', 'observation', 'announcement']
    source_actor_id: str | None = Field(default=None, description=(
        'Actual speaker of the announcement, never a nearby witness or parent. '
        'Use null if the Narrative speaker has no established canonical identity; '
        'do not invent a Character solely to fill this field.'))
    source_assertion: Literal['direct_observation', 'prior_knowledge'] | None = None
    perceived_by: list[str] = Field(default_factory=list, max_length=64)
    evidence: str = ''


class BirthClaim(StrictModel):
    pregnancy_id: str
    source_event_id: str
    assertion: Literal['birth_completed']
    sex_observations: list[BirthSexObservation] = Field(max_length=24)
    location_id: str | None = None
    disclosed_parent_ids: list[str] = Field(default_factory=list, max_length=8)
    # Explicit prose facts live on the existing card, not a child Appearance model.
    appearance: dict[str, str] = Field(default_factory=dict)
    evidence: str = ""


class NameClaim(StrictModel):
    id: str = Field(min_length=1, max_length=100)
    pregnancy_id: str
    child_id: str
    components: dict[str, str] = Field(default_factory=dict)
    display_name: str | None = None
    status: Literal['proposed', 'agreed', 'cancelled']
    decision_actor_ids: list[str] = Field(min_length=1, max_length=8)
    delegated_to: str | None = None
    replaces: str | None = None
    source_event_id: str
    evidence: str = ""
    player_evidence: str = ''
    player_assertion: Literal['explicit_choice'] | None = None


def unit(seed, purpose):
    return (int.from_bytes(sha256((seed+'\0'+purpose).encode()).digest()[:8], 'big') >> 11) / 2**53


def source(resolver, claim, events):
    from backend.runtime_v3.resolver import normalized
    event = events.get(claim['source_event_id'])
    if not event or not resolver.supported(claim):
        raise ValueError('current completed narrative event required')
    return event


def fact(s, fid, actors, predicate, value, text):
    s['facts'][fid] = Fact(id=fid, text=text, visibility='secret', character_ids=actors,
        claim=dict(subject_id=actors[0], predicate=predicate, value=str(value), scope=fid)).model_dump()
    return fid


def accepted_rows(resolver, raw, section, model, events, apply):
    for i, row in enumerate(raw.records.get(section, [])[:24]):
        before = deepcopy(resolver.state)
        history_before = deepcopy(vars(resolver.history))
        cards = len(resolver.cards)
        try:
            claim = model.model_validate(row).model_dump()
            event = source(resolver, claim, events)
            apply(resolver, claim, event)
            validate_life_state(resolver.state)
        except (ValueError, TypeError, KeyError) as exc:
            resolver.state.clear(); resolver.state.update(before)
            for k,previous in history_before.items(): getattr(resolver.history,k)[:]=previous
            del resolver.cards[cards:]
            resolver.warn(section,i,str(exc),code='reproduction_claim_invalid')


def intercourse(r, c, event):
    s=r.state; a=c['gestational_actor_id']; b=c['impregnating_actor_id']; pair=[a,b]
    if a == b or any(cid not in s['characters'] for cid in pair): raise ValueError('invalid participants')
    if not set(pair) <= set(event['participants']): raise ValueError('event participants do not match')
    eid=c['id'] if c['id'] in s['reproductive_events'] else identity('intercourse',a,b,c['id'])
    old=s['reproductive_events'].get(eid)
    if old:
        if old['participants'] != pair or old['protection'] != c['protection']:
            raise ValueError('canonical encounter identity conflict')
        if c['kind']=='encounter_ended' and not old['closed']:
            old['closed']=True
        return
    if c['kind']=='encounter_ended': raise ValueError('unknown encounter')
    # One continuous encounter is one attempt, even if Extraction changes a label.
    for previous in s['reproductive_events'].values():
        if previous['closed'] or set(previous['participants']) != set(pair):
            continue
        # A separate dated event days later is not a continuation. Use
        # the earliest possible time, never merely the end of a time skip.
        earliest = event.get('minute')
        if earliest is None:
            earliest = r.before['meta']['world_time']
        if (r.scene_version >= 11 and earliest - previous['latest_minute'] >= 1440
                and previous['source_event_id'] != event['id']):
            previous['closed'] = True
        else:
            raise ValueError('continuous encounter already processed; close it before a new encounter')
    policy=s['reproduction_policy']
    for cid in pair:
        actor=s['characters'][cid]
        from backend.runtime_v3.space_time import experienced_age
        nature = actor.get('nature') or {}
        if nature and nature.get('reproduction') != 'applicable':
            raise ValueError('Применимость репродукции не установлена.')
        age = experienced_age(s, actor)
        if (actor['life_status']!='alive' or not capabilities(s,cid)['adult_eligible'] or
                age is not None and age < policy['adult_age']): raise ValueError('adult eligibility not established')
    if set(c['consent_actor_ids']) != set(pair): raise ValueError('consent required from each participant')
    if r.protected_actor_id in pair and (r.mode=='background' or not _proof(r,c)):
        raise ValueError('EXTERNAL consent requires explicit current player choice')
    if s['characters'][a]['reproductive_capability']!='can_become_pregnant' or s['characters'][b]['reproductive_capability']!='can_impregnate':
        raise ValueError('reproductive capability impossible or unknown')
    if any(p['gestational_actor_id']==a and p['status']!='born' for p in s['pregnancies'].values()):
        raise ValueError('active pregnancy already exists')
    if set(c['parent_ids'])-set(event['participants']): raise ValueError('unknown established parent')
    # Stable identity is not tied to model prose or an untracked random process.
    conceived=unit(eid,'conception') < policy[c['protection']]
    pid=identity('pregnancy',eid) if conceived else None
    lo=r.before['meta']['world_time']; hi=s['meta']['world_time']; exact=event.get('minute')
    if exact is not None and not lo<=exact<=hi: raise ValueError('event minute outside accepted interval')
    rec=ReproductiveEvent(id=eid,participants=pair,gestational_actor_id=a,impregnating_actor_id=b,
        protection=c['protection'],source_event_id=event['id'],evidence=c['evidence'],turn_id=r.turn_id,
        earliest_minute=lo,latest_minute=hi,exact_minute=exact,conceived=conceived,pregnancy_id=pid,policy=policy).model_dump()
    s['reproductive_events'][eid]=rec
    if not conceived: return
    weights=policy['child_weights']; roll=unit(eid,'count')*sum(weights); count=len(weights)
    for i,w in enumerate(weights):
        roll-=w
        if roll<0: count=i+1;break
    children=[dict(id=identity('character',pid,i),sex='female' if unit(eid,'sex:'+str(i))<.5 else 'male') for i in range(count)]
    pf=identity('fact',pid,'exists'); cf=identity('fact',pid,'count')
    sexfacts={ch['id']:identity('fact',pid,ch['id'],'sex') for ch in children}
    from backend.runtime_v3.models import ScheduledEvent
    due=(exact if exact is not None else hi)+policy['gestation_days']*1440
    s['scheduled_events'][pid]=ScheduledEvent(id=pid,description='pregnancy_due',
        character_ids=[a],due_minute=due,type='pregnancy_due').model_dump()
    s['pregnancies'][pid]=Pregnancy(id=pid,event_id=eid,gestational_actor_id=a,
        parent_ids=list(dict.fromkeys(c['parent_ids'])),earliest_minute=lo,latest_minute=hi,
        conception_minute=exact,due_minute=(exact if exact is not None else hi)+policy['gestation_days']*1440,
        children=children,fact_id=pf,count_fact_id=cf,sex_fact_ids=sexfacts).model_dump()
    if s['meta'].get('clocks') or actor_rate(s, s['characters'][a]) != 1:
        # Conception can precede the turn boundary. Charge that part at its origin.
        local_at_start = projected_minute(r.before, 'actors', a)
        conception = exact if exact is not None else hi
        rate = actor_rate(r.before, r.before['characters'][a])
        s['pregnancies'][pid]['local_due'] = str(local_at_start + (conception-lo)*rate + policy['gestation_days']*1440)
    # Objective assertions only. No Knowledge acquisition is inferred here.
    fact(s,pf,[a],'pregnancy',pid,'pregnancy:'+pid)
    fact(s,cf,[a],'child_count',count,'child_count:'+str(count))
    for ch in children: fact(s,sexfacts[ch['id']],[a],'child_sex',ch['sex'],'child_sex:'+ch['sex'])


def naming(r,c,event):
    s=r.state; p=s['pregnancies'].get(c['pregnancy_id'])
    if r.scene_version >= 11 and 'имя' in c['components'] and 'given_name' not in c['components']:
        c['components']['given_name'] = c['components'].pop('имя')
    if not p or c['child_id'] not in {x['id'] for x in p['children']}: raise ValueError('ambiguous or unknown child target')
    decision=set(c['decision_actor_ids'])
    if not decision <= set(p['parent_ids']): raise ValueError('unestablished decision maker')
    if c['status']=='agreed' and decision != set(p['parent_ids']): raise ValueError('all established decision makers must agree or delegate')
    external=r.protected_actor_id in decision
    prior=[n for n in s['naming_decisions'].values() if n['pregnancy_id']==p['id'] and n['child_id']==c['child_id']]
    if c['delegated_to'] is not None and (c['delegated_to'] not in decision or c['delegated_to']==r.protected_actor_id):
        raise ValueError('delegate must be an autonomous decision maker')
    delegated=any(n['delegated_to'] in decision and n['delegated_to'] is not None
        and r.protected_actor_id in n['decision_actor_ids']
        and n['status'] in ('proposed','agreed') for n in prior)
    participating=decision-{r.protected_actor_id} if delegated else decision
    if not participating <= set(event['participants']): raise ValueError('decision makers absent from event')
    if external and (c['status']!='proposed' or c['delegated_to']) and not delegated:
        if r.mode=='background' or not _proof(r,c): raise ValueError('EXTERNAL agreement/delegation requires player choice')
    if c['status']!='cancelled' and ((not c['components'] and not (c['delegated_to'] and c['status']=='proposed')) or len(c['components'])>8 or any(not k.strip() or not v.strip() or len(v)>200 for k,v in c['components'].items())):
        raise ValueError('explicit identity components required')
    nid=c['id'] if c['id'] in s['naming_decisions'] else identity('name',c['id']); existing=s['naming_decisions'].get(nid)
    if (r.scene_version >= 11 and existing and existing in prior and existing['status']=='proposed'
            and c['status']=='agreed' and c['replaces'] in (None, nid)):
        # Extraction often references the proposal itself. Keep both phases
        # with distinct provenance and a stable ID on repeated delivery.
        c['replaces'] = nid
        nid = identity('name', nid, 'agreed')
        existing = s['naming_decisions'].get(nid)
    if existing:
        if any(existing[k]!=c[k] for k in ('pregnancy_id','child_id','components','status','display_name','delegated_to')):
            raise ValueError('name decision identity conflict; use replaces')
        return
    replaced=s['naming_decisions'].get(c['replaces']) if c['replaces'] else None
    if c['replaces'] and (not replaced or replaced not in prior or replaced['status'] not in ('proposed','agreed')):
        raise ValueError('replacement target invalid')
    if c['status']=='cancelled' and not replaced: raise ValueError('cancellation needs target')
    if c['status']=='agreed' and any(n['status']=='agreed' and n is not replaced for n in prior):
        raise ValueError('existing agreed decision must be explicitly replaced')
    fid=identity('fact',nid)
    rec=NamingDecision(**{k:c[k] for k in NamingDecision.model_fields if k in c} | dict(id=nid,source_event_id=event['id'],fact_id=fid,established=c['status']=='agreed')).model_dump()
    old_replaced=deepcopy(replaced)
    if replaced: replaced['status']='cancelled' if c['status']=='cancelled' else 'replaced'
    s['naming_decisions'][nid]=rec
    fact(s,fid,p['parent_ids']+([c['child_id']] if c['child_id'] in s['characters'] else []),'naming',nid,c['evidence'])
    _transition(r,'naming',nid,None,dict(rec,character_ids=p['parent_ids']),c)
    if replaced: _transition(r,'naming',replaced['id'],old_replaced,dict(replaced,character_ids=p['parent_ids']),c)
    if r.scene_version >= 11 and c['status']=='agreed':
        # The people who actually made this decision know the chosen name.
        # A parent who delegated and wasn't present does not learn it remotely.
        event = dict(event, witnesses=sorted(set(event['witnesses']) | (participating & set(event['participants']))))
    reveal(r,event,[fid])
    if p['status']=='born' and c['status']=='agreed': apply_identity(r,p,c['child_id'],rec)


def reveal(r,event,fids):
    """Reuse #76, including witness/capability/background restrictions."""
    from backend.runtime_v3.knowledge import apply_knowledge
    from backend.runtime_v3.raw import RawTurnResult
    e=deepcopy(event); e['medium']='observation'; e['fact_ids']=list(set(e['fact_ids'])|set(fids))
    raw=RawTurnResult.parse(dict(final_scene={},knowledge_gained=[dict(actor_id=cid,fact_id=fid,
        source_event_id=e['local_id'],evidence=e['evidence']) for cid in e['witnesses'] for fid in fids]))
    apply_knowledge(r,raw,{e['local_id']:e})
    for row in r.history.events:
        if row['id']==e['id']: row['fact_ids']=e['fact_ids']


def apply_identity(r,p,cid,decision):
    actor=r.state['characters'][cid]
    actor['identity_components'].update(decision['components'])
    display=decision['display_name'] or decision['components'].get('given_name')
    if display:
        previous=actor.get('display_name')
        if previous and previous!=display:
            actor['name_history'].append(dict(previous=previous,current=display,minute=r.state['meta']['world_time'],
                date=current_time(r.state)['date'],turn_id=r.turn_id,evidence=decision['evidence'],fact_id=decision['fact_id'] if cid in r.state['facts'][decision['fact_id']]['character_ids'] else None))
        actor['display_name']=display


def apply_births(resolver, raw, events):
    for index, row in enumerate(raw.records['births']):
        try:
            # Parse the essential claim first. Optional appearance references
            # cannot invalidate an otherwise accepted birth of one or more children.
            fields = dict(row)
            observers = fields.pop('perceived_by', None) if resolver.scene_version >= 10 else None
            appearance = fields.pop('appearance', {})
            claim = BirthClaim.model_validate(fields).model_dump()
            pregnancy = resolver.state['pregnancies'].get(claim['pregnancy_id'])
            if pregnancy is None:
                raise ValueError('unknown pregnancy')
            children = {child['id'] for child in pregnancy['children']}
            if isinstance(appearance, dict):
                claim['appearance'] = {cid: text for cid, text in appearance.items()
                                       if cid in children and isinstance(text, str)}
            if claim['appearance'] != appearance:
                resolver.warn('births', index, 'Некорректные описания внешности опущены.',
                              field='appearance', code='birth_appearance_invalid')
            event = source(resolver, claim, events)
            if observers is not None:
                known = [cid for cid in dict.fromkeys(observers) if cid in resolver.state['characters']]
                if len(known) != len(set(observers)):
                    resolver.warn('births', index, 'Неизвестный наблюдатель.', field='perceived_by', code='unknown_character')
                event = dict(event, witnesses=known)
            birth(resolver, claim, event)
            validate_life_state(resolver.state)
        except StructuralDeltaError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            fatal(str(exc), 'birth_claim_invalid', repairable=True, section='births',
                  index=index, path=f'births[{index}]', action='extraction_repair')


def delivery_window_start(state, process, due):
    """The standard game calendar treats the last week as a delivery window.

    Only a completed birth can supply an earlier date. The due process
    still runs at the same deadline if there was no delivery. Custom
    gestation lengths and nonstandard clocks retain their exact timing.
    """
    origin = process.get('conception_minute')
    if origin is None:
        origin = process['latest_minute']
    if (origin is not None and not process.get('local_due') and due - origin == 280 * 1440
            and profile_of(state).get('system') != 'custom'):
        return due - 7 * 1440
    return due


def birth(r,c,event):
    s=r.state;p=s['pregnancies'].get(c['pregnancy_id'])
    if not p: raise ValueError('unknown pregnancy')
    observations = validate_birth_sex(r, c, event, p)
    if p['status']=='born': return
    mother=p['gestational_actor_id']
    if mother not in event['participants']: raise ValueError('birth event must establish gestational participant')
    if s['characters'][mother]['life_status']!='alive': raise ValueError('birth outcome needs a living gestational participant')
    now=event.get('minute',s['meta']['world_time'])
    if not r.before['meta']['world_time']<=now<=s['meta']['world_time']: raise ValueError('birth minute outside accepted interval')
    due = pregnancy_deadline(r.before, r.before['pregnancies'][p['id']]) if p['id'] in r.before['pregnancies'] else pregnancy_deadline(s,p)
    earliest = delivery_window_start(s, p, due) if due is not None and r.scene_version >= 11 else due
    if earliest is None or now<earliest: raise ValueError('pregnancy is not due under configured game policy')
    if c['location_id'] is not None and c['location_id'] not in s['locations']: raise ValueError('unknown birth location')
    parents=p['parent_ids']
    if r.scene_version >= 10 and not parents:
        # Older encounters can lack the optional parent list. Delivery
        # establishes the gestational parent. A separately disclosed parent
        # must belong to the recorded conception before gaining an edge.
        encounter=s['reproductive_events'].get(p['event_id'], {})
        participants=set(encounter.get('participants', []))
        if set(c['disclosed_parent_ids']) <= participants:
            parents=list(dict.fromkeys([mother, *c['disclosed_parent_ids']]))
            p['parent_ids']=parents
    date=current_time(s,now)['date'];fids=[]
    if set(c['disclosed_parent_ids'])-set(parents): raise ValueError('unestablished disclosed parent')
    for ch in p['children']:
        cid=ch['id']
        if cid in s['characters']: raise ValueError('child identity collision')
        temper={key:('low','moderate','high')[min(2,int(unit(cid,key)*3))] for key in ('activity','adaptability','sensitivity','intensity','sociability')}
        item=PersonalityItem(field='temperament',text=json.dumps(temper,sort_keys=True),source_ids=[event['id']]).model_dump()
        actor=Character(id=cid,location_id=c['location_id'],birth_date=date,birth_date_provenance=dict(source='birth_event',event_id=event['id']),life_status='alive',
            biological_sex=ch['sex'],developmental_stage='infant',personality=PersonalityProfile(items={'early_temperament':item}),values={},
            birth_provenance=dict(pregnancy_id=p['id'],event_id=event['id'],minute=now)).model_dump()
        s['characters'][cid]=actor
        names=[s['characters'][par]['identity_components'].get('family_name') for par in parents]
        if names and all(names) and len(set(names))==1 and s['reproduction_policy']['shared_family_name']:
            actor['identity_components']['family_name']=names[0]
        for decision in s['naming_decisions'].values():
            if decision['child_id']==cid and decision['status']=='agreed': apply_identity(r,p,cid,decision)
        # Empty name is intentional presentation metadata; never a canonical name.
        fields={}
        if c['appearance'].get(cid): fields['Внешность']=c['appearance'][cid]
        from backend.runtime_v3.models import AppearanceProfile
        actor['appearance']=AppearanceProfile(legacy_text=fields.get('Внешность','')).model_dump()
        r.cards.append(dict(id=cid,name='',fields=fields,aliases=[],is_player=False))
        bf=identity('fact',cid,'birth');actor['life_fact_id']=bf
        fact(s,bf,[cid,mother],'birth',date or now,c['evidence']);fids.append(bf)
        for par in parents:
            rid=identity('parent',par,cid);fid=identity('fact',rid)
            fact(s,fid,[par,cid],'parent',cid,c['evidence'])
            if par==mother or par in c['disclosed_parent_ids']: fids.append(fid)
            relation=ObjectiveRelation(id=rid,kind='parent',source_id=par,target_id=cid,since=now,since_date=date,
                evidence=c['evidence'],source_turn=r.turn_id,fact_id=fid).model_dump()
            s['objective_relations'][rid]=relation
            _transition(r,'objective_relations',rid,None,relation,dict(c,source_process_id=p['id']))
        _transition(r,'birth',cid,None,dict(actor,character_ids=[cid,*parents],fact_id=bf),dict(c,source_process_id=p['id']))
        if c['location_id']==s['camera']['location_id'] and mother in s['camera']['present_character_ids']:
            s['camera']['present_character_ids'].append(cid)
    p.update(status='born',birth_event_id=event['id'],birth_minute=now)
    if p['id'] in s['scheduled_events']: s['scheduled_events'][p['id']]['status']='resolved'
    # A witnessed birth reveals the outcome; unrelated characters receive nothing.
    # Witnessing delivery does not disclose an earlier naming conversation.
    # Names use their own accepted communication/observation Knowledge path.
    # Observing a delivery does not establish biological sex. Specific
    # observations/disclosures use the existing per-fact knowledge_gained path.
    reveal(r,event,[p['fact_id'],p['count_fact_id'],*fids])
    for observation in observations:
        if observation['basis'] == 'not_disclosed':
            continue
        perceived = dict(event, witnesses=observation['perceived_by'], evidence=observation['evidence'])
        reveal(r, perceived, [p['sex_fact_ids'][observation['child_id']]])


def validate_birth_sex(r, claim, event, pregnancy):
    """Validate all disclosures before creating any child. No prose parsing."""
    rows = claim['sex_observations']
    if r.scene_version >= 10:
        # Previously recorded v10 observations may be present. Keep consistent
        # disclosures only. A bad optional disclosure cannot invalidate delivery.
        sex_by_child = {ch['id']:ch['sex'] for ch in pregnancy['children']}
        accepted = []
        for index, row in enumerate(rows):
            if row['basis'] == 'not_disclosed':
                continue
            observers = row['perceived_by']
            if (row['child_id'] in sex_by_child and row['narrative_sex'] == sex_by_child[row['child_id']]
                    and all(cid in r.state['characters'] for cid in observers)):
                accepted.append(row)
            else:
                r.warn('births', index, 'Некорректное раскрытие сведений о ребёнке.', field='sex_observations',
                       code='birth_disclosure_invalid')
        return accepted
    children = {ch['id']: ch for ch in pregnancy['children']}
    ids = [row['child_id'] for row in rows]
    if len(ids) != len(set(ids)) or set(ids) != set(children):
        raise ValueError('sex_observations must assess every canonical child exactly once, including undisclosed sex')
    for row in rows:
        cid = row['child_id']
        path = dict(section='births', field='sex_observations', entity=cid,
                    source_ids=[pregnancy['id'], cid, event['local_id']])
        # A correction to Extraction cannot replace already streamed author text.
        # The diagnostic survives retry/reload; only a new authored scene is safe.
        if row['narrative_sex'] is not None and row['narrative_sex'] != children[cid]['sex']:
            fatal('Повествование противоречит установленным данным ребёнка. '
                  'Состояние до этого хода сохранено.',
                  'birth_narrative_sex_conflict', repairable=False, **path,
                  correction_ground=dict(kind='birth', child_id=cid, pregnancy_id=pregnancy['id'],
                                         established_sex=children[cid]['sex'], evidence=row.get('evidence') or event.get('evidence')),
                  action='reauthor_narrative')
        if row['event_sex'] != row['narrative_sex']:
            fatal('Описание пола в Event не соответствует интерпретации Narrative. '
                  'Перечитайте исходный текст; не заменяйте его каноном.',
                  'birth_event_sex_conflict', repairable=True, **path)
        recipients = row['perceived_by']
        if row['basis'] == 'not_disclosed':
            if row['narrative_sex'] is not None or recipients or row['source_actor_id'] or row['source_assertion']:
                raise ValueError('undisclosed/speculative sex grants no observation or Knowledge')
            continue
        if (row['basis'] == 'announcement' and row['source_assertion'] == 'direct_observation'
                and row['source_actor_id'] in event['participants']
                and row['source_actor_id'] not in recipients):
            # The typed source explicitly observed the outcome. A list of only
            # listeners must not leave the examining speaker unaware of it.
            recipients.append(row['source_actor_id'])
        if row['narrative_sex'] is None or not row['evidence'].strip() or not recipients:
            raise ValueError('sex disclosure needs an established narrative observation and actual recipients')
        if len(recipients) != len(set(recipients)) or not set(recipients) <= set(event['witnesses']):
            raise ValueError('sex recipients must be distinct witnesses of this birth Event')
        if any(not capabilities(r.state, actor)['can_perceive'] for actor in recipients):
            raise ValueError('sex recipient cannot perceive the birth source')
        if (not r.observed or r.mode == 'background') and set(recipients) & r.protected_knowledge_actor_ids:
            raise ValueError('background birth cannot disclose sex to protected observers')
        if row['basis'] == 'announcement':
            actor = row['source_actor_id']
            if actor is None:
                # An unnamed clinician can announce an observed birth outcome.
                # No canonical identity or Knowledge is invented for the source.
                # Recipients still require this Event's perception/witness proof.
                if row['source_assertion'] != 'direct_observation':
                    raise ValueError('unidentified speaker requires established direct observation, not assumed prior Knowledge')
                continue
            if actor not in event['participants'] or not row['source_assertion']:
                raise ValueError('announcement requires its established speaker and information source')
            if not capabilities(r.state, actor)['can_perceive']:
                raise ValueError('announcer cannot perceive the birth source')
            if row['source_assertion'] == 'prior_knowledge':
                key = actor + ':' + pregnancy['sex_fact_ids'][cid]
                if r.before['knowledge'].get(key, {}).get('status') != 'known':
                    raise ValueError('announcer did not previously know this child sex')
        elif row['source_actor_id'] or row['source_assertion']:
            raise ValueError('direct observations use perceived_by, not an invented speaker')
    # The general Knowledge path must not smuggle sex to other birth witnesses.
    # Its application is guarded before apply_knowledge in StateResolver.
    return rows


def validate_birth_knowledge(r, raw, events, *, rejected_event_ids=()):
    """Prevent generic Knowledge from bypassing the typed birth disclosure."""
    if r.scene_version >= 10:
        return  # Ordinary individual Knowledge is owned by the current contract.
    guarded = {}
    errors = []
    unvalidated_facts = set()
    for index, row in enumerate(raw.records['births']):
        pregnancy_id = row.get('pregnancy_id') if isinstance(row, dict) else None
        pregnancy = r.state['pregnancies'].get(pregnancy_id) if isinstance(pregnancy_id, str) else None
        protected_facts = set(pregnancy['sex_fact_ids'].values()) if pregnancy else set()
        try:
            claim = BirthClaim.model_validate({k:v for k,v in row.items() if k != 'appearance'}
                                             if isinstance(row, dict) else row).model_dump()
        except ValueError as exc:
            unvalidated_facts.update(protected_facts)
            errors.append(StructuralDeltaError(str(exc), 'birth_claim_invalid', repairable=True,
                                              section='births', index=index))
            continue
        p = r.state['pregnancies'].get(claim['pregnancy_id'])
        event = events.get(claim['source_event_id'])
        if p and claim['source_event_id'] in rejected_event_ids:
            continue
        if not p or not event:
            unvalidated_facts.update(protected_facts)
            errors.append(StructuralDeltaError('unknown pregnancy' if not p else 'current completed narrative event required',
                'birth_claim_invalid', repairable=True, section='births', index=index,
                source_ids=[claim['pregnancy_id'], claim['source_event_id']]))
            continue
        try:
            observations = validate_birth_sex(r, claim, event, p)
        except StructuralDeltaError as exc:
            unvalidated_facts.update(protected_facts)
            exc.path.update(index=index, path=f'births[{index}].sex_observations')
            errors.append(exc)
            continue
        except (ValueError, TypeError, KeyError) as exc:
            unvalidated_facts.update(protected_facts)
            errors.append(StructuralDeltaError(str(exc), 'birth_sex_observation_invalid', repairable=True,
                  section='births', index=index, field='sex_observations', entity=p['id']))
            continue
        allowed = {(actor, p['sex_fact_ids'][o['child_id']]) for o in observations
                   for actor in o['perceived_by'] if o['basis'] != 'not_disclosed'}
        for fid in p['sex_fact_ids'].values():
            guarded.setdefault(fid, set()).update((actor, event['local_id']) for actor, fact_id in allowed if fact_id == fid)
    for index, item in enumerate(raw.records['knowledge_gained']):
        if not isinstance(item, dict): continue
        fid = item.get('fact_id')
        if not isinstance(fid, str) or fid not in guarded:
            continue  # Ordinary malformed Knowledge keeps its existing local diagnostics.
        actor, source_id = item.get('actor_id'), item.get('source_event_id')
        if not isinstance(actor, str) or not isinstance(source_id, str) or (actor, source_id) not in guarded[fid]:
            unvalidated_facts.add(fid)
            errors.append(StructuralDeltaError('Знание пола не подтверждено наблюдением этого свидетеля.',
                  'birth_sex_knowledge_invalid', repairable=True, section='knowledge_gained', index=index))
    if errors:
        failure = StructuralDeltaError.combine(errors)
        # Internal dependency information, not an additional persistent store.
        failure.unvalidated_fact_ids = frozenset(unvalidated_facts)
        raise failure


def advance_due(state):
    """Certain process transition shared by ordinary and long-term progression."""
    changed = []
    for process in state['pregnancies'].values():
        deadline = pregnancy_deadline(state, process)
        if process['status'] == 'active' and deadline is not None and state['meta']['world_time'] >= deadline:
            process['status'] = 'due'
            changed.append(process)
    return changed


def apply_reproduction(r,raw,events):
    accepted_rows(r,raw,'reproductive_events',ServiceClaim,events,intercourse)
    advance_due(r.state)
    accepted_rows(r,raw,'naming_decisions',NameClaim,events,naming)
    apply_births(r, raw, events)


def context_projection(state, relevant, observer, extraction=False):
    """Only Extraction receives undisclosed outcomes; Narrative gets owned facts."""
    def knows(fid): return state['knowledge'].get(str(observer)+':'+fid,{}).get('status')=='known'
    pregnancies=[]
    processes=sorted(state.get('pregnancies',{}).values(), key=lambda p:(p['status']=='born',-p['due_minute'],p['id']))
    for p in processes:
        if not set([p['gestational_actor_id'],*p['parent_ids'],*(ch['id'] for ch in p['children'])]) & relevant: continue
        if extraction: pregnancies.append(deepcopy(p));continue
        if not knows(p['fact_id']): continue
        row={k:p[k] for k in ('id','gestational_actor_id')}
        due = pregnancy_deadline(state,p)
        row['due']=p['status']!='born' and due is not None and state['meta']['world_time']>=due
        if knows(p['count_fact_id']): row['child_count']=len(p['children'])
        slots=[dict(id=ch['id'],sex=ch['sex']) for ch in p['children'] if knows(p['sex_fact_ids'][ch['id']])]
        if slots: row['known_children']=slots
        pregnancies.append(row)
    pregnancies=pregnancies[:16]
    names=[deepcopy(n) for n in state.get('naming_decisions',{}).values()
        if n['pregnancy_id'] in {p['id'] for p in pregnancies} and (extraction or knows(n['fact_id']))]
    result={}
    if pregnancies: result['pregnancies']=pregnancies[:16]
    if names: result['naming_decisions']=names[-24:]
    if extraction:
        encounters=[e for e in state.get('reproductive_events',{}).values() if set(e['participants'])&relevant]
        if encounters: result['reproductive_events']=[{k:e[k] for k in ('id','participants','gestational_actor_id','impregnating_actor_id','protection','closed')} for e in encounters[-16:]]
    return result


def pregnancy_authoring_context(state, scope):
    """Private clock for the author. No child records, parentage or implied discovery."""
    focus = scope.present_actor_ids | scope.active_actor_ids | scope.observed_actor_ids
    rows = []
    now = state['meta']['world_time']
    for process in state['pregnancies'].values():
        actor = process['gestational_actor_id']
        if process['status'] != 'active' or actor not in focus:
            continue
        due = pregnancy_deadline(state, process)
        if due is None or due <= now:
            continue
        known = [cid for cid in sorted(focus)
                 if state['knowledge'].get(cid+':'+process['fact_id'],{}).get('status')=='known']
        clock = dict(actor_id=actor, due=current_time(state,due)['summary'], known_by=known)
        if not process.get('local_due'):
            clock['days_until_due'] = (due-now+1439)//1440
            if process.get('conception_minute') is not None:
                weeks, days = divmod((now-process['conception_minute'])//1440, 7)
                clock['elapsed_at_scene_start'] = dict(weeks=weeks, days=days)
        rows.append(clock)
    return rows


def birth_authoring_context(state, scope):
    """A scoped author constraint, never a POV fact or automatic disclosure.

    Remote processes do not enter the main scene. Background authoring uses its
    existing private camera and the same perception boundary.
    """
    observer = scope.pov_actor_id or scope.controlled_actor_id
    visible = scope.present_actor_ids | scope.observed_actor_ids
    if observer and (observer not in scope.present_actor_ids or not capabilities(state, observer)['can_perceive']):
        return []
    return [dict(pregnancy_id=p['id'], gestational_actor_id=p['gestational_actor_id'],
                 children=deepcopy(p['children']))
            for p in state['pregnancies'].values()
            if p['status'] != 'born' and (due := pregnancy_deadline(state,p)) is not None and due <= state['meta']['world_time']
            and p['gestational_actor_id'] in visible]


def private_fact_ids(state):
    from backend.runtime_v3.birth_identity import birth_fact_id
    ids=set()
    for p in state.get('pregnancies',{}).values(): ids.update([p['fact_id'],p['count_fact_id'],*p['sex_fact_ids'].values()])
    born={c['id'] for p in state.get('pregnancies',{}).values() if p['status']=='born' for c in p['children']}
    ids.update(birth_fact_id(state, cid) for cid in born)
    ids.update(state['characters'][cid]['life_fact_id'] for cid in born)
    ids.update(r['fact_id'] for r in state['objective_relations'].values() if r['target_id'] in born)
    ids.update(n['fact_id'] for n in state.get('naming_decisions',{}).values())
    ids.discard(None)  # Optional references are not facts.
    return ids


def appearance_adapter(snapshot, child_id):
    """Lossless #74 input boundary, not a speculative AppearanceProfile migration.

    Future #74 consumes this accepted source without modifying old snapshots.
    Unknown values stay absent. No phenotype generation or interpretation here.
    """
    actor=snapshot['world_state']['characters'][child_id]
    card=next((c for c in snapshot['character_cards'] if c['id']==child_id),{})
    from backend.runtime_v3.birth_identity import game_metadata,dob_metadata
    return deepcopy(dict(character_id=child_id,appearance_text=card.get('fields',{}).get('Внешность'),
        birth_provenance=game_metadata(actor),birth_date_provenance=dob_metadata(actor)))


def validate_reproduction(state):
    """Persisted cross-entity integrity; never erase a corrupt process and reroll."""
    actors=state['characters'];pregnancies=state['pregnancies'];events=state['reproductive_events']
    for cid,actor in actors.items():
        pid=actor.get('birth_provenance',{}).get('pregnancy_id')
        if pid is not None and (pid not in pregnancies or pregnancies[pid]['status']!='born' or cid not in {c['id'] for c in pregnancies[pid]['children']}):
            raise ValueError('birth provenance points to a missing or incompatible pregnancy/child')
    active=set();children=set()
    for eid,e in events.items():
        if eid!=e['id'] or set(e['participants'])!={e['gestational_actor_id'],e['impregnating_actor_id']} or len(e['participants'])!=2:
            raise ValueError('invalid reproductive event identity')
        if set(e['participants'])-actors.keys() or e['earliest_minute']>e['latest_minute']:
            raise ValueError('invalid reproductive participants/time')
        if e['conceived'] != (e['pregnancy_id'] is not None) or e['pregnancy_id'] is not None and e['pregnancy_id'] not in pregnancies:
            raise ValueError('orphan conception outcome')
    for pid,p in pregnancies.items():
        e=events.get(p['event_id'])
        if pid!=p['id'] or not e or e['pregnancy_id']!=pid or e['gestational_actor_id']!=p['gestational_actor_id']:
            raise ValueError('invalid pregnancy provenance')
        if set(p['parent_ids'])-actors.keys() or len(set(p['parent_ids']))!=len(p['parent_ids']): raise ValueError('invalid parents')
        if p['earliest_minute']>p['latest_minute'] or p['due_minute']<(p['conception_minute'] if p['conception_minute'] is not None else p['latest_minute']): raise ValueError('invalid pregnancy timing')
        if p['status']!='born':
            if p['gestational_actor_id'] in active: raise ValueError('duplicate active pregnancy')
            active.add(p['gestational_actor_id'])
        for child in p['children']:
            cid=child['id']
            if cid in children: raise ValueError('duplicate child slot')
            children.add(cid)
            if p['status']=='born':
                actor=actors.get(cid)
                if not actor or actor['biological_sex']!=child['sex'] or actor['birth_provenance'].get('pregnancy_id')!=pid:
                    raise ValueError('birth identity/outcome mismatch')
            elif cid in actors: raise ValueError('unborn child already exists')
        fids=[p['fact_id'],p['count_fact_id'],*p['sex_fact_ids'].values()]
        if set(p['sex_fact_ids'])!={c['id'] for c in p['children']} or set(fids)-state['facts'].keys():
            raise ValueError('missing pregnancy assertions')
        for child in p['children']:
            claim = state['facts'][p['sex_fact_ids'][child['id']]].get('claim') or {}
            if claim.get('predicate') != 'child_sex' or claim.get('value') != child['sex']:
                raise ValueError('child sex Fact contradicts canonical pregnancy outcome')
    for nid,n in state['naming_decisions'].items():
        p=pregnancies.get(n['pregnancy_id'])
        if nid!=n['id'] or not p or n['child_id'] not in {c['id'] for c in p['children']} or n['fact_id'] not in state['facts']:
            raise ValueError('invalid naming target')
        if set(n['decision_actor_ids'])-set(p['parent_ids']): raise ValueError('invalid naming decision maker')
        if n['replaces'] is not None and n['replaces'] not in state['naming_decisions']: raise ValueError('orphan naming replacement')


def known_birth(state, cid, observer):
    from backend.runtime_v3.birth_identity import birth_fact_id, is_game_birth
    if cid == observer or not is_game_birth(state, cid):
        return True
    fid = birth_fact_id(state, cid)
    return fid is not None and state['knowledge'].get(f'{observer}:{fid}', {}).get('status') == 'known'


def birth_name(state,cid,observer):
    actor=state['characters'][cid]
    # Canonical unnamed is None. This is only an authorized read projection.
    name=None
    for decision in state['naming_decisions'].values():
        if decision['child_id']==cid and decision.get('established') and (cid == observer or state['knowledge'].get(
                str(observer)+':'+decision['fact_id'],{}).get('status')=='known'):
            name=decision['display_name'] or decision['components'].get('given_name') or name
    return name or ''
