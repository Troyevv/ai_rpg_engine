"""Extraction/6: ordered semantic sources compiled into existing domain records.

Only this boundary accepts the external envelope. No prose interpretation lives
here. Local IDs are model labels; generated IDs/order/origins are server owned.
"""
from copy import deepcopy
from functools import lru_cache
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from backend.runtime_v3.models import fatal, identity
from backend.runtime_v3.raw import RawTurnResult, SECTIONS, OPTIONAL_SECTIONS, SECTION_BUDGETS, PerceivedClaim, compile_semantic


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class InputSource(StrictModel):
    quote: str = Field(min_length=1)
    meaning: Literal['preserved', 'changed', 'uncertain']
    # Omit when the selected and achieved targets agree; partial outcomes retain
    # the separately intended set instead of fabricating successful recipients.
    intended_target_ids: list[str] | None = None


class MovementInputSource(StrictModel):
    quote: str = Field(min_length=1)
    meaning: Literal['preserved', 'changed', 'uncertain']


class Step(StrictModel):
    id: str = Field(min_length=1)
    text: str = Field(min_length=1)
    evidence: str = ''
    input_source: InputSource | None = None
    advance_candidate_ids: list[str] = Field(default_factory=list, max_length=3)
    minute: int | None = Field(default=None, ge=0)
    timing: Literal['after_previous','simultaneous','uncertain'] = 'after_previous'


class MovementFields(Step):
    kind: Literal['movement']
    assertion: Literal['intent', 'preparation', 'attempt', 'departure', 'completed_arrival']
    endpoint: str | None = None
    involuntary_source_id: str | None = None


class MovementStep(MovementFields):
    actor_id: str


class GroupMovementStep(MovementFields):
    actor_ids: list[str] = Field(min_length=1)
    assertion: Literal['intent', 'preparation', 'attempt', 'departure', 'completed_arrival', 'local_exit']


class InteractionStep(Step):
    kind: Literal['interaction']
    actor_id: str
    target_ids: list[str]
    outcome: Literal['completed', 'partial', 'attempted', 'deferred', 'not_performed']
    channel: Literal['physical', 'call'] = 'physical'


class InformationStep(Step):
    kind: Literal['information']
    source_actor_id: str | None
    target_ids: list[str] = Field(default_factory=list)
    medium: Literal['conversation', 'observation', 'discovery', 'testimony', 'message']
    channel: Literal['physical', 'call'] | None = None
    claims: list[PerceivedClaim] = Field(min_length=1, max_length=16)


class OccurrenceStep(Step):
    """Non-contact domain source (birth, objective event, witnessed action)."""
    kind: Literal['occurrence']
    actor_ids: list[str]
    fact_ids: list[str] = Field(default_factory=list)
    witnesses: list[str] = Field(default_factory=list)
    location_id: str | None = None


STEP = TypeAdapter(Annotated[MovementStep | InteractionStep | InformationStep | OccurrenceStep,
                             Field(discriminator='kind')])


class TravellingInteraction(InteractionStep):
    during_step_id: str | None = None


class TravellingInformation(InformationStep):
    during_step_id: str | None = None


GROUP_STEP = TypeAdapter(Annotated[GroupMovementStep | TravellingInteraction | TravellingInformation | OccurrenceStep,
                                   Field(discriminator='kind')])


class MovementV8(GroupMovementStep):
    input_source: MovementInputSource | None = None


STEP_V8 = TypeAdapter(Annotated[MovementV8 | TravellingInteraction | TravellingInformation | OccurrenceStep,
                                Field(discriminator='kind')])


MAX_SCENE_STEPS = 64


def step_adapter(version):
    return STEP_V8 if version >= 8 else GROUP_STEP if version >= 7 else STEP


def movers(step):
    return step.actor_ids if isinstance(step, GroupMovementStep) else [step.actor_id]


def project_schema(schema, *, version=6, camera_mode=None):
    """Replace, never supplement, the duplicate model-facing representations."""
    props = schema['properties']
    for section,(limit,_) in SECTION_BUDGETS.items():
        if section in props:props[section]['maxItems']=limit
    # Existing NPC review accepts partial cards and marks them pending_review.
    promotion=props['promotions']['items']
    if version >= 11:
        props['character_changes']['items']['properties']['corrects_birth_date'] = dict(
            type='string', description='Прежняя ошибочно сообщённая дата YYYY-MM-DD, если в сцене её прямо исправили.')
        # A top-level place has no parent, just as in the stored Location.
        item = props['possession_deltas']['items']
        item['required'] = [key for key in item['required']
                            if key not in ('expected_revision', 'assertion', 'significance', 'fact_id')]
        props['locations']['items']['properties']['parent_id'] = {'type': ['string', 'null']}
        promotion['properties']['portrait_form'] = dict(type='string', enum=['human', 'neutral'],
            description='Графическая форма нового NPC: human только для установленного человеческого облика, neutral для иного.')
    promotion['properties']['fields'].pop('required', None)
    promotion['required']=[key for key in promotion.get('required',[]) if key!='character']
    for section in ('possession_deltas','appearance_deltas','development_evidence'):
        for field in ('player_evidence','player_assertion'):
            props[section]['items']['properties'].pop(field,None)
            props[section]['items']['required']=[key for key in props[section]['items'].get('required',[]) if key!=field]
    props['scheduled_event_changes']['items']['properties']['location_id'] = {'type':['string','null']}
    scene = props.pop('final_scene')
    for name in ('events', 'movements', 'information_events', 'knowledge_gained', 'player_agency'):
        props.pop(name, None)
    for name in ('location_id', 'present_character_ids', 'observed_character_ids'):
        scene['properties'].pop(name, None)
    scene['required'] = [k for k in scene.get('required', []) if k in scene['properties']]
    # Optional composition override is visibility, never geography. The actor
    # camera's subject cannot be overridden by the provider.
    scene['properties'].update(
        visible_character_ids={'type':'array', 'items':{'type':'string'}},
        observed_character_ids={'type':'array', 'items':{'type':'string'}},
        observer_location_id={'type':['string','null']})
    if version >= 7 and camera_mode == 'actor':
        scene['properties'].pop('observer_location_id')
    if version >= 9:
        for record in (props['value_deltas']['items'],
                       props['personality_deltas']['items']['properties']['operations']['items']):
            for field in ('expected_revision', 'expected_text'):
                record['properties'].pop(field)
                record['required'].remove(field)
        choice = props['choices']['items']
        for field in ('action', 'speech'):
            choice['properties'].pop(field, None)
        choice['properties']['index'] = dict(type='integer', minimum=0, maximum=5)
        choice['required'] = ['index', 'grounding']
    steps = step_adapter(version).json_schema()
    if version >= 9:
        for definition in steps['$defs'].values():
            if 'timing' in definition.get('properties', {}):
                definition['required'].remove('id')
        info = steps['$defs']['TravellingInformation']
        info['required'].remove('text')
        inline_claim = {'required':['fact'], 'properties':{'fact':{'type':'object', 'required':['text']}}}
        info['anyOf'] = [{'required':['text']}, {'properties':{'claims':{
            'minItems':1, 'maxItems':1, 'items':inline_claim}}}]


    schema.setdefault('$defs', {}).update(steps.pop('$defs', {}))
    props.update(scene=scene, scene_steps={'type':'array', 'maxItems':MAX_SCENE_STEPS, 'items':steps},
        agency_findings={'type':'array','items':{'type':'object','additionalProperties':False,
            'properties':{'narrative_evidence':{'type':'string'},
                'classification':{'enum':['unauthorized_choice','uncertain','incidental_detail']}},
            'required':['narrative_evidence','classification']}})
    schema['required'] = ['scene', 'scene_steps']
    from backend.runtime_v3.scene_schema import project_structure
    project_structure(schema, movement_type='MovementV8' if version >= 8 else 'GroupMovementStep' if version >= 7 else 'MovementStep', interaction_type='TravellingInteraction' if version >= 7 else 'InteractionStep')
    if version >= 10:
        # The same compiler owns Events and Knowledge. The wire asks only for
        # the actual new positions, propositions and their recipients.
        schema['required'] = []
        scene['required'] = []
        promotion['required'] = ['id', 'name']
        scene['properties'].pop('due_birth_assessments', None)
        if version >= 11 and 'naming_decisions' in props:
            naming = props['naming_decisions']['items']
            naming['required'] = [key for key in naming['required'] if key != 'source_event_id']
        for section in ('births', 'reproductive_events', 'development_evidence'):
            if section not in props:
                continue
            item = props[section]['items']
            item['required'] = [key for key in item['required'] if key not in ('source_event_id', 'sex_observations')]
            if section == 'development_evidence':
                item['required'] = ['actor_id', 'meaning']
            if section in ('births','development_evidence'):
                item['properties']['perceived_by'] = {'type':'array','items':{'type':'string'},'maxItems':64}
        props['life_changes']['items']['properties']['perceived_by'] = {
            'type':'array', 'items':{'type':'string'}, 'maxItems':16,
            'description':'Кому стало известно об указанном жизненном статусе.'}
        from backend.runtime_v3.life_operations import wire_schema
        wire_schema(props, version)
        scene['properties']['ending'] = dict(type='object', additionalProperties=False,
            required=['location_id','present_ids'], properties=dict(location_id={'type':'string','minLength':1},
            present_ids={'type':'array','items':{'type':'string','minLength':1},'uniqueItems':True,'maxItems':64}))
        if version >= 11:
            props['thread_changes']['items']['properties']['perceived_by'] = {
                'type':'array','items':{'type':'string'},'maxItems':64}
            scene['properties']['end_time'] = dict(type='object', additionalProperties=False,
                required=['day_offset', 'time'], properties=dict(day_offset=dict(type='integer', minimum=0),
                time=dict(type='string', pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')))
        props.pop('agency_findings', None)
        props.pop('chronology_claims', None)
        for step in schema['$defs'].values():
            fields = step.get('properties', {})
            if 'timing' in fields:
                for key in ('during_step_id','input_source','involuntary_source_id'):
                    fields.pop(key,None)
                if fields.get('kind',{}).get('const') in ('movement','information'):
                    step['required'] = [k for k in step['required'] if k not in ('text','assertion','source_actor_id','medium')]
                    step.pop('anyOf',None)
        for condition in schema['$defs']['MovementV8']['allOf']:
            condition['if']['required'] = ['assertion']
        claim = schema['$defs']['PerceivedClaim']
        claim['required'] = [k for k in claim['required'] if k not in ('assertion','status')]
        if version >= 11:
            # The common case needs only what was learned and by whom.
            # Fact with metadata and an existing fact_id remain alternatives.
            claim['properties']['text'] = dict(type='string', minLength=1, pattern=r'\S')
            claim['oneOf'].append(dict(required=['text']))
    return schema


@lru_cache(maxsize=16)
def input_schema(version=6, camera_mode=None, *, voice=False, social=False):
    from backend.runtime_v3.raw import prompt_schema
    return prompt_schema(social=social, semantic_slice=True, scene_sequence=True, spatial_version=version, camera_mode=camera_mode, consequence_first=True,
                         explicit_departures=True, grounded_choices=True, player_agency_required=True,
                         communication=True if voice else None, voice=voice)


def state_input_schema(version, state):
    from backend.runtime_v3.remote import active_call
    camera = state['camera'] if state else {}
    call = active_call(state, camera.get('controlled_actor_id')) if version >= 10 and state else None
    return input_schema(version, camera.get('mode'), social=bool(state and state['meta']['communication'].get('social')), voice=bool(call and call['status'] == 'answered'))


def report_signature(claim):
    if not isinstance(claim, dict):
        return None
    c = dict(claim)
    assertion = c.setdefault('assertion','testimony')
    c.setdefault('status','suspected' if assertion == 'rumor' else 'known')
    fact = c.get('fact')
    if isinstance(fact, dict) and 'id' not in fact and isinstance(fact.get('text'),str):
        c['fact'] = dict(fact)
        c['fact'].setdefault('visibility','secret')
        c['fact'].pop('character_ids', None)
    return c


def expand_report(step):
    """Translate a short proposition into the existing private inline Fact path."""
    if not isinstance(step, dict) or not isinstance(step.get('claims'), list):
        return
    for claim in step['claims']:
        if (isinstance(claim, dict) and 'text' in claim
                and claim.get('fact') is None and claim.get('fact_id') is None):
            claim['fact'] = dict(text=claim.pop('text'))


def detached_claims(row, steps):
    """A detached summary may echo part of an ordered report. Keep new claims."""
    if (row.keys() - {'kind','source_actor_id','claims'} or not isinstance(row.get('claims'), list)
            or not row['claims']):
        return row
    reported = [(report_signature(c), c) for step in steps
                if isinstance(step, dict) and step.get('kind') == 'information'
                and ('source_actor_id' not in row or step.get('source_actor_id') == row['source_actor_id'])
                and isinstance(step.get('claims'), list) for c in step['claims'] if isinstance(c, dict)]
    remaining = []
    for claim in row['claims']:
        signature = report_signature(claim)
        matches = [c for key,c in reported if key == signature]
        if len(matches) != 1:
            remaining.append(claim)
            continue
        # Summary output sometimes supplies subject links while the ordered
        # report supplies the speaker. Do not equate different subject lists.
        original, echo = matches[0].get('fact'), claim.get('fact')
        if isinstance(echo, dict) and 'character_ids' in echo:
            subjects = echo['character_ids']
            if (not isinstance(subjects,list) or not all(isinstance(s,str) for s in subjects)
                    or original.get('character_ids',subjects) != subjects):
                remaining.append(claim)
            else:
                original['character_ids'] = subjects
    return dict(row, claims=remaining) if remaining else None


def decode(payload, *, version=6):
    if isinstance(payload, str):
        try:
            from backend.runtime_v3.structured_payload import object_payload
            payload, _ = object_payload(payload)
        except (ValueError, TypeError):
            fatal('Некорректный JSON Extraction/6.', 'raw_root_invalid', repairable=True)
    if version >= 10 and isinstance(payload, dict):
        payload = {'scene': {}, 'scene_steps': [], **payload}
        if version >= 11:
            payload = deepcopy(payload)
            for step in payload['scene_steps'] if isinstance(payload['scene_steps'], list) else ():
                if isinstance(step, dict) and step.get('kind') == 'information':
                    expand_report(step)
        # Some live replies place explicit information steps in their own array.
        # Keep the same identity, recipient, dependency and section-budget rules.
        misplaced = payload.get('information')
        if version >= 11 and isinstance(misplaced, dict) and isinstance(misplaced.get('claims'), list):
            misplaced = [misplaced]
        steps = payload['scene_steps']
        if isinstance(steps, list) and isinstance(misplaced, list) and len(steps)+len(misplaced) <= MAX_SCENE_STEPS:
            accepted, unknown = [], []
            for row in misplaced:
                if (version >= 11 and isinstance(row, dict) and 'kind' not in row
                        and isinstance(row.get('claims'), list) and row['claims']):
                    row = dict(row, kind='information')
                if isinstance(row, dict) and row.get('kind') == 'information':
                    if version >= 11:
                        expand_report(row)
                        row = detached_claims(row, steps)
                    if row is not None:
                        accepted.append(row)
                else:
                    unknown.append(row)
            payload['scene_steps'] = [*steps, *accepted]
            if unknown:
                payload['information'] = unknown
            else:
                del payload['information']
        for field in ('agency_findings','chronology_claims'):
            payload.pop(field, None)
    if not isinstance(payload, dict) or not isinstance(payload.get('scene_steps'), list) or not isinstance(payload.get('scene'), dict):
        fatal('Ожидается Extraction/6: scene_steps и scene.', 'raw_root_invalid', repairable=True)
    result = payload if version >= 11 else deepcopy(payload)
    if version >= 9:
        ids = {s['id'] for s in result['scene_steps'] if isinstance(s, dict) and isinstance(s.get('id'), str)}
        for index, step in enumerate(result['scene_steps']):
            if version >= 10 and isinstance(step,dict):
                # Accept prior annotations on reprocessing; they grant no
                # authority over the published prose or over another actor.
                for field in ('input_source','during_step_id','involuntary_source_id'):
                    step.pop(field,None)
                if step.get('kind')=='movement':
                    step.setdefault('assertion','completed_arrival')
                    step.setdefault('text','Изменение местоположения')
                if step.get('kind')=='information':
                    step.setdefault('source_actor_id',None)
                    step.setdefault('medium','discovery')
                    step.setdefault('text','Полученные сведения')
                    for claim in step['claims'] if isinstance(step.get('claims'),list) else []:
                        if isinstance(claim,dict):
                            claim.setdefault('assertion','testimony')
                            claim.setdefault('status','suspected' if claim['assertion']=='rumor' else 'known')

            if isinstance(step, dict) and 'id' not in step:
                label = f'step-{index+1}'
                while label in ids:
                    label += '_'
                step['id'] = label
                ids.add(label)
    return result


def declared_actors(payload, state):
    known = set(state['characters']) if state is not None else set()
    promotions = payload.get('promotions', [])
    if isinstance(promotions, list):
        known.update(p['id'] for p in promotions
                     if isinstance(p, dict) and isinstance(p.get('id'), str))
    return known


def normalize_motivation_lists(payload, state, warnings):
    """Some replies echo the context's active-record shape in a string list."""
    from backend.runtime_v3.lifecycle import TERMINAL, OPEN
    rows = payload.get('character_changes')
    if not isinstance(rows, list):
        return
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        for field in ('goals', 'intentions', 'obligations'):
            proof = row.get('player_evidence')
            if (isinstance(proof, dict) and isinstance(proof.get(field), str)
                    and isinstance(row.get(field), list) and len(row[field]) == 1):
                # Only the container changes. The player-input check still
                # verifies the quote before accepting the single decision.
                proof[field] = [proof[field]]
            changes = row.get(field+'_updates')
            for change in list(changes) if isinstance(changes, list) else []:
                if (isinstance(change, dict) and change.get('status') == 'still_active'
                        and change.get('assertion', 'still_active') == 'still_active'
                        and isinstance(change.get('id'), str) and isinstance(row.get('id'), str)):
                    active = any(isinstance(r, dict) and r['id'] == change['id'] and r['status'] == 'active'
                                 for r in state['characters'].get(row['id'], {}).get(field, []))
                    if not active:
                        # A stale acknowledgement has no change to apply.
                        # Keep independent updates, never reopen a closed plan.
                        if change.keys() <= {'id','status','assertion','evidence','expected_revision'}:
                            changes.remove(change)
                            warnings.append(dict(section='character_changes', index=index, field=field,
                                code='inactive_motivation_echo', action='omit_echo', entity=change['id']))
                        continue
                    change.update(status='active', assertion='still_active')
                    warnings.append(dict(section='character_changes', index=index, field=field,
                                         code='motivation_assertion_in_status', action='bind_existing_records'))
            values = row.get(field)
            if not isinstance(values, list) or not any(isinstance(v, dict) for v in values):
                continue
            texts, updates = [], []
            for value in values:
                if isinstance(value, str):
                    texts.append(value)
                elif (isinstance(value, dict) and value.get('status') == 'active'
                      and isinstance(value.get('id'), str) and isinstance(value.get('text'), str)
                      and 'expected_revision' in value and field+'_updates' not in row
                      and value.keys() <= {'id', 'text', 'status', 'expected_revision', 'evidence'}
                      and (value.get('evidence') or row.get('evidence'))):
                    # Preserve the ID, text and revision. The lifecycle owner
                    # diagnoses stale or rewritten plans independently.
                    updates.append(dict(value, evidence=value.get('evidence') or row['evidence']))
                elif (isinstance(value, dict)
                      and ((value.get('status') in TERMINAL and 'assertion' not in value)
                           or (value.get('status') == 'active' and value.get('assertion') == 'still_active'
                               and isinstance(value.get('id'), str)))
                      and value.keys() <= {'id', 'text', 'status', 'revision', 'evidence', 'assertion'}
                      and isinstance(row.get('id'), str)
                      and (row['id'] != state['camera']['controlled_actor_id']
                           or value['status'] in ('completed', 'superseded', 'cancelled')
                           and isinstance(value.get('id'), str))
                      and field+'_updates' not in row and (value.get('evidence') or row.get('evidence'))):
                    # The period can echo the compact list shown to the author.
                    # Bind only an unambiguous exact match to the same actor.
                    records = state['characters'].get(row['id'], {}).get(field, [])
                    matches = [r for r in records if isinstance(r,dict) and r['status'] in OPEN and r['text'] == value.get('text')
                               and r['id'] == value.get('id', r['id'])]
                    if len(matches) != 1:
                        break
                    prior = matches[0]
                    if value.get('assertion') == 'still_active' and prior['status'] != 'active':
                        break
                    updates.append(dict(id=prior['id'], status=value['status'], evidence=value.get('evidence') or row['evidence'],
                                        expected_revision=value.get('revision', prior.get('revision', 0))))
                    if value.get('assertion') == 'still_active':
                        updates[-1]['assertion'] = 'still_active'
                elif (isinstance(value, dict) and isinstance(value.get('text'), str)
                      and value.get('status', 'active') == 'active' and not value.get('revision')
                      and not value.get('dependencies') and not value.get('review_required')
                      and value.keys() <= {'id','text','status','revision','dependencies','review_required','evidence'}
                      and isinstance(value.get('evidence', ''), str)):
                    texts.append(value['text'])
                else:
                    break
            else:
                # The ordinary Resolver still checks player input and owns IDs.
                if texts:
                    row[field] = texts
                else:
                    del row[field]  # A lifecycle update is not a request to clear active plans.
                if updates:
                    row[field+'_updates'] = updates
                    warnings.append(dict(section='character_changes',index=index,field=field,
                                         code='motivation_status_in_list',action='bind_existing_records'))
                warnings.append(dict(section='character_changes',index=index,field=field,
                                     code='motivation_record_in_text_list',action='use_active_texts'))


def normalize_step_locations(payload, state, warnings):
    """Ignore repeated geography only when the ordered route already supplies it."""
    positions = {cid: c.get('location_id') for cid, c in state['characters'].items()}
    for index, step in enumerate(payload['scene_steps']):
        if not isinstance(step, dict):
            continue
        location = step.get('location_id')
        redundant = False
        actor = step.get('actor_id')
        if step.get('kind') == 'interaction' and isinstance(actor, str):
            redundant = step.get('channel', 'physical') == 'physical' and positions.get(actor) == location
        elif step.get('kind') == 'movement':
            actors = step.get('actor_ids')
            if not isinstance(actors, list) or not actors or not all(isinstance(a, str) for a in actors):
                continue
            endpoint = step.get('endpoint')
            if step.get('assertion') == 'departure' and endpoint is None:
                redundant = all(positions.get(a) == location for a in actors)
            elif step.get('assertion') == 'completed_arrival' and isinstance(endpoint, str):
                redundant = endpoint == location
            else:
                continue
            positions.update(dict.fromkeys(actors, endpoint))
        if redundant and isinstance(location, str) and location in state['locations']:
            del step['location_id']
            warnings.append(dict(section='scene_steps', index=index, field='location_id',
                                 code='redundant_step_location', action='use_route'))


def normalize_recipients(payload, known, warnings):
    """Keep the original claim and the explicitly named, resolvable listeners."""
    for index, step in enumerate(payload['scene_steps']):
        if not isinstance(step, dict):
            continue
        if (step.get('kind') == 'interaction' and step.get('outcome') in ('deferred','not_performed')
                and isinstance(step.get('target_ids'),list) and step['target_ids']):
            # The outcome explicitly rules out contact. Preserve the result,
            # without giving its intended targets participation or Knowledge.
            step['target_ids'] = []
            warnings.append(dict(section='scene_steps', index=index, field='target_ids',
                                 code='interaction_not_performed', action='omit_unreached_targets'))
        # A misspelled witness or addressee does not erase the occurrence.
        # Never turn the remaining participants into perceivers.
        if step.get('kind') in ('occurrence','information'):
            field = 'witnesses' if step['kind']=='occurrence' else 'target_ids'
            ids = step.get(field)
            if isinstance(ids,list) and ids:
                kept = [cid for cid in ids if isinstance(cid,str) and cid in known]
                if kept != ids and (kept or step.get('actor_ids') or step.get('claims')):
                    step[field] = kept
                    warnings.append(dict(section='scene_steps', index=index, field=field,
                                         code='scene_actor_unknown', action='omit_invalid_recipients'))
        if step.get('kind') != 'information':
            continue
        claims = step.get('claims')
        if not isinstance(claims, list) or len(claims) > 16:
            continue
        speaker = step.get('source_actor_id')
        if (isinstance(speaker, str) and speaker not in known and not step.get('input_source')
                and step.get('channel') == 'physical' and step.get('medium') in ('conversation','testimony')):
            # A walk-on speaker need not have a character card. Keep what
            # the named listeners heard without creating an identity.
            step['source_actor_id'] = None
            step['medium'] = 'testimony'
            warnings.append(dict(section='scene_steps', index=index, field='source_actor_id',
                                 code='scene_actor_unknown', action='unidentified_speaker', entity=speaker))
        rejected = []
        for i, claim in enumerate(claims):
            ids = claim.get('perceived_by') if isinstance(claim, dict) else None
            if not isinstance(ids, list) or not 1 <= len(ids) <= 16:
                continue
            kept = list(dict.fromkeys(cid for cid in ids if isinstance(cid, str) and cid in known))
            if not kept:
                rejected.append(i)
                continue
            revisions = claim.get('expected_revisions')
            fid = claim.get('fact_id')
            if isinstance(fid, str) and fid not in known and isinstance(revisions, dict) and fid in revisions:
                # Revisions belong to individual recipients, never to the fact.
                # Keep any actual per-actor revisions for the Knowledge resolver.
                del revisions[fid]
                warnings.append(dict(section='scene_steps', index=index, claim_index=i,
                                     code='fact_keyed_perception_revision', action='drop_field'))
            if kept == ids:
                continue
            claim['perceived_by'] = kept
            if isinstance(revisions, dict):
                for cid in revisions.keys() - known:
                    if cid in ids:
                        del revisions[cid]
            warnings.append(dict(section='scene_steps', index=index, claim_index=i, field='perceived_by',
                                 code='invalid_claim_recipient', action='omit_invalid_recipients'))
        if rejected and len(rejected) < len(claims):
            for i in reversed(rejected):
                del claims[i]
                warnings.append(dict(section='scene_steps', index=index, claim_index=i,
                                     code='invalid_claim_recipient', action='skip_claim'))


def validate(payload, state=None, *, version=6, collect=False, warnings=None):
    from jsonschema import Draft202012Validator
    from backend.services.world_delta_errors import StructuralDeltaError
    p = decode(payload, version=version)
    if version >= 9:
        warnings = warnings if warnings is not None else []
        for field in ('diagnostic', 'diagnostics'):
            if field in p:
                del p[field]
                warnings.append(dict(section=field, code='raw_feedback_ignored', action='ignore_field'))
        for index, step in enumerate(p['scene_steps']):
            if not isinstance(step, dict):
                continue
            claims = step.get('claims')
            if step.get('kind') == 'information' and 'text' not in step and isinstance(claims,list) and len(claims)==1:
                fact = claims[0].get('fact') if isinstance(claims[0],dict) else None
                if isinstance(fact,dict) and isinstance(fact.get('text'),str):
                    step['text'] = fact['text']
            for field in ('evidence', 'timing'):
                no_order = (field == 'timing' and len(p['scene_steps']) == 1
                            and step.get('timing') in ('uncertain', 'simultaneous'))
                if field in step and (field == 'evidence' and step[field] is None or no_order):
                    del step[field]
                    warnings.append(dict(section='scene_steps', index=index, field=field,
                                         code='optional_annotation_ignored', action='use_default'))
    if version >= 10:
        from backend.services.world import CARD_FIELDS
        p['scene'].pop('due_birth_assessments', None)  # Recorded v10 response.
        for index, row in enumerate(p.get('promotions', []) if isinstance(p.get('promotions'), list) else []):
            if not isinstance(row, dict):
                continue
            fields = row.setdefault('fields', {})
            kept = {k:v for k,v in fields.items() if k in CARD_FIELDS and isinstance(v,str)} if isinstance(fields,dict) else {}
            if fields != kept:
                row['fields'] = kept
                warnings.append(dict(section='promotions',index=index,field='fields',code='optional_metadata_invalid',action='omit_invalid_fields'))
    known = declared_actors(p, state)
    if version >= 11 and state is not None:
        changes = p.get('life_changes')
        facts = p.get('facts')
        # A copy of the input projection is not a request to change
        # Knowledge. Only the claim's recipients own that operation.
        local_facts = {}
        for index, fact in enumerate(facts if isinstance(facts, list) else []):
            if not isinstance(fact, dict) or not isinstance(fact.get('id'), str):
                continue
            if isinstance(fact.get('knowledge'), dict):
                del fact['knowledge']
                warnings.append(dict(section='facts', index=index, field='knowledge',
                                     code='fact_projection_ignored', action='drop_field'))
            if fact['id'] not in state['facts']:
                local_facts[fact['id']] = fact if fact['id'] not in local_facts else None
        for step in p['scene_steps']:
            if not isinstance(step, dict) or step.get('kind') != 'information' or not isinstance(step.get('claims'), list):
                continue
            for claim in step['claims']:
                inline = claim.get('fact') if isinstance(claim, dict) else None
                if (isinstance(inline, dict) and set(inline) == {'id', 'text'} and 'fact_id' not in claim
                        and isinstance(inline['id'], str) and (local := local_facts.get(inline['id']))
                        and local.get('text') == inline['text']):
                    claim['fact_id'] = claim.pop('fact')['id']
        for index, row in enumerate(changes if isinstance(changes,list) else []):
            # A generated change ID is not a character ID. Only a single,
            # explicit subject of THIS linked finding can supply the actor.
            if (not isinstance(row, dict) or not isinstance(row.get('id'), str) or row['id'] in known
                    or not isinstance(row.get('fact_id'), str) or not isinstance(facts, list)
                    or 'reproductive_capability' not in row or not row.keys() <= {
                        'id','reproductive_capability','fact_id','evidence','perceived_by','assertion'}):
                continue
            matches = [f for f in facts if isinstance(f, dict) and f.get('id') == row['fact_id']]
            if len(matches) != 1 or row['fact_id'] in state['facts']:
                continue
            fact, = matches
            subjects = fact.get('secret_subject_ids')
            if (fact.get('story_secret') is True and isinstance(subjects, list) and len(subjects)==1
                    and isinstance(subjects[0], str) and subjects[0] in known
                    and isinstance(fact.get('character_ids'), list) and subjects[0] in fact['character_ids']):
                row['id'] = subjects[0]
                warnings.append(dict(section='life_changes',index=index,code='life_change_actor_bound',
                                     action='use_fact_subject'))
        jobs = p.get('role_changes')
        for index, row in enumerate(jobs if isinstance(jobs,list) else []):
            if (isinstance(row, dict) and row.get('organization_id', '') is None
                    and row.get('status', 'active') == 'active' and isinstance(row.get('id', ''), str)
                    and row.get('id') not in state['roles']):
                del row['organization_id']
                warnings.append(dict(section='role_changes', index=index, field='organization_id',
                                     code='optional_annotation_ignored', action='use_default'))
        experiences = p.get('development_evidence')
        for index, row in enumerate(experiences if isinstance(experiences, list) else []):
            if isinstance(row, dict) and row.get('kind') == 'milestone':
                # This describes the significance of the experience, not a
                # source_kind reference to a record from an earlier chapter.
                row['kind'] = 'turning_point'
                warnings.append(dict(section='development_evidence', index=index, field='kind',
                                     code='milestone_kind_normalized', action='turning_point'))
        # A day period without a day is not an appointment. Pass the
        # undated terms to the same calendar owner for scenes and intervals.
        plans = p.get('scheduled_event_changes')
        for index, plan in enumerate(plans if isinstance(plans, list) else []):
            if not isinstance(plan, dict) or plan.get('assertion') not in ('agreed','rescheduled'):
                continue
            temporal = plan.get('temporal')
            if (isinstance(temporal, dict) and not any(v is not None for k,v in temporal.items() if k != 'day_period')
                    and temporal.get('day_period') in (None,'night','morning','afternoon','evening')
                    and set(temporal) <= {'date','time','day_offset','weekday','minute_offset','day_period'}):
                del plan['temporal']
                warnings.append(dict(section='scheduled_event_changes', index=index,
                                     code='empty_episode_time', action='drop_field', field='temporal'))
        normalize_step_locations(p, state, warnings)
        normalize_recipients(p, known, warnings)
        normalize_motivation_lists(p, state, warnings)
    errors = []
    for error in Draft202012Validator(state_input_schema(version, state)).iter_errors(p):
        path = list(error.absolute_path)
        if version < 10 and path and path[0] in OPTIONAL_SECTIONS | {'choices'}:
            continue  # Existing optional-domain owners still isolate annotation errors.
        errors.extend(schema_diagnostics(error, p))
    ids = [s['id'] for s in p['scene_steps']
           if isinstance(s, dict) and isinstance(s.get('id'), str)]
    if len(set(ids)) != len(ids):
        errors.append(StructuralDeltaError('Повторный ID смыслового шага.',
            'semantic_duplicate', section='scene_steps'))
    errors.extend(independent_scene_errors(p, state, errors, known, version=version))
    if collect:
        return p, errors
    if errors:
        raise StructuralDeltaError.combine(errors)
    return p


def schema_diagnostics(error, payload):
    """Unwrap our step discriminator/nullable fields, not unrelated union arms.

    jsonschema already does validation. This only translates its errors back to
    model field paths, retaining every independent claim rather than best_match.
    """
    from backend.services.world_delta_errors import StructuralDeltaError
    path = list(error.absolute_path)
    children = error.context
    if (error.validator == 'additionalProperties' and path == ['scene']
            and set(error.instance) - set(error.schema.get('properties', {})) == {'observer_location_id'}):
        return [StructuralDeltaError('Камера актёра не принимает observer_location_id. Repair scene снимает эту недопустимую аннотацию.',
            'camera_invalid', section='scene', field='observer_location_id', path='scene.observer_location_id')]
    if error.validator == 'oneOf' and len(path) == 2 and path[0] == 'scene_steps':
        kind = error.instance.get('kind') if isinstance(error.instance, dict) else None
        if not isinstance(kind, str):
            kind = None
        names = {'movement': ('MovementStep', 'GroupMovementStep', 'MovementV8'),
                 'interaction': ('InteractionStep', 'TravellingInteraction'),
                 'information': ('InformationStep', 'TravellingInformation'),
                 'occurrence': ('OccurrenceStep',)}.get(kind, ())
        branches = error.schema['oneOf']
        selected = next((i for i, arm in enumerate(branches)
                         if any(arm.get('$ref', '').endswith('/' + name) for name in names)
                         or arm.get('properties', {}).get('kind', {}).get('const') == kind), None)
        if selected is not None:
            children = [e for e in children if list(e.schema_path)[0] == selected]
        else:
            children = []  # Unknown kind: one useful discriminator error.
    elif error.validator == 'anyOf' and error.instance is not None:
        children = [e for e in children if not (e.validator == 'type' and e.validator_value == 'null')]
    else:
        children = []  # Keep XOR/conditional errors at their actual claim path.
    if children:
        return [row for child in children for row in schema_diagnostics(child, payload)]
    paths = [path]
    if error.validator == 'additionalProperties' and isinstance(error.instance, dict):
        paths = [path + [key] for key in error.instance if key not in error.schema.get('properties', {})] or [path]
    if error.validator == 'required' and isinstance(error.instance, dict):
        # jsonschema emits a separate ValidationError for EACH missing key.
        # Its required array contains all keys; expanding that array would mix
        # one key's reason with every other missing field (and duplicate rows).
        paths = [path + [key] for key in error.validator_value
                 if key not in error.instance and error.message == f'{key!r} is a required property'] or [path]
    result = []
    for parts in paths:
        rendered = ''.join(f'[{v}]' if isinstance(v, int) else ('.' if i else '') + v
                           for i, v in enumerate(parts)) or '$'
        detail = dict(section=parts[0] if parts else 'scene_steps', path=rendered)
        if len(parts) > 1 and isinstance(parts[1], int):
            detail['index'] = parts[1]
            if parts[0] == 'scene_steps':
                step = payload['scene_steps'][parts[1]]
                if isinstance(step, dict):
                    detail.update(step_id=step.get('id'), source_ids=[step['id']] if step.get('id') else [])
                if 'claims' in parts:
                    at = parts.index('claims')
                    if len(parts) > at + 1:
                        detail['claim_index'] = parts[at + 1]
                        detail['repair_options'] = [
                            'New fact: supply fact.text and optional structured fact.claim; preserve the perceived meaning.',
                            'Existing whole assertion: use fact_id instead of fact. Never invent a link or repeat it as an unrelated top-level Fact.',
                            'Retain other claims, perceivers and independent steps unless their own diagnostics require correction.']
        code = 'scene_schema_invalid'
        if parts[:1] == ['scene_steps'] and len(parts) > 2:
            step = payload['scene_steps'][parts[1]]
            if step.get('kind') == 'movement' and parts[2] == 'endpoint': code = 'movement_endpoint_invalid'
            if step.get('kind') == 'interaction' and parts[2] == 'target_ids' and error.validator == 'maxItems': code = 'scene_step_invalid'
        result.append(StructuralDeltaError(error.message, code, **detail))
    return result


def independent_scene_errors(payload, state, schema_errors, known, *, version=6):
    """Check declarations, never tentative routes or partially compiled records.

    A malformed node cannot support dependent checks. Other valid nodes and
    scene fields can still report their own errors in the same bounded repair.
    No WorldState or candidate is changed during this pass.
    """
    from backend.services.world_delta_errors import StructuralDeltaError
    errors = []
    camera = state['camera'] if state is not None else None

    def reject(message, code, **path):
        errors.append(StructuralDeltaError('Runtime v3: ' + message, code, **path))

    active_departures = {}
    for index, value in enumerate(payload['scene_steps']):
        path = dict(section='scene_steps', index=index)
        try:
            step = step_adapter(version).validate_python(value)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                loc = list(error['loc'])
                if loc and loc[0] in ('movement', 'interaction', 'information', 'occurrence'):
                    loc.pop(0)
                claim_index = loc[1] if len(loc) > 1 and loc[0] == 'claims' else None
                # Suppress duplicate schema/model errors for the same claim,
                # never an independent claim's cross-field validator error.
                if any(e.path.get('section') == 'scene_steps' and e.path.get('index') == index
                       and (claim_index is None or e.path.get('claim_index') == claim_index)
                       for e in schema_errors):
                    continue
                field = ''.join(f'[{v}]' if isinstance(v, int) else ('.' if n else '') + v
                                for n, v in enumerate(loc))
                detail = dict(path, field=field, step_id=value.get('id') if isinstance(value,dict) else None,
                              source_ids=[value['id']] if isinstance(value,dict) and value.get('id') else [])
                if claim_index is not None: detail['claim_index'] = claim_index
                reject(error['msg'], 'scene_step_invalid', **detail)
            continue
        if version < 10 and (step.timing == 'uncertain' or index == 0 and step.timing == 'simultaneous'):
            reject('Не установлен относительный порядок значимых шагов.',
                   'scene_order_ambiguous', **path)
        during = getattr(step, 'during_step_id', None)
        if during:
            source = next((s for s in payload['scene_steps'][:index] if isinstance(s, dict) and s.get('id')==during), None)
            if version >= 9 and source and source.get('kind') == 'movement' and source.get('assertion') == 'departure':
                # A split trip can carry conversation between its departure and
                # arrival. Every speaker/listener must still be on that trip.
                involved = set(step.target_ids)
                involved.add(getattr(step, 'source_actor_id', getattr(step, 'actor_id', None)))
                if isinstance(step, InformationStep):
                    involved.update(actor for claim in step.claims for actor in claim.perceived_by)
                involved.discard(None)
                if any(active_departures.get(actor) != during for actor in involved):
                    reject('Участник разговора не находится на указанном совместном пути.',
                           'scene_route_invalid', field='during_step_id', **path)
            elif not source or source.get('kind')!='movement' or source.get('assertion')!='completed_arrival':
                reject('Разговор в пути требует предшествующий фактический совместный маршрут.',
                       'scene_route_invalid', field='during_step_id', **path)
        actor = getattr(step, 'actor_id', getattr(step, 'source_actor_id', None))
        targets = getattr(step, 'target_ids', [])
        if isinstance(step, GroupMovementStep):
            if version >= 9 and step.assertion in ('departure', 'completed_arrival', 'local_exit'):
                for traveller in step.actor_ids:
                    active_departures[traveller] = step.id if step.assertion == 'departure' else None
            actor = camera['controlled_actor_id'] if camera and camera['controlled_actor_id'] in step.actor_ids else step.actor_ids[0]
        if camera is not None:
            roles = set(([actor] if actor else []) + targets)
            if isinstance(step, GroupMovementStep):
                roles.update(step.actor_ids)
                if len(set(step.actor_ids)) != len(step.actor_ids):
                    reject('Повторный участник пути.', 'scene_step_invalid', **path)
            if isinstance(step, InformationStep):
                roles.update(cid for claim in step.claims for cid in claim.perceived_by)
            if isinstance(step, OccurrenceStep):
                roles.update(step.actor_ids + step.witnesses)
                actor = camera['controlled_actor_id'] if camera['controlled_actor_id'] in step.actor_ids else None
            if roles - known:
                reject('Неизвестная личность в смысловом шаге.', 'scene_actor_unknown',
                       source_ids=sorted(roles - known), **path)
            if step.input_source and (actor is None or actor != camera['controlled_actor_id']):
                reject('Источник ввода принадлежит только управляемому автору.',
                       'player_action_source_invalid', **path)
        if (version < 10 and camera is not None and isinstance(step, MovementFields)
                and actor is not None and actor == camera['controlled_actor_id']
                and step.assertion in ('departure', 'completed_arrival', 'local_exit')
                and step.input_source is None and step.involuntary_source_id is None):
            reject('Перемещение управляемого героя требует input_source с релевантной цитатой '
                   'ввода или involuntary_source_id. Источник соседнего шага не наследуется.',
                   'movement_agency', **path)

    scene = payload['scene']
    if camera is not None:
        if camera['mode'] != 'observer' and isinstance(scene.get('observer_location_id'), str):
            reject('Extraction не меняет режим камеры. Сними observer_location_id через null '
                   'в адресном repair; положение героя определяется маршрутом.',
                   'camera_invalid', section='scene', field='observer_location_id')
        visible = scene.get('visible_character_ids')
        if version < 10 and camera['mode'] == 'actor' and isinstance(visible, list) and all(isinstance(cid, str) for cid in visible) and camera['controlled_actor_id'] not in visible:
            reject('Явная композиция исключает управляемого персонажа.',
                   'camera_actor_missing', section='scene', field='visible_character_ids')
    return errors


def bind_profile_baselines(records, state):
    # Domain owners retain stale/conflicting edit checks. Compare against the
    # immutable pre-turn state bound to this candidate and job revision.
    for domain in ('value_deltas', 'personality_deltas'):
        for row in records[domain]:
            if not isinstance(row, dict) or not isinstance(row.get('actor_id'), str):
                continue
            actor = state['characters'].get(row['actor_id'], {})
            if domain == 'value_deltas':
                items, operations = actor.get('values') or {}, [row]
            else:
                items = (actor.get('personality') or {}).get('items', {})
                operations = row.get('operations')
            for op in operations if isinstance(operations, list) else []:
                if isinstance(op, dict) and isinstance(op.get('item_id'), str):
                    old = items.get(op['item_id'], {})
                    op['expected_text'] = old.get('text')
                    op['expected_revision'] = old.get('revision', 0)


def scene_minute_origin(steps, start, elapsed, *, version=9, planned_skip=None):
    """Recognize an explicitly bounded scene-relative clock without shifting absolute dates."""
    if type(elapsed) is not int or not 0 <= elapsed < start:
        return 0
    timed = [step for step in steps if isinstance(step, dict) and step.get('minute') is not None]
    if any(type(step['minute']) is not int for step in timed):
        return 0
    if elapsed == 0:
        return start if version >= 11 and timed and all(step['minute'] == 0 for step in timed) else 0
    # A player-specified endpoint independently confirms the duration.
    # Still require an ordered axis spanning both endpoints below.
    manual = (version >= 11 and planned_skip and planned_skip.get('source') == 'manual'
              and planned_skip.get('actual_target') == start + elapsed)
    if not manual and any(step.get('kind') == 'occurrence' for step in timed) and not (
            version >= 11 and timed[-1].get('kind') == 'movement'
            and timed[-1].get('assertion') == 'completed_arrival'):
        return 0  # A domain event may establish an objective date.
    minutes = [step['minute'] for step in timed]
    if minutes and minutes[0] == 0 and minutes[-1] == elapsed and minutes == sorted(minutes):
        return start
    return 0


def bind_possession_facts(records, steps, aliases, state):
    """Compile the bookkeeping for an explicitly completed, sourced change of custody."""
    facts = {f['id'] for f in records['facts']} - state['facts'].keys()
    sources = {s['id'] for s in steps if s['kind'] == 'occurrence' or
               (s['kind'] == 'interaction' and s.get('outcome') == 'completed')}
    events = {e['id']: e for e in records['events']}
    linked = {eid for eid, event in events.items() if event.get('fact_ids')}
    introduced = {}
    for row in records['possession_deltas']:
        row.setdefault('assertion', 'completed_outcome')
        row.setdefault('significance', 'continuity_required')
        sid, fid = row.get('source_event_id'), row.get('fact_id')
        if sid not in sources or not (event := events.get(aliases[sid])):
            continue
        if fid and event['id'] in linked:
            continue
        old = state['possessions'].get(row.get('item_id'))
        updates = row.get('updates', {})
        holder = updates.get('holder_id')
        # A delivery may list only the giver as acting. The explicit holder
        # of the newly delivered item is also a participant, without becoming
        # its owner or the person who made the decision.
        if (old is None and row.get('operation') == 'introduce' and row.get('name')
                and row.get('assertion') == 'completed_outcome' and event['medium']=='observation'
                and row.get('transition') == 'voluntary' and not updates.get('owner_id')
                and row.get('decision_actor_id') in event['participants']
                and holder in event['witnesses'] and holder not in event['participants']):
            event['participants'] = [*event['participants'],holder]
        introduction = (row.get('operation') == 'introduce' and row.get('transition') in ('established', 'voluntary')
                        and row.get('name') and updates.get('holder_id') in event['participants']
                        and not updates.get('owner_id'))
        returned = (old and row.get('operation') == 'return' and old['owner_id'] == updates.get('holder_id')
                    and {old['holder_id'], old['owner_id']} <= set(event['participants']))
        implicit = 'fact_id' not in row
        if implicit:
            row['fact_id'] = fid = identity('possession-outcome', event['id'], row['item_id'])
        elif fid and event['medium'] == 'observation':
            # A new return cannot reuse an old (possibly secret) custody
            # fact. A joint purchase can introduce several distinct items.
            if (returned and fid in state['facts'] and old['holder_id'] != old['owner_id']
                    or introduction and introduced.setdefault((sid, fid), row['item_id']) != row['item_id']):
                row['fact_id'] = fid = identity('possession-outcome', event['id'], row['item_id'])
        if (fid and fid not in facts and fid not in state['facts'] and row.get('assertion') == 'completed_outcome'
                and (implicit or (introduction or returned) and event['medium']=='observation')):
            # The occurrence states the outcome. No extra ownership or witnesses are implied.
            records['facts'].append(dict(id=fid, text=event['text'], character_ids=event['participants'],
                                         visibility='secret'))
            for cid in event['witnesses']:
                records['knowledge_gained'].append(dict(actor_id=cid, fact_id=fid, status='known',
                    source_event_id=event['id'], evidence=event['evidence'], _compiled_perception=True))
            facts.add(fid)
        if fid in facts:
            links = event.setdefault('fact_ids', [])
            if fid not in links:
                links.append(fid)


def bind_witnessed_secrets(records, state, occurrence_ids):
    """Keep the original event as the source for a newly witnessed own secret."""
    acquired = records['knowledge_gained']
    explicit = {row['fact_id'] for row in acquired}
    keepers = {f['id']: f['secret_keeper_ids'] for f in records['facts']
               if f.get('story_secret') and f.get('secret_keeper_ids') and not f.get('claim')
               and f['id'] not in state['facts'] and f['id'] not in explicit}
    seen = set()
    for event in records['events']:
        if event['id'] not in occurrence_ids:
            continue
        present = set(event['participants']).intersection(event['witnesses'])
        for fid in event['fact_ids']:
            for cid in keepers.get(fid, ()):
                if cid in present and (cid, fid) not in seen:
                    acquired.append(dict(actor_id=cid, fact_id=fid, status='known',
                                         source_event_id=event['id'], evidence=event['evidence'],
                                         _compiled_perception=True))
                    seen.add((cid, fid))


def bind_thread_observers(records, state, turn_id, namespace, order, warnings):
    """Turn an explicit audience into the ordinary source for thread discovery."""
    actors = set(state['characters']) | {row['id'] for row in records['promotions']}
    for index, row in enumerate(records['thread_changes']):
        if 'perceived_by' not in row:
            continue
        recipients = list(dict.fromkeys(cid for cid in row['perceived_by'] if cid in actors))
        if len(recipients) < len(set(row['perceived_by'])):
            warnings.append(dict(section='thread_changes',index=index,field='perceived_by',
                                 code='invalid_thread_recipient',action='omit_invalid_recipients'))
        row['perceived_by'] = recipients
        if 'source_event_id' in row or not recipients:
            continue
        prior = state['threads'].get(row['id'], {})
        text = row.get('state') or row.get('description') or prior.get('description')
        if not text:
            continue
        eid = identity('thread-observation', namespace, turn_id, row['id'], index)
        row['source_event_id'] = eid
        records['events'].append(dict(id=eid, text=text, participants=[], witnesses=recipients,
            order=order+1, fact_ids=[], medium='observation', evidence=row.get('evidence','')))


def bind_life_status_observers(records, state, turn_id, namespace, order, warnings, version=10):
    labels = {'dead':'смерть подтверждена', 'alive':'жизнь подтверждена',
              'missing':'пропажа без вести', 'unknown':'жизненный статус неизвестен'}
    actors = set(state['characters']) | {row['id'] for row in records['promotions']}
    for index, row in enumerate(records['life_changes']):
        observers = row.pop('perceived_by', [])
        if not observers:
            continue
        status = row.get('life_status')
        recipients = [cid for cid in dict.fromkeys(observers) if cid in actors]
        if (version >= 11 and status is None and row.get('reproductive_capability') in
                ('can_become_pregnant', 'can_impregnate', 'neither') and row['id'] in actors):
            cid, fid = row['id'], row.get('fact_id')
            subject = state['characters'].get(cid, {}).get('display_name') or cid
            finding = {'can_become_pregnant':'может забеременеть',
                       'can_impregnate':'может стать биологическим отцом',
                       'neither':'не обладает репродуктивной способностью'}[row['reproductive_capability']]
            if len(recipients) < len(set(observers)):
                warnings.append(dict(section='life_changes', index=index, field='perceived_by',
                                     code='invalid_status_recipient', action='omit_invalid_recipients'))
            if fid:
                # Preserve the individual claims (including uncertainty) when
                # the same conversation already supplies this information.
                explicit = {actor for e in records['information_events'] for claim in e['claims']
                            if claim.get('fact_id') == fid for actor in claim.get('perceived_by', [])}
                recipients = [actor for actor in recipients if actor not in explicit]
            if recipients:
                text = f'{subject} — {finding}.'
                if not fid:
                    fid = identity('life-finding', turn_id, namespace, cid)
                    records['facts'].append(dict(id=fid, text=text, character_ids=[cid], visibility='secret'))
                records['information_events'].append(dict(id=identity('finding-notice',turn_id,namespace,cid),
                    text=text, source_actor_id=None, medium='discovery', order=order+1,
                    claims=[dict(fact_id=fid, perceived_by=recipients, assertion='observation', status='known')]))
            continue
        if len(recipients) < len(set(observers)) or status is None:
            warnings.append(dict(section='life_changes', index=index, field='perceived_by',
                                 code='invalid_status_recipient', action='omit_invalid_recipients'))
        if not recipients or status is None:
            continue
        cid = row['id']
        actor = state['characters'].get(cid, {})
        text = labels[status] if actor.get('public_identities') or actor.get('true_name_fact_id') else (actor.get('display_name') or cid) + ' — ' + labels[status]
        fid = row.get('fact_id')
        if not fid:
            from backend.runtime_v3.kinship import death_notice_fact
            fid = (death_notice_fact(cid) if status == 'dead' else
                   identity('life-status', turn_id, namespace, cid, status))
            if fid not in state['facts']:
                records['facts'].append(dict(id=fid, text=text, character_ids=[cid], visibility='secret'))
            # A previous, more detailed death report retains its original audience.
            row['fact_id'] = (actor.get('life_fact_id') if status == actor.get('life_status') == 'dead' else None) or fid
        records['information_events'].append(dict(id=identity('status-notice', turn_id, namespace, cid),
            text=text, source_actor_id=None, medium='discovery', order=order+1,
            claims=[dict(fact_id=fid, perceived_by=recipients, assertion='observation', status='known')]))


def bind_domain_sources(records, state, turn_id, namespace, order, version):
    # Domain rows already identify the occurrence. Supply ledger provenance
    # when Extraction did not link a more precise scene step.
    sections = ['reproductive_events','births','development_evidence']
    if version >= 11:
        sections.append('naming_decisions')
    for section in sections:
        for item in records[section]:
            if section == 'reproductive_events':
                item.setdefault('parent_ids',[item['gestational_actor_id'],item['impregnating_actor_id']])
            if section == 'births':
                item.setdefault('sex_observations', [])
            if section == 'development_evidence':
                item.setdefault('id', identity('experience', namespace, turn_id, item['actor_id'], item['meaning']))
                item.setdefault('kind', 'experience')
                item.setdefault('assertion', 'completed')
            if section == 'naming_decisions' and 'source_event_id' in item:
                # A reference to the exact proposal being replaced identifies
                # the previous phase. It isn't the current decision event.
                proposal = state['naming_decisions'].get(item.get('replaces'))
                if (proposal and proposal['status']=='proposed' and item['status']=='agreed'
                        and proposal['child_id']==item['child_id'] and proposal['pregnancy_id']==item['pregnancy_id']
                        and item['source_event_id']==proposal['source_event_id']):
                    item.pop('source_event_id')
            if 'source_event_id' in item:
                continue
            if section == 'births':
                process = state['pregnancies'].get(item['pregnancy_id'], {})
                actors = [process['gestational_actor_id']] if process else []
                key, description = item['pregnancy_id'], 'Рождение ребёнка'
            elif section == 'reproductive_events':
                actors = [item['gestational_actor_id'],item['impregnating_actor_id']]
                key, description = item['id'], 'Встреча взрослых'
            elif section == 'naming_decisions':
                actors = item['decision_actor_ids']
                key, description = item['id'], item.get('evidence') or 'Решение об имени ребёнка'
            else:
                actors = [item['actor_id']]
                key, description = item['actor_id'], item['meaning']
                if version >= 11:
                    # The compiler supplies an event here. An unlinked
                    # milestone label cannot turn that ID into an archive ID.
                    item['source_kind'] = 'event'
                    key = item['id']
            event_id = identity('domain-event', namespace, turn_id, section, key)
            item['source_event_id'] = event_id
            if not any(event['id'] == event_id for event in records['events']):
                records['events'].append(dict(id=event_id,text=description,participants=actors,
                    order=order+1,witnesses=[],fact_ids=[],medium='observation',evidence=item.get('evidence','')))


def coalesce_perceptions(steps, original, warnings):
    """Emit one acquisition per listener for identical claims in one utterance."""
    from backend.runtime_v3.raw import inline_fact_key
    for index, step in enumerate(steps):
        if step['kind'] != 'information' or len(step['claims']) < 2:
            continue
        seen, claims = set(), list(step['claims'])
        # Keep the declaration even if an earlier claim references its local ID.
        # Preserve event order, sources, different beliefs and version checks.
        for i, claim in sorted(enumerate(claims), key=lambda pair: pair[1].get('fact') is None):
            fact = claim.get('fact')
            proposition = inline_fact_key(fact) if fact else claim['fact_id']
            key = proposition, claim['assertion'], claim['status'], tuple(claim.get('supersedes', []))
            revisions = claim.get('expected_revisions', {})
            kept = []
            for actor in claim['perceived_by']:
                entry = key, actor, revisions.get(actor)
                if entry not in seen:
                    seen.add(entry)
                    kept.append(actor)
            if kept != claim['perceived_by']:
                claims[i] = dict(claim, perceived_by=kept,
                                 expected_revisions={k:v for k,v in revisions.items() if k in kept})
        if claims != step['claims']:
            step['claims'] = [c for c in claims if c['perceived_by']]
            # Resolver diagnostics point into the normalized claim sequence.
            original['scene_steps'][index]['claims'] = deepcopy(step['claims'])
            warnings.append(dict(section='scene_steps', index=index, code='repeat_perception',
                                 action='coalesce_identical_acquisitions'))


def compile_scene(payload, state, narrative, turn_id, *, namespace=None, version=6, defer_errors=False,
                  suggestions=(), clock_steps=None, planned_skip=None):
    from backend.services.world_delta_errors import StructuralDeltaError
    warnings = []
    p, errors = validate(payload, state, version=version, collect=True, warnings=warnings)
    # Typed declarations remain usable as proposals for independent diagnostics.
    # They confer no authority and pending errors make publication impossible.
    deferred = {'camera_invalid', 'camera_actor_missing', 'movement_agency', 'player_action_source_invalid', 'movement_endpoint_invalid'}
    if errors and (not defer_errors or any(e.code not in deferred for e in errors)):
        raise StructuralDeltaError.combine(errors)
    # Conditional endpoint rules do not make an otherwise typed proposal
    # unreadable; malformed field types still cannot support dependent checks.
    if errors:
        try:
            for step in p['scene_steps']: step_adapter(version).validate_python(step)
        except ValidationError:
            raise StructuralDeltaError.combine(errors)
    original=deepcopy(p)
    records = {name:deepcopy(p.get(name, [])) for name in SECTIONS}
    for name in OPTIONAL_SECTIONS:
        if not isinstance(records[name],list):
            records[name]=[]
            warnings.append(dict(section=name,code='optional_section_invalid',action='drop_section'))
    if version >= 10:
        from backend.runtime_v3.life_operations import phase_changes, consolidate_experience
        phase_changes(records, state, turn_id, namespace, version, warnings)
        consolidate_experience(records, state, turn_id, namespace)
    if version >= 9:
        bind_profile_baselines(records, state)
    normalize_facts(records, p, state)
    if version >= 11:
        coalesce_perceptions(p['scene_steps'], original, warnings)
    scene, camera = deepcopy(p['scene']), state['camera']
    if version >= 11 and 'end_time' in scene:
        from backend.runtime_v3.calendar import scheduled_due
        start = state['meta']['world_time']
        end = scheduled_due(state, dict(temporal=scene.pop('end_time'), time_reference_minute=start))
        if end < start:
            fatal('Конец сцены предшествует началу.', 'end_time_before_start', section='scene')
        if 'elapsed_minutes' in scene and scene['elapsed_minutes'] != end - start:
            warnings.append(dict(section='scene', code='duration_disagrees_with_clock', action='use_end_time'))
        scene['elapsed_minutes'] = end - start
    axis = clock_steps if isinstance(clock_steps, list) else p['scene_steps']
    minute_origin = scene_minute_origin(axis, state['meta']['world_time'], scene.get('elapsed_minutes'),
                                        version=version, planned_skip=planned_skip) if version >= 9 else 0
    if minute_origin and any(step.get('minute') is not None for step in p['scene_steps']):
        warnings.append(dict(section='scene_steps', field='minute', code='scene_relative_minutes',
                             action='anchor_to_scene_start', minute=minute_origin))
    positions = {cid:c['location_id'] for cid,c in state['characters'].items()}
    positions.update({c['id']:None for c in records['promotions']})
    aliases = {s['id']:identity('scene-step', turn_id, namespace, s['id']) for s in p['scene_steps']}
    actions, movement_sources = [], {}
    event_routes = {}
    local_exits = set()
    order=-1
    for index, value in enumerate(p['scene_steps']):
        step = step_adapter(version).validate_python(value)
        if step.timing!='simultaneous': order += 1
        eid = aliases[step.id]
        actor = getattr(step, 'actor_id', getattr(step, 'source_actor_id', None))
        targets = getattr(step, 'target_ids', [])
        if isinstance(step, GroupMovementStep):
            actor = camera['controlled_actor_id'] if camera and camera['controlled_actor_id'] in step.actor_ids else step.actor_ids[0]
        if isinstance(step, OccurrenceStep) and step.input_source:
            actor = camera['controlled_actor_id'] if camera['controlled_actor_id'] in step.actor_ids else None
        action_id = None
        if step.input_source:
            action_id = identity('scene-action', turn_id, namespace, step.id)
            outcome = getattr(step, 'outcome', 'completed')
            if isinstance(step, MovementFields) and step.assertion in ('intent','preparation','attempt'):
                outcome = 'attempted'
            actions.append(dict(id=action_id, player_evidence=step.input_source.quote,
                meaning=step.input_source.meaning, target_ids=getattr(step.input_source, 'intended_target_ids', None)
                if getattr(step.input_source, 'intended_target_ids', None) is not None else targets,
                narrative_target_ids=targets, outcome=outcome,
                target_mode='interaction' if targets else 'reference'))
        common = dict(id=eid, text=step.text, evidence=step.evidence, order=order,
                      advance_candidate_ids=step.advance_candidate_ids)
        if step.minute is not None: common['minute'] = minute_origin + step.minute
        during = getattr(step, 'during_step_id', None)
        if during:
            event_routes[eid] = aliases[during]
        if isinstance(step, MovementFields):
            if step.assertion in ('intent','preparation','attempt'):
                continue  # No completed geography, contact, or Knowledge.
            participants = movers(step)
            if step.assertion == 'local_exit':
                # Leaving a local interaction is not crossing a canonical address.
                local_exits.update(participants)
                event = dict(common, participants=participants, witnesses=[], medium='action')
            else:
                for traveller in participants:
                    if version >= 11:
                        # A later trip supersedes an earlier exit from a room.
                        local_exits.discard(traveller)
                    movement = dict(actor_id=traveller, assertion=step.assertion,
                        from_location_id=positions[traveller], to_location_id=step.endpoint,
                        order=order, evidence=step.evidence, source_event_id=eid)
                    if action_id and traveller == camera['controlled_actor_id']:
                        movement['player_action_id'] = action_id
                    if step.involuntary_source_id and traveller == camera['controlled_actor_id']:
                        movement.update(player_assertion='involuntary', source_event_id=step.involuntary_source_id)
                    movement_sources[len(records['movements'])] = index
                    records['movements'].append(movement)
                    positions[traveller] = step.endpoint
                event = dict(common, participants=participants, witnesses=[], medium='action',
                    location_id=step.endpoint if step.endpoint is not None else movement['from_location_id'])
            if action_id: event.update(actor_id=actor, target_ids=[], player_action_id=action_id)
        elif isinstance(step, InformationStep):
            item = dict(common, source_actor_id=step.source_actor_id, target_ids=targets,
                medium=step.medium, claims=[c.model_dump(exclude_none=True) for c in step.claims])
            if step.channel: item['interaction_channel'] = step.channel
            if action_id: item['player_action_id'] = action_id
            if not during and step.channel != 'call' and actor in positions and positions[actor] is not None:
                item['location_id'] = positions[actor]
            records['information_events'].append(item)
            continue
        elif isinstance(step, InteractionStep):
            event = dict(common, participants=list(dict.fromkeys([actor]+targets)), witnesses=[],
                actor_id=actor, target_ids=targets, medium='conversation', interaction_channel=step.channel)
            if not during and step.channel == 'physical' and positions.get(actor) is not None:
                event['location_id'] = positions[actor]
            if action_id:
                event['player_action_id'] = action_id
                if step.outcome == 'completed': event['player_assertion'] = 'completed_interaction'
        else:
            event = dict(common, participants=step.actor_ids, witnesses=step.witnesses, fact_ids=step.fact_ids, medium='observation')
            if step.location_id: event['location_id'] = step.location_id
            if action_id: event.update(actor_id=actor, target_ids=[], player_action_id=action_id)
        records['events'].append(event)

    subject = camera['controlled_actor_id'] if camera['mode']=='actor' else camera.get('subject_id')
    location = positions.get(subject, camera['location_id'])
    if 'observer_location_id' in scene:
        observer_location = scene.pop('observer_location_id')
        if camera['mode'] == 'observer':
            location = observer_location
    visible = scene.pop('visible_character_ids', None)
    ending = scene.pop('ending', None) if version >= 10 else None
    elsewhere = set(scene.get('observed_character_ids', []))
    elsewhere.update(entry['actor_id'] for entry in scene.get('remote_interactions', []))
    if ending:
        location = ending['location_id']
        visible = [cid for cid in ending['present_ids'] if cid not in elsewhere]
        if camera['mode'] == 'actor' and subject not in visible:
            manifest = (state['characters'][subject].get('manifestation') or {})
            for row in records['life_changes']:
                if row.get('id') == subject and row.get('manifestation'):
                    manifest = row['manifestation']
            # The physical pass precedes life changes. Keep the hero at their
            # established position until apply_life removes them on death.
            dying_here = (version >= 11 and location is not None and positions.get(subject) == location
                          and any(row.get('id') == subject and row.get('life_status') == 'dead'
                                  for row in records['life_changes']))
            if manifest.get('visibility') == 'invisible' or dying_here:
                visible.append(subject)
        if camera['mode'] == 'actor' and subject not in visible:
            fatal('Итоговый физический состав должен включать управляемого героя.',
                  'camera_actor_missing', section='scene', field='ending')
    if version >= 11:
        moved = {move['actor_id'] for move in records['movements']}
        if subject in moved and camera['mode'] == 'actor' and location != positions[subject]:
            location = positions[subject]
            # A cast listed at the rejected address cannot relocate stationary actors.
            visible = [cid for cid in visible or () if positions.get(cid) == location]
            warnings.append(dict(section='scene', code='ending_disagrees_with_route', action='use_route'))
        if visible is not None:
            excluded = [cid for cid in visible if cid in moved and positions[cid] != location]
            if excluded:
                warnings.append(dict(section='scene', code='cast_disagrees_with_route', actor_ids=excluded, action='use_route'))
                visible = [cid for cid in visible if cid not in excluded]
    if version >= 11 and visible is None and location is not None:
        # Include newly joined travellers on the subject's final shared leg.
        # Neither a remote contact nor someone seen across the boundary is present.
        leg = next((row for row in reversed(records['movements']) if row['actor_id'] == subject), None)
        if leg:
            party = [row['actor_id'] for row in records['movements'] if row['source_event_id'] == leg['source_event_id']]
            visible = [cid for cid in dict.fromkeys([*camera['present_character_ids'], *party])
                       if positions.get(cid) == location and cid not in local_exits]
    if visible is None:
        visible = ([subject] if camera['mode']=='actor' and subject in local_exits else
                   [cid for cid in camera['present_character_ids'] if positions.get(cid)==location and cid not in local_exits])
        if subject in positions and subject not in visible:
            visible.append(subject)
    if version >= 11 and not ending and elsewhere:
        # An explicit distant observation or call supersedes inherited cast
        # membership and the legacy visibility list, just as at an ending.
        visible = [cid for cid in visible if cid not in elsewhere]
    if version >= 10:
        if camera['mode'] == 'actor' and subject in positions and subject not in visible:
            visible = [subject, *visible]
        if 'observed_character_ids' in scene:
            # Physical presence already includes observation. Keep the camera
            # collections disjoint without dropping a valid participant.
            scene['observed_character_ids'] = [cid for cid in scene['observed_character_ids'] if cid not in visible]
    scene.update(location_id=location,present_character_ids=visible)
    scene.setdefault('observed_character_ids', [])
    # Exact local references only, including unchanged domain consumers.
    reference_fields = {'source_event_id','source_event_ids','event_id','event_ids','player_action_id'}
    action_aliases = {s['id']:identity('scene-action',turn_id,namespace,s['id']) for s in p['scene_steps'] if s.get('input_source')}
    def refs(value, key=''):
        if isinstance(value, dict): return {k:refs(v,k) for k,v in value.items()}
        if isinstance(value, list): return [refs(v,key) for v in value]
        if isinstance(value,str) and (key in reference_fields or key.endswith(('_event_id','_event_ids'))):
            return (action_aliases if key=='player_action_id' else aliases).get(value,value)
        return value
    choices=p.get('choices',[])
    if version >= 9:
        from backend.runtime_v3.suggestions import bind_suggestions
        choices = bind_suggestions(choices, suggestions, warnings)
    choices=[c for c in choices if isinstance(c,dict) and isinstance(c.get('action'),str) and isinstance(c.get('speech',''),str)][:6] if isinstance(choices,list) else []
    # Narrow legacy metadata adaptation; domain handlers still validate the
    # accepted Event, Fact, actors, outcome, ownership and current input.
    by_id={s['id']:s for s in p['scene_steps']}
    for values in records.values():
        for item in values:
            if isinstance(item,dict):
                source=by_id.get(item.get('source_event_id'))
                if source and not item.get('evidence'):
                    item['evidence']=source.get('evidence') or source['text']
    for section,assertion in (('possession_deltas','explicit_choice'),('appearance_deltas','explicit_choice'),('development_evidence','completed_voluntary_behavior')):
        for index, item in enumerate(records[section]):
            source=by_id.get(item.get('source_event_id'))
            if (version >= 11 and section == 'development_evidence' and item.get('source_kind') == 'milestone'
                    and source and any(e['id'] == aliases[source['id']] and item.get('actor_id') in e['participants']
                                       for e in records['events'])):
                # The exact step ID belongs to this scene. The experience
                # may be a turning point without being an archived milestone.
                item['source_kind'] = 'event'
                warnings.append(dict(section=section, index=index, code='local_development_event',
                                     action='bind_existing_records', entity=source['id']))
            provenance=source.get('input_source') if source else None
            if provenance and provenance['meaning']=='preserved' and source.get('outcome','completed') in ('completed','partial'):
                item.update(player_evidence=provenance['quote'],player_assertion=assertion)
    if version >= 10:
        if version >= 11:
            from backend.runtime_v3.life_operations import bind_phase_observers
            bind_possession_facts(records, p['scene_steps'], aliases, state)
            bind_phase_observers(records, state, turn_id, namespace, order, warnings)
            bind_thread_observers(records, state, turn_id, namespace, order, warnings)
        bind_life_status_observers(records, state, turn_id, namespace, order, warnings, version)
        bind_domain_sources(records, state, turn_id, namespace, order, version)
    raw = RawTurnResult(scene, refs(records), deepcopy(choices), warnings,
        dict(status='violated' if any(f['classification']=='unauthorized_choice' for f in p.get('agency_findings',[])) else 'preserved',
             actions=actions, narrative_audit=[dict(f,player_action_id=None) for f in p.get('agency_findings',[])]))
    raw.semantic_candidate = original
    raw.movement_sources = movement_sources
    raw.event_routes = event_routes
    # Map compiler failures too: they happen before a Resolver can own the raw.
    from backend.services.world_delta_errors import StructuralDeltaError
    try:
        raw = compile_semantic(raw, state, narrative, turn_id, namespace=namespace,
                               private_inline_facts=version >= 9, forward_fact_refs=version >= 11)
    except StructuralDeltaError as exc:
        compiled_errors=[]
        for row in exc.diagnostics('compilation'):
            section,index=row.get('section'),row.get('index')
            if section=='information_events' and isinstance(index,int):
                candidates=[i for i,s in enumerate(original['scene_steps']) if s['kind']=='information']
                if 0 <= index < len(candidates):
                    row.update(compiled_path=row.get('path'),section='scene_steps',domain='scene_steps',index=candidates[index],
                        path=f'scene_steps[{candidates[index]}]',source_ids=[original['scene_steps'][candidates[index]]['id']])
            path={k:v for k,v in row.items() if k not in ('code','repair_error_code','repair_error_type','repair_reason','stage')}
            compiled_errors.append(StructuralDeltaError(row['repair_reason'],row['code'],repairable=exc.repairable,**path))
        raise StructuralDeltaError.combine(errors + compiled_errors) from exc
    raw.records['events'].sort(key=lambda event:event['order'])
    if version >= 11:
        from backend.runtime_v3.secrets import omit_nonstory_labels
        for index, fact in enumerate(raw.records['facts']):
            if fact.get('visibility') == 'secret' and fact.get('id') not in state['facts']:
                omitted = omit_nonstory_labels(fact)
                if omitted:
                    raw.warnings.append(dict(section='facts',index=index,code='private_fact_story_labels',
                                             action='omit_invalid_fields',fields=list(omitted)))
        bind_witnessed_secrets(raw.records, state, {aliases[s['id']] for s in p['scene_steps']
                                                   if s['kind'] == 'occurrence'})
    raw.event_sources = {}
    for i, event in enumerate(raw.records['events']):
        local = next((s['id'] for s in p['scene_steps'] if aliases[s['id']]==event['id']),None)
        if local is not None:
            raw.event_sources[i] = dict(section='scene_steps',index=next(n for n,s in enumerate(p['scene_steps']) if s['id']==local),local_id=local)
    raw.semantic_candidate = original
    raw.movement_sources = movement_sources
    raw.event_routes = event_routes
    raw.preflight_errors = [row for e in errors for row in e.diagnostics('compilation')]
    return raw


CONTRACT = '''
Extraction/6: return scene_steps in actual chronological order + scene, per schema.
Interpret unchanged WHOLE Narrative/input against canonical before. Preserve every significant outcome.
Each step states meaning ONCE; Runtime builds Events/Movement/PlayerAction/Fact/Knowledge and final position.
No events/movements/information_events/player_agency/final_scene copies. No everyday gesture inventory.
movement: intent/preparation/attempt != departure (unknown endpoint=null) != completed_arrival (reached endpoint).
New places and NPC initiative allowed. Name of destination != contact; greeting after arrival is its own step.
input_source: exact relevant input quote and meaning, once on the controlled actor's step; never an NPC reply.
Targets are actually reached addressees; partial input keeps intended_target_ids separately. Reference != delivery.
Report significant unchosen decisions anywhere in prose as agency_findings unauthorized_choice; do not launder prose.
information: claims reuse PerceivedClaim; perceived_by is per claim, never inferred from targets/presence/delivery.
Reuse fact_id only for the WHOLE assertion; fragment/hypothetical question never reveals a complete secret.
occurrence: objective domain source (e.g. birth/possession), not a pre-existing newborn contact. fact_ids link assertions without granting Knowledge. Domain source_event_id uses step.id.
scene: elapsed_minutes/situation and non-derivable visibility only. visible_character_ids overrides composition,
never moves anybody; omit to retain still-visible prior cast and follow camera subject. No automatic NPC visibility.
observer_location_id is observer-only. POV never transfers control. Unknown relative ordering needs correction,
never sort by ID: timing=uncertain. Explicit simultaneity uses timing=simultaneous with the preceding step; otherwise sequence order. Supply minute only if known. Runtime owns background/Skip clocks.
chronology_claims: narrator/belief/lie/quotation; event_elapsed links an existing event_id and elapsed_days; current_calendar uses date/weekday ID, no fake Event. Calendar outranks old titles; significant contradiction needs narrative recovery. Missing claims prove no check.
possession_deltas/appearance_deltas/development_evidence inherit input provenance from their exact step source_event_id; no repeated player quote/assertion.
Facts immutable, exact ID references, no fuzzy merges. Situation!=Emotion; EXTERNAL desires/commitments require input.
'''


def normalize_facts(records, candidate, state):
    """Idempotence only within an exact ID and complete immutable Fact identity."""
    from backend.runtime_v3.models import Fact
    seen={}
    def canonical(value):
        try:return Fact.model_validate({k:v for k,v in value.items() if k!='evidence'}).model_dump()
        except ValidationError as exc:fatal(str(exc),'fact_invalid',section='facts')
    unique=[]
    for item in records['facts']:
        fid=item['id'];fact=canonical(item)
        if fid in seen and seen[fid]!=fact:
            fatal('Конфликт локального ID факта.', 'canonical_id_conflict',section='facts',entity=fid)
        if fid not in seen:unique.append(item)
        seen[fid]=fact
    records['facts']=unique
    for index,step in enumerate(candidate['scene_steps']):
        if step['kind']!='information':continue
        for claim in step['claims']:
            value=claim.get('fact');fid=value.get('id') if isinstance(value,dict) else None
            if not fid:continue
            fact=canonical(value)
            existing=seen.get(fid,state['facts'].get(fid))
            if existing is not None:
                if fact!=existing:
                    fatal('Новый claim конфликтует с ID/содержанием/секретностью факта.',
                        'canonical_id_conflict',section='scene_steps',index=index,entity=fid)
                claim.pop('fact');claim['fact_id']=fid
            else:seen[fid]=fact


def source_diagnostic(raw, row):
    """Translate a derivative error to its external source, retaining audit path."""
    if not raw.semantic_candidate:return row
    row=deepcopy(row);section,index=row.get('section'),row.get('index')
    source=None
    if section=='events':source=raw.event_sources.get(index)
    elif section=='movements' and index in raw.movement_sources:
        n=raw.movement_sources[index]
        source=dict(section='scene_steps',index=n,local_id=raw.semantic_candidate['scene_steps'][n]['id'])
    elif section=='information_events' and isinstance(index,int) and index<len(raw.records['information_events']):
        eid=raw.records['information_events'][index].get('id')
        source=next((raw.event_sources.get(i) for i,e in enumerate(raw.records['events']) if e.get('id')==eid),None)
    elif section in ('knowledge','knowledge_gained') and isinstance(index,int) and index<len(raw.records['knowledge_gained']):
        acquisition=raw.records['knowledge_gained'][index]
        eid=acquisition.get('source_event_id')
        for i,event in enumerate(raw.records['events']):
            if event.get('id') != eid:continue
            source=raw.event_sources.get(i)
            claims=event.get('information_source',{}).get('claims',[])
            matches=[j for j,c in enumerate(claims) if c['fact_id']==acquisition.get('fact_id')
                     and acquisition.get('actor_id') in c['perceived_by']]
            if len(matches)==1:
                row.update(claim_index=matches[0],recipient_id=acquisition['actor_id'])
            break
    elif section=='facts' and isinstance(index,int) and index<len(raw.records['facts']):
        fid=raw.records['facts'][index].get('id')
        source=next((raw.event_sources.get(i) for i,e in enumerate(raw.records['events'])
            if any(c.get('fact_id')==fid for c in e.get('information_source',{}).get('claims',[]))),None)
    elif section=='player_agency':
        # Action indices belong to generated action inventory; resolve by ID.
        path=row.get('path','')
        if path.startswith('player_agency.actions['):
            try:
                n=int(path.split('[',1)[1].split(']',1)[0]);action=raw.player_agency['actions'][n]
                candidates=[(i,s) for i,s in enumerate(raw.semantic_candidate['scene_steps']) if s.get('input_source')]
                i,step=candidates[n]
                source=dict(section='scene_steps',index=i,local_id=step['id'])
            except (ValueError,IndexError):pass
    if row.get('code')=='narrative_agency_conflict' and source and source.get('section')=='scene_steps':
        step = raw.semantic_candidate['scene_steps'][source['index']]
        row['correction_ground'] = dict(kind='agency', evidence=step.get('evidence') or step.get('text'))
    if row.get('code')=='narrative_agency_conflict' and source is None:
        findings=raw.semantic_candidate.get('agency_findings',[])
        indexes=[i for i,f in enumerate(findings) if f['classification']=='unauthorized_choice']
        if indexes:
            row['correction_grounds'] = [dict(kind='agency', evidence=findings[i].get('narrative_evidence')) for i in indexes]
            row.update(compiled_path=row.get('path'),section='agency_findings',domain='agency_findings',
                index=indexes[0],path=f'agency_findings[{indexes[0]}]',source_ids=[])
    if source and source.get('section')=='scene_steps':
        row.update(compiled_path=row.get('path'),domain='scene_steps',**source)
        row['path']=f"scene_steps[{source['index']}]"
        row['source_ids']=[source['local_id']]
        # Internal field names are preserved only as diagnostic metadata.
        if 'field' in row:row['compiled_field']=row.pop('field')
    elif section=='final_scene':
        row.update(compiled_path=row.get('path'),section='scene',domain='scene',path='scene')
    return row


SPATIAL_CONTRACT = CONTRACT.replace('Extraction/6', 'Extraction/7') + """
A movement uses actor_ids for ALL actually travelling together, one reached endpoint and one input_source
only when the controlled actor travels. Runtime creates per-actor routes; NPCs inherit no player choice.
One completed_arrival suffices for a completed shared trip; do not duplicate departure/arrival/quotes.
Retain conversation as separate steps before/after the trip. For conversation DURING a completed shared trip,
reference its earlier movement step with during_step_id; Runtime checks co-travellers, no fake intermediate location.
Examples: two people walk to a square and talk there => one arrival [both], then conversation.
One stays behind => arrival names only traveller. Preparing coats/planning a trip => preparation/intent, no arrival.
departure means crossing the boundary of the canonical location to unknown destination.
Leaving the kitchen for another room INSIDE the same canonical home => local_exit, endpoint=null;
retain address, remove from local visible cast. A closed door grants no perception: perceived_by only actual hearers.
If rooms already are canonical child locations, use arrival to that room; common parent proves no contact.
A new reached shore may be declared in locations; never keep the old address just because destination is new.
Preserve BOTH travel and conversation from compound actions. Visibility never supplies missing travellers.
Create each new assertion once: inline fact OR a top-level fact referenced by fact_id, not both.
"""
