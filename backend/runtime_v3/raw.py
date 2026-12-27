"""Tolerant input envelope. Optional records are validated independently downstream."""
from dataclasses import dataclass, field
from copy import deepcopy
from functools import lru_cache
import json
from backend.runtime_v3.models import TemporalValue, fatal
from backend.services.relation_dimensions import RELATION_DIMENSIONS

SECTIONS = ('clock_changes','publications','information_events','chronology_claims','secret_disclosures','group_request_changes','group_response_changes','remote_events','call_lifecycle_changes','physical_projections','scene_transitions','continuity_beats','scene_actions','narrative_developments','consequences','locations','promotions','events','facts','knowledge_gained','character_changes',
            'relationship_changes','movements','thread_changes','scheduled_event_changes',
            'life_changes','condition_changes','social_relation_changes',
            'location_changes','organization_changes','residence_changes','role_changes',
            'development_evidence','personality_deltas','value_deltas',
            'reproductive_events','naming_decisions','births','appearance_deltas','possession_deltas')


SECTION_BUDGETS = {'births': (24, 'birth_budget'), 'knowledge_gained': (64, 'knowledge_budget'),
    **{name: (24, 'development_budget') for name in
       ('development_evidence','personality_deltas','value_deltas','appearance_deltas','possession_deltas')}}


OPTIONAL_SECTIONS = frozenset(('clock_changes','publications','physical_projections','scene_transitions','continuity_beats','scene_actions','narrative_developments','consequences'))

@dataclass
class RawTurnResult:
    final_scene: dict
    records: dict
    choices: list
    warnings: list
    player_agency: dict | None = None
    semantic_compiled: bool = False
    # Trusted compiler bookkeeping, never accepted from provider metadata.
    event_sources: dict = field(default_factory=dict)
    semantic_candidate: dict | None = None
    movement_sources: dict = field(default_factory=dict)
    preflight_errors: list = field(default_factory=list)
    event_routes: dict = field(default_factory=dict)

    def __post_init__(self):
        # Internal metadata default shared by legacy parsing and semantic compilation.
        for values in self.records.values():
            for item in values:
                if isinstance(item, dict):
                    item.setdefault('evidence', '')

    @classmethod
    def parse(cls, payload):
        from backend.runtime_v3.structured_payload import object_payload
        try:
            payload, normalization = object_payload(payload)
        except (ValueError, TypeError):
            fatal('некорректный JSON extraction', 'raw_root_invalid', repairable=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('final_scene'), dict):
            fatal('ожидается объект RawTurnResult с final_scene', 'raw_root_invalid', repairable=True)
        warnings, records = ([dict(code='structured_payload_normalized', action=normalization)] if normalization else []), {}
        for field in set(payload['final_scene']) - input_fields()['final_scene']:
            warnings.append(dict(section='final_scene', path='final_scene.'+field,
                                 code='raw_unknown_field', action='ignore_field'))
        for key, value in payload.items():
            if key in ('diagnostic', 'diagnostics'):
                warnings.append(dict(section=key, path=key, code='raw_feedback_ignored',
                                     action='ignore_field'))
                continue  # Input-only feedback is never executable world data.
            if key not in (*SECTIONS, 'final_scene', 'choices', 'metadata', 'player_agency'):
                if value not in (None, '', [], {}):
                    fatal('неизвестное непустое поле Extraction', 'raw_unknown_field', repairable=True,
                          section=key, path=key, severity='recoverable', action='extraction_repair')
                warnings.append(dict(section=key, path=key, code='raw_unknown_field', action='ignore_empty'))
        for section in SECTIONS:
            values = payload.get(section, [])
            if not isinstance(values, list):
                if section not in OPTIONAL_SECTIONS and values not in (None, '', {}):
                    fatal('повреждена существенная секция Extraction', 'raw_section_invalid', repairable=True, section=section, path=section, action='extraction_repair', severity='recoverable')
                warnings.append(dict(section=section, code='optional_section_invalid', action='drop_section', reason='ожидался список'))
                values = []
            budget = SECTION_BUDGETS.get(section)
            if budget and len(values) > budget[0]:
                fatal('Превышен лимит изменений домена.', budget[1], repairable=True, section=section, path=section)
            records[section] = deepcopy(values)
            for index, item in enumerate(records[section]):
                if isinstance(item, dict):
                    for field in set(item) - input_fields().get(section, set()):
                        path=f'{section}[{index}].{field}'
                        legacy_metadata=section=='movements' and field in ('id','from_location','to_location','scene_id','minute')
                        if section in ('life_changes','condition_changes','movements') and not legacy_metadata and item[field] not in (None,'',[],{}):
                            fatal('Неизвестное поле существенного изменения.', 'raw_unknown_field', repairable=True, section=section, path=path)
                        warnings.append(dict(section=section,index=index,path=path,code='raw_unknown_field',action='ignore_field'))
                    if section == 'promotions':
                        from backend.services.npc_review import promotion_card
                        promotion_card(item)
                    if not isinstance(item.get('evidence', ''), str):
                        warnings.append(dict(section=section, path=section+'.evidence', code='evidence_metadata_invalid', action='drop_field'))
                        item['evidence']=''
                elif section not in OPTIONAL_SECTIONS and item not in (None, [], {}):
                    fatal('Повреждена запись существенной секции.', 'raw_record_invalid', repairable=True, section=section, action='extraction_repair')
        choices = payload.get('choices', [])
        if not isinstance(choices, list):
            choices = []
        choices = [c for c in choices if isinstance(c, dict) and isinstance(c.get('action'),str) and isinstance(c.get('speech',''),str)][:6]
        return cls(deepcopy(payload['final_scene']), records, choices, warnings, deepcopy(payload.get('player_agency')))



def inline_fact_key(fact, *, private=True):
    """Same identity before and after the inline Fact compiler supplies defaults."""
    local = fact.get('id')
    if local:
        return local
    content = {k:v for k,v in fact.items() if k != 'id'}
    if private:
        content['visibility'] = 'secret'
    return ('inline', json.dumps(content, sort_keys=True, ensure_ascii=False))


def compile_semantic(raw, state, narrative, turn_id, *, namespace=None, private_inline_facts=False,
                     forward_fact_refs=False):
    """Expand explicit perceptions once, never infer them from prose or delivery.

    The caller owns the trusted contract version. Input and original provider
    responses remain untouched; the normal domain validators own all authority.
    """
    from backend.runtime_v3.models import identity
    from pydantic import ValidationError
    result = deepcopy(raw)
    if result.semantic_compiled:
        return result
    result.semantic_compiled = True
    result.event_sources = {i: dict(section='events', index=i, local_id=e.get('id'))
        for i, e in enumerate(result.records['events']) if isinstance(e, dict)}
    for event in result.records['events']:
        if isinstance(event, dict): event.pop('information_source', None)
    for acquisition in result.records['knowledge_gained']:
        if isinstance(acquisition, dict): acquisition.pop('_compiled_perception', None)
    event_ids = {e.get('id') for e in result.records['events'] if isinstance(e, dict) and isinstance(e.get('id'), str)}
    fact_ids = {f.get('id') for f in result.records['facts'] if isinstance(f, dict) and isinstance(f.get('id'), str)}
    aliases = {}
    # Resolve exact local references independently of the order in which the
    # model describes a fact and its listeners. Keep event order for Knowledge.
    forward = {}
    if forward_fact_refs:
        for i, value in enumerate(result.records['information_events']):
            if not isinstance(value, dict) or not isinstance(value.get('claims'), list):
                continue
            eid = value.get('id') or identity('information', turn_id, namespace, i)
            for j, claim in enumerate(value['claims']):
                fact = claim.get('fact') if isinstance(claim, dict) else None
                local = fact.get('id') if isinstance(fact, dict) else None
                if isinstance(local, str) and local:
                    forward[local] = identity('information-fact', turn_id, namespace, narrative, eid, j)
    original_knowledge_count = len(result.records['knowledge_gained'])
    inline_facts = {}
    for i, value in enumerate(result.records['information_events']):
        try:
            info = InformationEvent.model_validate(value)
        except ValidationError as exc:
            fatal(str(exc), 'information_event_invalid', repairable=True, section='information_events', index=i)
        eid = info.id or identity('information', turn_id, namespace, i)
        if eid in event_ids:
            fatal('Информационное событие повторно задано через events.', 'semantic_duplicate', repairable=True, section='information_events', index=i)
        event_ids.add(eid)
        witnesses, links, acquisitions, claim_links = set(), [], [], []
        for j, claim in enumerate(info.claims):
            if claim.fact is not None:
                fact = deepcopy(claim.fact)
                local = fact.pop('id', None)
                if local is not None and (not isinstance(local, str) or not local):
                    fatal('Локальный ID факта должен быть непустой строкой.', 'information_event_invalid', repairable=True, section='information_events', index=i)
                if local in state['facts'] or local in fact_ids or local in aliases:
                    fatal('Новый факт повторяет существующий ID; используйте fact_id.', 'semantic_duplicate', repairable=True, section='information_events', index=i)
                fid = identity('information-fact', turn_id, namespace, narrative, eid, j)
                if local:
                    aliases[local] = fid
                # An inline claim records a perception. Its audience comes from
                # Knowledge. Top-level world facts retain independent visibility.
                if private_inline_facts and fact.get('visibility', 'public') == 'public':
                    fact['visibility'] = 'secret'
                # Multiple reports of the same anonymous proposition in this
                # scene share a fact. Each report retains its event, speaker,
                # audience and certainty. Explicit IDs and other turns are separate.
                if forward_fact_refs and local is None:
                    key = inline_fact_key(fact, private=private_inline_facts)
                    fid = inline_facts.setdefault(key, fid)
                if fid not in fact_ids:
                    fact.update(id=fid, evidence=info.evidence)
                    result.records['facts'].append(fact)
                    fact_ids.add(fid)
            else:
                fid = aliases.get(claim.fact_id, claim.fact_id)
                if claim.fact_id in forward:
                    fid = forward[claim.fact_id]
                elif fid not in state['facts'] and fid not in fact_ids:
                    fatal('Неизвестный информационный факт.', 'knowledge_fact_unknown', repairable=True, section='information_events', index=i)
            links.append(fid)
            claim_links.append(fid)
            links.extend(claim.supersedes)
            witnesses.update(claim.perceived_by)
            for actor in claim.perceived_by:
                acquisition = dict(actor_id=actor, fact_id=fid, source_event_id=eid,
                    status=claim.status, evidence=info.evidence, _compiled_perception=True)
                if claim.supersedes: acquisition['supersedes'] = claim.supersedes
                if actor in claim.expected_revisions:
                    acquisition['expected_revision'] = claim.expected_revisions[actor]
                acquisitions.append(acquisition)
        participants = witnesses | set(info.target_ids or []) | ({info.source_actor_id} if info.source_actor_id else set())
        event = dict(id=eid, text=info.text, evidence=info.evidence, medium=info.medium,
            participants=sorted(participants), witnesses=sorted(witnesses), fact_ids=list(dict.fromkeys(links)))
        # A speaker is an actor, not merely an informational source. Preserve
        # existing player provenance; overhearers are never inferred addressees.
        if info.source_actor_id and info.medium in ('conversation', 'testimony', 'message'):
            event['actor_id'] = info.source_actor_id
            if info.target_ids is not None: event['target_ids'] = info.target_ids
            if info.player_action_id is not None: event['player_action_id'] = info.player_action_id
        for key in ('location_id', 'minute', 'order', 'interaction_channel'):
            value = getattr(info, key)
            if value is not None: event[key] = value
        if info.advance_candidate_ids: event['advance_candidate_ids'] = info.advance_candidate_ids
        if info.medium == 'message' and info.source_actor_id: event['author_id'] = info.source_actor_id
        event['information_source'] = dict(actor_id=info.source_actor_id,
            claims=[dict(fact_id=fid, assertion=claim.assertion, perceived_by=claim.perceived_by)
                    for fid, claim in zip(claim_links, info.claims)])
        result.event_sources[len(result.records['events'])] = dict(
            section='information_events', index=i, local_id=eid)
        result.records['events'].append(event)
        result.records['knowledge_gained'].extend(acquisitions)
    # Local references are exact response IDs, never names or textual matching.
    def map_refs(value, field=''):
        if isinstance(value, dict):
            return {k:map_refs(v, k) for k,v in value.items()}
        if isinstance(value, list):
            return [map_refs(v, field) for v in value]
        if isinstance(value, str) and (field in ('fact_id', 'fact_ids', 'supersedes') or
                                       field.endswith(('_fact_id', '_fact_ids'))):
            return aliases.get(value, value)
        return value
    result.records = map_refs(result.records)
    result.choices = map_refs(result.choices)
    knowledge = result.records['knowledge_gained']
    legacy_pairs = {(k.get('actor_id'), k.get('fact_id')) for k in knowledge[:original_knowledge_count] if isinstance(k, dict) and isinstance(k.get('actor_id'), str) and isinstance(k.get('fact_id'), str)}
    if any((k['actor_id'], k['fact_id']) in legacy_pairs for k in knowledge[original_knowledge_count:]):
        fatal('Восприятие продублировано в knowledge_gained и information_events.', 'semantic_duplicate', repairable=True, section='information_events')
    moves = []
    for i, movement in enumerate(result.records['movements']):
        if isinstance(movement, dict) and movement.get('assertion') in ('intent', 'attempt'):
            result.warnings.append(dict(section='movements', index=i, code='movement_not_completed', action='no_relocation'))
        else:
            if isinstance(movement, dict) and isinstance(movement.get('source_event_id'), str):
                sources = [e for e in result.records['events'] if isinstance(e, dict)
                           and e.get('id') == movement['source_event_id']]
                # Only an explicit, unique source owns the step. Normal source,
                # presence and agency validation still runs before publication.
                if len(sources) == 1 and type(sources[0].get('order')) is int and sources[0]['order'] >= 0:
                    if movement.get('order') != sources[0]['order']:
                        result.warnings.append(dict(section='movements', index=i,
                            code='movement_order_derived', action='derive_field',
                            source_ids=[movement['source_event_id']], field='order'))
                    movement['order'] = sources[0]['order']
            moves.append(movement)
    result.records['movements'] = moves
    if len(result.records['knowledge_gained']) > 64:
        fatal('Превышен лимит Knowledge после сборки.', 'knowledge_budget', repairable=True)
    return result


from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal


class PerceivedClaim(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    fact_id: str | None = Field(default=None, description='Reuse only when the WHOLE existing assertion was perceived, not just its topic or a fragment.')
    fact: dict | None = Field(default=None, description='New assertion containing only actually perceived content; hypotheticals do not establish a personal event.')
    assertion: Literal['observation', 'testimony', 'rumor']
    perceived_by: list[str] = Field(min_length=1, max_length=16)
    status: Literal['known', 'suspected', 'unknown', 'outdated', 'refuted', 'superseded']
    expected_revisions: dict[str, int] = Field(default_factory=dict)
    supersedes: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode='after')
    def coherent(self):
        if (self.fact_id is None) == (self.fact is None):
            raise ValueError('Exactly one of fact_id or new fact is required.')
        if self.fact is not None and (not isinstance(self.fact.get('text'), str) or not self.fact['text'].strip()):
            raise ValueError('New fact needs text.')
        if len(set(self.perceived_by)) != len(self.perceived_by):
            raise ValueError('Duplicate perceiver.')
        if self.assertion == 'rumor' and self.status != 'suspected':
            raise ValueError('Rumor is suspected, never objective truth.')
        if set(self.expected_revisions) - set(self.perceived_by) or any(v < 0 for v in self.expected_revisions.values()):
            raise ValueError('Invalid perception revision.')
        return self


class ChronologyClaim(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    kind: Literal['event_elapsed', 'current_calendar'] = 'event_elapsed'
    event_id: str | None = None
    assertion: Literal['narrator', 'belief', 'lie', 'quotation']
    elapsed_days: int | None = Field(default=None, ge=0)
    date: str | None = None
    weekday: str | None = None
    reference_minute: int | None = Field(default=None, ge=0)
    evidence: str = Field(min_length=1)

    @model_validator(mode='after')
    def coherent(self):
        if self.kind == 'event_elapsed':
            if not self.event_id or self.elapsed_days is None or self.date is not None or self.weekday is not None:
                raise ValueError('event_elapsed needs event_id and elapsed_days only.')
        elif self.event_id is not None or self.elapsed_days is not None or not (self.date or self.weekday):
            raise ValueError('current_calendar needs date and/or weekday, never a fictitious event_id.')
        return self


class InformationEvent(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    id: str | None = None
    text: str = Field(min_length=1)
    evidence: str = ''
    source_actor_id: str | None
    target_ids: list[str] | None = None
    player_action_id: str | None = None
    medium: Literal['conversation', 'observation', 'discovery', 'testimony', 'message']
    claims: list[PerceivedClaim] = Field(min_length=1, max_length=16)
    location_id: str | None = None
    minute: int | None = Field(default=None, ge=0)
    order: int | None = Field(default=None, ge=0)
    interaction_channel: Literal['physical', 'call'] | None = None
    advance_candidate_ids: list[str] = Field(default_factory=list, max_length=3,
        description='LTA only: explicitly related selected causes, inherited by the compiled Event. A link does not itself resolve a cause.')


def repair_revision_warnings(previous, current):
    """Audit revised proposals, never adjudicate which Extraction is true.

    A rejected attempt has no canonical outcomes, even if individual records
    passed validation before a later failure. Committed before/History remain
    protected by domain handlers and the existing transaction boundary.
    Full old/new responses and their provenance live in the request log.
    """
    if previous is None: return []
    sections = ['final_scene'] + [name for name in SECTIONS if name not in OPTIONAL_SECTIONS]
    warnings = [dict(type='extraction_revision', section=section, code='extraction_revised',
                 action='use_revised_extraction',
                 reason='Изменён предварительный результат Extraction; различие JSON не доказывает правильность интерпретации.')
            for section in sections
            if (previous.final_scene if section == 'final_scene' else previous.records[section]) !=
               (current.final_scene if section == 'final_scene' else current.records[section])]
    if previous.player_agency != current.player_agency:
        warnings.append(dict(type='extraction_revision', section='player_agency', code='extraction_revised',
                             action='use_revised_extraction', reason='Пересмотрена проверка действий игрока.'))
    return warnings


def extraction_schema():
    def obj(properties, required=()):
        return dict(type='object', properties=properties, required=list(required), additionalProperties=False)
    string = {'type':'string'}
    strings = {'type':'array','items':string}
    evidence = dict(type='string', description='Точная цитата completed_narrative или player_input. Не выдумывай источник.')
    def record(props, required=()):
        return obj(dict(props, evidence=evidence), required)
    definitions = {
        'locations':record(dict(id=string,name=string,description=string,parent_id=string,kind=string,aliases=strings), ('id','name','evidence')),
        'promotions':record(dict(id=string,name=string,fields={'type':'object','additionalProperties':string}), ('id','name','fields','evidence')),
        'facts':record(dict(id=string,text=string,claim=obj(dict(subject_id=string,predicate=string,value=string,scope=string),('subject_id','predicate','value')),visibility={'enum':['public','secret']},story_secret={'type':'boolean'},secret_subject_ids=strings,secret_keeper_ids=strings,secret_biography_ids=strings,secret_existence={'enum':['hidden','discoverable']},character_ids=strings), ('id','text','evidence')),
        'events':record(dict(id=string,text=string,advance_candidate_ids=dict(type='array',items=string,maxItems=3,description='Only for Long-term Advance: selected cause IDs whose outcome this event establishes.'),participants=strings,witnesses=strings,fact_ids=strings,
            author_id=string, actor_id=string, target_ids=strings, player_action_id=string, player_evidence=string, player_assertion={'enum':['completed_interaction']},
            medium={'enum':['observation','conversation','message','testimony','discovery','action']},
            location_id=string,minute={'type':'integer','minimum':0},order={'type':'integer','minimum':0}), ('id','text','evidence')),
        'knowledge_gained':record(dict(actor_id=string,fact_id=string,status={'enum':['known','suspected','unknown','outdated','refuted','superseded']},
            expected_revision={'type':'integer','minimum':0},supersedes=dict(type='array',items=string,maxItems=16),
            source_event_id=dict(type='string',description='Event ЭТОГО extraction: actor_id входит в witnesses, fact_id входит в fact_ids, medium observation/conversation/message/testimony/discovery. Для подтверждённого раскрытия согласуй Event.fact_ids; не теряй приобретение при пропущенной ссылке.')),
            ('actor_id','fact_id','source_event_id','evidence')),
        'character_changes':record(dict(id=string,source_event_id=string,birth_date=string,situation=string,physical_state=string,emotion=string,goals=strings,intentions=strings,obligations=strings,
            emotion_assertion={'enum':['explicit_internal_state'], 'description':'Только явно выраженное внутреннее состояние controlled actor из player_input, не жест/поведение. Runtime проверяет источник, LLM — семантику.'},
            player_evidence=obj(dict(emotion=string,goals=strings,intentions=strings,obligations=strings))), ('id',)),
        'relationship_changes':record(dict(source_id=string,target_id=string,context=string,
            source_event_ids=dict(type='array',items=string,minItems=1,maxItems=8,uniqueItems=True),
            assertion={'enum':['grounded_feelings']},rationale=string,
            player_evidence=string,player_assertion={'enum':['explicit_directed_feelings']},
            dimensions=obj({d:{'type':'number','minimum':-100,'maximum':100} for d in RELATION_DIMENSIONS})), ('source_id','target_id','evidence')),
        'movements':record(dict(player_action_id=string,player_evidence=string,player_assertion={'enum':['explicit_choice','involuntary']},source_event_id=string,actor_id=string,to_location_id=string,from_location_id={'type':['string','null']},assertion={'enum':['completed_arrival']},actor_evidence=string,destination_evidence=string,order={'type':'integer','minimum':0}), ('actor_id','to_location_id','evidence')),
        'thread_changes':record(dict(id=string,description=string,character_ids=strings,status={'enum':['active','developing','dormant','resolved','paused']},state=string,relevance={'type':'number','minimum':0,'maximum':1}), ('id','evidence')),
        'scheduled_event_changes':record(dict(id=string,description=string,character_ids=strings,due_minute={'type':'integer','minimum':0},temporal=TemporalValue.model_json_schema(),status={'enum':['pending','resolved','cancelled']},condition=string,type=string), ('id','evidence')),
    }
    info = InformationEvent.model_json_schema()
    info['properties']['claims']['items'] = info.pop('$defs')['PerceivedClaim']
    # The exact existing Fact input shape, with server-owned optional identity.
    fact_schema = deepcopy(definitions['facts'])
    fact_schema['required'] = ['text']
    info['properties']['claims']['items']['properties']['fact'] = {'anyOf':[fact_schema, {'type':'null'}]}
    definitions['information_events'] = info
    definitions['chronology_claims'] = ChronologyClaim.model_json_schema()
    from backend.runtime_v3.remote_models import SecretDisclosure
    definitions['secret_disclosures'] = record(dict(source_event_id=string, **SecretDisclosure.model_json_schema()['properties']), ('source_event_id','fact_id','assertion','evidence'))
    from backend.runtime_v3.narrative_policy_models import NarrativeDevelopment, ConsequenceClaim, FavorablePath
    from backend.runtime_v3.initiative import SceneAction
    from backend.runtime_v3.continuity import ContinuityBeat, SceneTransition, Compression, DueBirthAssessment
    definitions['continuity_beats'] = ContinuityBeat.model_json_schema()
    definitions['scene_transitions'] = SceneTransition.model_json_schema()
    definitions['thread_changes']['properties']['source_event_id'] = dict(type='string', description='Event этого ответа, через который свидетели узнали о новой линии. Участие в character_ids/stakes_for не означает осведомлённость. Без источника новая линия остаётся скрытой.')
    definitions['scene_actions'] = SceneAction.model_json_schema()
    definitions['narrative_developments'] = NarrativeDevelopment.model_json_schema()
    definitions['consequences'] = ConsequenceClaim.model_json_schema()
    definitions['thread_changes']['properties'].update(resolution={'enum':['favorable','negative','open']}, stakes_for=strings, favorable_path=FavorablePath.model_json_schema(), player_evidence=string, player_assertion={'enum':['explicit_choice']})
    definitions['development_evidence'] = record(dict(id=string, actor_id=string, source_event_id=string,
        source_kind={'enum':['event','milestone']}, meaning=string, kind={'enum':['behavior','experience','turning_point']},
        player_evidence=string, player_assertion={'enum':['completed_voluntary_behavior']},
        assertion={'enum':['completed']}), ('id','actor_id','source_event_id','meaning','kind','assertion','evidence'))
    definitions['personality_deltas'] = record(dict(actor_id=string,
        evidence_ids=strings, rationale=string, developmental_fit={'enum':['established_capability']},
        operations={'type':'array','maxItems':3,'items':obj(dict(
            item_id=string, field={'enum':['traits','communication','habits','strengths','weaknesses','fears','preferences','temperament']},
            operation={'enum':['establish','refine','retire']}, text=string,
            expected_text={'type':['string','null']}, expected_revision={'type':'integer','minimum':0}),
            ('item_id','field','operation','expected_text','expected_revision'))}),
        ('actor_id','evidence_ids','rationale','developmental_fit','operations','evidence'))
    definitions['value_deltas'] = record(dict(actor_id=string,item_id=string,
        operation={'enum':['establish','refine','retire']},text=string,
        expected_revision={'type':'integer','minimum':0},expected_text={'type':['string','null']},
        basis={'enum':['explicit_statement','sustained_behavior']},evidence_ids=strings,source_event_id=string,
        player_evidence=string,player_assertion={'enum':['explicit_value']},rationale=string),
        ('actor_id','item_id','operation','expected_revision','expected_text','basis','evidence','rationale'))
    agency = dict(assertion={'enum':['established']}, player_evidence=string,
                  player_assertion={'enum':['explicit_choice']}, decision_actor_id=string)
    definitions['location_changes'] = record(dict(id=string, assertion={'enum':['established']},
        parent_id={'type':['string','null']}, kind=string, aliases=strings), ('id','assertion','evidence'))
    phase = dict(id=string, **agency, actor_id=string, fact_id=string, closure_fact_id=string,
        status={'enum':['active','closed']}, outcome=string, context=string,
        transition={'enum':['voluntary','external']}, replaces=strings)
    definitions['residence_changes'] = record(dict(phase, location_id=string), ('id','assertion','evidence'))
    definitions['role_changes'] = record(dict(phase, kind=string, title=string, organization_id=string, field=string), ('id','assertion','evidence'))
    definitions['role_changes']['properties']['significance'] = {'enum':['major','routine']}
    definitions['organization_changes'] = record(dict(id=string, assertion={'enum':['established']},
        name=string, kind=string, aliases=strings, location_ids=strings, status={'enum':['active','closed','unknown']},
        context=string, fact_id=string, closure_fact_id=string), ('id','assertion','evidence'))
    caps = obj({key:{'type':'boolean'} for key in ('conscious','can_perceive','can_act','can_speak','can_move')})
    definitions['life_changes'] = record(dict(id=string, **agency,
        life_status={'enum':['alive','dead','missing','unknown']}, display_name=string,
        developmental_stage={'enum':['unknown','infant','child','adolescent','adult']},
        capabilities=caps, fact_id=string, parentage_complete_fact_id=string), ('id','assertion','evidence'))
    definitions['condition_changes'] = record(dict(id=string, **agency, actor_id=string,
        description=string, effects=caps, duration={'enum':['temporary','persistent','unknown']},
        status={'enum':['active','resolved','cancelled','unknown_outcome']}, fact_id=string), ('id','assertion','evidence'))
    from backend.runtime_v3.models import ObjectiveRelation
    kinds = list(ObjectiveRelation.model_fields['kind'].annotation.__args__) + ['child']
    definitions['social_relation_changes'] = record(dict(id=string, **agency, kind={'enum':kinds},
        source_id=string,target_id=string,status={'enum':['active','closed']},context=string,
        outcome={'enum':['ended','divorced','widowed','superseded','revoked']},fact_id=string,closure_fact_id=string),
        ('id','assertion','evidence'))
    for field in ('goals', 'intentions', 'obligations'):
        definitions['character_changes']['properties'][field+'_updates'] = dict(type='array', items=record(dict(
            id=string, text=string, status={'enum':['active','completed','cancelled','failed','superseded','expired','blocked']},
            expected_revision={'type':'integer','minimum':0}, source_event_id=string,
            player_evidence=string, player_assertion={'enum':['explicit_choice']},
            assertion={'enum':['completed','abandoned','superseded','impossible','unblocked','still_active','established']},
            dependencies=obj({key:dict(type='array',items=string,maxItems=8) for key in ('characters','roles','organizations')}),
            due_minute={'type':'integer','minimum':0}), ('status','evidence')))
    scheduled = definitions['scheduled_event_changes']
    from backend.runtime_v3.commitments import ASSERTIONS
    scheduled['required'].append('assertion')
    scheduled['properties'].update(assertion={'enum':list(ASSERTIONS)},
        decision_actor_id=string, player_evidence=string, player_assertion={'enum':['explicit_choice']},
        depends_on=dict(type='array', items=string, maxItems=16),
        end_temporal=deepcopy(scheduled['properties']['temporal']))
    definitions['scheduled_event_changes']['properties']['location_id'] = string
    definitions['scheduled_event_changes']['properties']['interrupts'] = {'type':'boolean', 'description':'Только установленное событие, требующее восприятия или участия controlled actor.'}
    for section in ('life_changes','condition_changes','social_relation_changes','residence_changes','role_changes','organization_changes','character_changes','scheduled_event_changes'):
        definitions[section]['properties'].update(source_event_id=string, source_process_id=string)
    from backend.runtime_v3.reproduction import ServiceClaim, NameClaim, BirthClaim
    for section, model in (('reproductive_events', ServiceClaim), ('naming_decisions', NameClaim), ('births', BirthClaim)):
        def wire_schema(node):
            if isinstance(node,dict): return {k:wire_schema(v) for k,v in node.items() if k not in ('title','default')}
            if isinstance(node,list): return [wire_schema(v) for v in node]
            return node
        definitions[section] = wire_schema(model.model_json_schema())
        # Pydantic refs are root-relative; this schema is embedded in an array
        # inside RawTurnResult. Inline the small nested disclosure model here.
        nested = definitions[section].pop('$defs', {})
        def inline_models(node):
            if isinstance(node, dict):
                ref = node.get('$ref', '').removeprefix('#/$defs/')
                if ref in nested: return inline_models(nested[ref])
                return {k:inline_models(v) for k,v in node.items()}
            if isinstance(node, list): return [inline_models(v) for v in node]
            return node
        definitions[section] = inline_models(definitions[section])
    from backend.services.draft_initial import runtime_schema
    from backend.runtime_v3.models import Character, SpaceRules
    profile_fields = runtime_schema(Character)['properties']
    nature = next(v for v in profile_fields['nature']['anyOf'] if v.get('type')=='object')
    nature_required = nature.pop('required', [])  # Partial updates inherit established nature/provenance.
    definitions['life_changes']['properties'].update(nature=nature, nature_transformed={'type':'boolean'},
        involuntary={'type':'boolean'}, **{key:profile_fields[key] for key in ('forms','public_identities','true_name_fact_id','manifestation')})
    definitions['clock_changes'] = record(dict(space_id=string, rate=string, stopped={'type':'boolean'},
        actor_id=string, player_evidence=string, player_assertion={'enum':['explicit_choice']}))
    definitions['locations']['properties']['space'] = runtime_schema(SpaceRules)
    definitions['life_changes']['properties'].update(
        reproductive_capability={'enum':['can_become_pregnant','can_impregnate','neither','unknown']},
        identity_components={'type':'object','additionalProperties':string})
    from backend.runtime_v3.appearance import AppearanceDelta
    definitions['appearance_deltas'] = wire_schema(AppearanceDelta.model_json_schema())
    from backend.runtime_v3.remote_models import ExtractedRemoteEvent
    remote_schema = ExtractedRemoteEvent.model_json_schema()
    contact_schema = remote_schema.pop('$defs')['EstablishedContact']
    remote_schema['properties']['established_contact'] = {'anyOf':[contact_schema, {'type':'null'}]}
    definitions['remote_events'] = remote_schema
    from backend.runtime_v3.remote_models import GroupResponseChange, GroupRequestChange
    definitions['group_request_changes'] = GroupRequestChange.model_json_schema()
    definitions['group_response_changes'] = GroupResponseChange.model_json_schema()
    from backend.runtime_v3.possessions import PossessionDelta
    definitions['possession_deltas'] = wire_schema(PossessionDelta.model_json_schema())
    for section in ('social_relation_changes','role_changes','residence_changes'):
        definitions[section]['properties']['consequence_outcome'] = {'enum':['loss','constructive']}
    for section in ('life_changes','condition_changes','social_relation_changes','residence_changes','role_changes'):
        definitions[section]['required'].remove('assertion')
    movement = definitions['movements']
    movement['description'] = ('Only arrivals actually completed in completed_narrative; future_intent and departure alone are NOT movements. '
        'Keep departure Event and END absence without inventing an endpoint. Preserve confirmed route legs/order.')
    movement['properties']['to_location_id'] = dict(string, description='ID from canonical locations or validated locations[] in THIS response, reached in this Narrative; never null or merely planned.')
    movement['properties']['destination_evidence'] = dict(string, description='Evidence of completed arrival, not a destination named in a plan/promise. Exit evidence alone is insufficient.')
    from backend.services.world import CARD_FIELDS
    definitions['promotions']['properties']['fields']=obj({key:string for key in CARD_FIELDS},CARD_FIELDS)
    from backend.runtime_v3.npc_identity import initial_schema
    character = initial_schema()
    options = character['properties']['nature']['anyOf']
    for i, option in enumerate(options):
        if option == dict(nature, required=nature_required):
            # Share the partial profile shape, keeping creation's required provenance.
            options[i] = dict(allOf=[nature], required=nature_required)
    definitions['promotions']['properties']['character'] = character
    definitions['promotions']['properties'].update(involuntary={'type':'boolean'}, decision_actor_id=string, player_evidence=string, player_assertion={'enum':['explicit_choice']})
    definitions['promotions']['required'].append('character')
    from backend.services.player_agency import PLAYER_SOURCE_DESCRIPTION
    for field in ('emotion','goals','intentions','obligations'):
        definitions['character_changes']['properties'][field]=dict(definitions['character_changes']['properties'][field],description=PLAYER_SOURCE_DESCRIPTION)
    definitions['relationship_changes']['properties']['dimensions']['description']='Закрытый набор: '+', '.join(RELATION_DIMENSIONS)+'. Не добавляй ключи; иной смысл — в context.'
    definitions['events']['dependentRequired'] = {
        'player_action_id': ['actor_id', 'target_ids', 'player_evidence'],
        'player_assertion': ['player_action_id'],
    }
    from backend.runtime_v3.player_actions import PlayerAgencyReview
    agency_schema = PlayerAgencyReview.model_json_schema()
    agency_defs = agency_schema.pop('$defs')
    agency_schema['properties']['actions']['items'] = agency_defs['PlayerAction']
    agency_schema['properties']['narrative_audit'] = dict(
        anyOf=[dict(type='array', items=agency_defs['NarrativeAgencyItem']), dict(type='null')], default=None)
    schema = obj(dict(player_agency=agency_schema, metadata={'type':'object','additionalProperties':True},final_scene=obj(dict(location_id={'type':['string','null']},present_character_ids=strings,observed_character_ids=strings,
        remote_interactions={'type':'array','items':record(dict(actor_id=string,
            channel={'enum':['message','phone','video','radio','other']}), ('actor_id','channel','evidence')),
            'description':'Только продолжающееся в конце хода активное удалённое взаимодействие. Старое сообщение, план позвонить и упоминание не подходят. Повторно подтверди каждый ход; отсутствие/[] завершает взаимодействие.'},
        due_birth_assessments=dict(type='array', items=DueBirthAssessment.model_json_schema(), maxItems=24),
        compression=Compression.model_json_schema(),situation=string,situation_evidence=evidence,elapsed_minutes={'type':'integer','minimum':0,'maximum':10080}), ('location_id','present_character_ids')),
        choices={'type':'array','items':obj(dict(action=string,speech=string,basis_ids=strings,kind={'enum':['question','proposal','information','decision','opportunity']}),('action','speech'))}, **{key:{'type':'array','items':value} for key,value in definitions.items()}), ('final_scene',))
    schema['description'] = ('RawTurnResult: только наблюдения и подтверждённые изменения. Не создавай StatePatch. '
        'Final scene — конечный состав сцены, не доказательство прибытия: смена установленного положения требует movements/source_event_id принятого Event. observed — видимые вне сцены. '
        'Не копируй scene_id, last_event_id. Не придумывай время Event. '
        'Dimensions — закрытый набор; непредставимый смысл сохраняй в context.')
    def optional_evidence(node):
        if isinstance(node, dict):
            if isinstance(node.get('required'), list):
                node['required'] = [k for k in node['required'] if k != 'evidence']
            for value in node.values(): optional_evidence(value)
        elif isinstance(node, list):
            for value in node: optional_evidence(value)
    optional_evidence(schema)
    return schema


@lru_cache(maxsize=1)
def input_fields():
    """Producer fields plus the conditional phone/LTA extensions of this schema."""
    fields={key:set(value['items'].get('properties',{})) for key,value in extraction_schema()['properties'].items()
            if key in SECTIONS}
    fields['publications'] = {'author','text','target','player_evidence'}
    fields['events'].add('interaction_channel')
    fields['scheduled_event_changes'].update(('remote_source_ids','remote_time_source_id','player_source_id','call_time_source_id','call_evidence'))
    fields['call_lifecycle_changes']={'call_id','actor_id','assertion','evidence','player_evidence'}
    fields['physical_projections']={'event_id','text','evidence'}
    fields['final_scene']=set(extraction_schema()['properties']['final_scene']['properties'])
    return fields


def prompt_schema(*, social=False, relationship_evidence=True, reproduction=True, births=True, favorable_paths=True, communication=None, groups=True, voice=False, elapsed_required=False, historical=True, player_agency_required=False, agency_audit_required=True, consequence_first=False, grounded_choices=False, explicit_departures=False, semantic_slice=False, scene_sequence=False, spatial_version=6, camera_mode=None):
    """Model-facing projection of canonical types, with focused field guidance."""
    def structural(node):
        if isinstance(node, dict):
            result = {k:structural(v) for k,v in node.items() if (k != 'title' or not isinstance(v,str)) and k != 'default' and (k != 'description' or not isinstance(v, str))}
            # Lossless JSON Schema reductions keep new optional domains inside
            # existing model limits; runtime validation is unchanged.
            if result.get('type') == 'string' and (isinstance(result.get('const'), str) or
                    isinstance(result.get('enum'), list) and all(isinstance(v, str) for v in result['enum'])):
                result.pop('type')
            choices = result.get('anyOf')
            if isinstance(choices, list) and choices and all(isinstance(c, dict) and set(c) == {'type'} and isinstance(c['type'], str) for c in choices):
                result.pop('anyOf')
                result['type'] = list(dict.fromkeys(c['type'] for c in choices))
            # Nullable enums have an equivalent enum union, without duplicating
            # an anyOf wrapper and a null schema at every optional discriminator.
            choices = result.get('anyOf')
            if isinstance(choices,list) and choices and all(
                    isinstance(c,dict) and (set(c)=={'enum'} or c=={'type':'null'}) for c in choices):
                result.pop('anyOf')
                result['enum']=[v for c in choices for v in (c['enum'] if 'enum' in c else [None])]
            if result.get('required') == []: result.pop('required')
            return result
        if isinstance(node, list): return [structural(v) for v in node]
        return node
    # Keep properties named "description"; remove only JSON Schema annotations.
    schema = structural(extraction_schema())
    if spatial_version < 10:
        schema['properties'].pop('clock_changes',None)
        for key in ('nature','forms','public_identities','true_name_fact_id','manifestation','involuntary','nature_transformed'):
            schema['properties']['life_changes']['items']['properties'].pop(key,None)
            schema['properties']['promotions']['items']['properties']['character']['properties'].pop(key,None)
        for key in ('decision_actor_id', 'player_evidence', 'player_assertion','involuntary'):
            schema['properties']['promotions']['items']['properties'].pop(key, None)
        schema['properties']['locations']['items']['properties'].pop('space',None)
    if not semantic_slice:
        schema['properties'].pop('information_events')
        schema['properties'].pop('chronology_claims', None)
    else:
        # New perceptions use one representation. The legacy parser remains
        # available, and repair restores this schema for an existing proposal.
        schema['properties'].pop('knowledge_gained')
    # New generation requires provenance; legacy raw/saved payloads remain readable.
    schema['properties']['movements']['items']['required'] += ['assertion'] + ([] if consequence_first else ['source_event_id'])
    if consequence_first:
        required_movement = schema['properties']['movements']['items']['required']
        if 'evidence' in required_movement:
            required_movement.remove('evidence')
        # Input form only: Calendar normalizes stable day IDs into canonical ints.
        schedule = schema['properties']['scheduled_event_changes']['items']['properties']
        for name in ('temporal', 'end_temporal'):
            temporal = schedule[name]
            temporal['properties']['weekday'] = {'type': ['string', 'null'],
                'description': 'calendar_weekdays.id'}
            if name == 'end_temporal':
                continue
            schedule[name] = {'anyOf': [temporal, {'type': 'object', 'additionalProperties': False,
                'properties': {'time': {'type': 'string', 'pattern': r'^([01]\d|2[0-3]):[0-5]\d$'}},
                'required': ['time']}]}
    if explicit_departures:
        movement = schema['properties']['movements']['items']
        movement['properties']['assertion'] = {'enum': ['completed_arrival', 'departure']}
        movement['properties']['to_location_id'] = {'type': ['string', 'null']}
        movement['description'] = ('Arrival/departure; source Event optional, conflicting supplied fields reject.'
            if consequence_first else 'Arrival: reached endpoint. Departure: null endpoint, known from_location_id, accepted departure Event at origin; same order. END absence alone changes no geography.')
    if semantic_slice:
        schema['properties']['movements']['items']['properties']['assertion']['enum'] += ['intent', 'attempt']
        for field in ('actor_evidence', 'destination_evidence'):
            schema['properties']['movements']['items']['properties'].pop(field, None)
    if grounded_choices:
        choice = schema['properties']['choices']['items']
        choice['properties']['grounding'] = {'type':'object', 'additionalProperties':False,
            'properties':{'fact_ids':{'type':'array','items':{'type':'string'}},
                          'from_scene':{'type':'boolean'}},
            'required':['fact_ids','from_scene']}
        choice['required'].append('grounding')
    if player_agency_required:
        if not consequence_first:
            schema['required'].append('player_agency')
        agency = schema['properties']['player_agency']
        if agency_audit_required:
            if not consequence_first:
                agency['required'].append('narrative_audit')
            agency['properties']['narrative_audit'] = agency['properties']['narrative_audit']['anyOf'][0]
            action = agency['properties']['actions']['items']
            action['required'].append('target_mode')
            action['properties']['player_evidence']['description'] = 'Exact current input quote, once.'
            action['properties']['target_ids']['description'] = 'Intended canonical targets, not witnesses; noncanonical objects=[].'
            action['properties']['narrative_target_ids']['description'] = 'Actual targets; partial=subset, deferred may be [].'
            action['properties']['target_mode']['description'] = 'interaction=contact; reference=observe/mention, no delivery.'
            agency['properties']['narrative_audit']['description'] = ('Optional findings; incidental_detail/uncertain grant no canonical authority.' if consequence_first else 'Significant controlled acts across WHOLE prose, even outside Events.')
            event = schema['properties']['events']['items']
            event['dependentRequired']['player_action_id'] = ['actor_id', 'target_ids']
            event['properties']['player_action_id']['description'] = 'Reviewed action ID; quote inherited. NPC reply stays separate.'
            event['properties']['target_ids']['description'] = 'Own achieved targets: subset of action actual targets; union covers them.'
        else:
            agency['properties'].pop('narrative_audit')
    else:
        schema['properties'].pop('player_agency')
        schema['properties']['events']['items'].pop('dependentRequired', None)
        for field in (('player_action_id',) if semantic_slice else ('actor_id', 'target_ids', 'player_action_id')):
            schema['properties']['events']['items']['properties'].pop(field)
    if elapsed_required:
        schema['properties']['final_scene']['required'].append('elapsed_minutes')
    if not relationship_evidence:
        for field in ('source_event_ids', 'assertion', 'rationale'):
            schema['properties']['relationship_changes']['items']['properties'].pop(field)
    if not historical:
        remote = schema['properties']['remote_events']['items']['properties']
        remote.pop('artifact_id', None)
        remote.pop('reader_id', None)
        remote['channel']['enum'] = ['TEXT_MESSAGE', 'VOICE_CALL']
    if not groups:
        schema['properties'].pop('group_request_changes', None)
        schema['properties'].pop('group_response_changes', None)
    if communication is False:
        schema['properties'].pop('remote_events')
    if communication:
        schema['properties']['events']['items']['properties']['interaction_channel']={'enum':['physical','call']}
        props=schema['properties']['scheduled_event_changes']['items']['properties']
        props['remote_source_ids']={'type':'array','items':{'type':'string'},'maxItems':8}
        props['remote_time_source_id']={'type':'string'}
        props['player_source_id']={'type':'string'}
        schema['properties']['choices']['items']['properties']['device_control']={'enum':['answer','decline','ignore','end']}
    if voice:
        schema['properties']['call_lifecycle_changes']={'type':'array','maxItems':1,'items':{'type':'object','properties':{'call_id':{'type':'string'},'actor_id':{'type':'string'},'assertion':{'enum':['completed_end']},'evidence':{'type':'string'},'player_evidence':{'type':'string'}},'required':['call_id','actor_id','assertion']}}
        schema['properties']['physical_projections']={'type':'array','items':{'type':'object','properties':{'event_id':{'type':'string'},'text':{'type':'string'}},'required':['event_id','text']}}
        props=schema['properties']['scheduled_event_changes']['items']['properties']
        props['call_time_source_id']={'type':'string'}
        props['call_evidence']={'type':'array','maxItems':8,'items':{'type':'object','properties':{'source_id':{'type':'string'},'actor_id':{'type':'string'},'quote':{'type':'string'},'assertion':{'enum':['proposal','assent','cancellation','outcome']}},'required':['source_id','actor_id','quote','assertion']}}
        schema['properties']['choices']['items']['properties']['interaction_channel']={'enum':['physical','call']}
    if not favorable_paths:
        for key in ('favorable_path','resolution','stakes_for'):
            schema['properties']['thread_changes']['items']['properties'].pop(key,None)
    if not reproduction:
        for field in ('reproductive_events','naming_decisions','births'):
            schema['properties'].pop(field)
    if not births: schema['properties'].pop('births',None)
    if not reproduction or not births:
        schema['properties']['final_scene']['properties'].pop('due_birth_assessments', None)
    if agency_audit_required:
        schema['properties']['events']['items']['properties']['minute']['description'] = 'Known absolute world minute; otherwise OMIT. Sequence uses order.'
        # Preserve only high-risk birth-source annotations, not all domain prose.
        def birth_guidance(node):
            if isinstance(node, dict):
                props = node.get('properties', {})
                if 'basis' in props and 'source_actor_id' in props:
                    props['basis']['description'] = 'announcement=spoken disclosure; observation=direct perception of the child, not hearing a speaker.'
                    props['source_actor_id']['description'] = 'Actual canonical speaker, null for a genuinely unknown speaker; never substitute a listener.'
                for child in node.values(): birth_guidance(child)
            elif isinstance(node, list):
                for child in node: birth_guidance(child)
        birth_guidance(schema['properties'].get('births', {}))
        schema['properties'] = {**{k:v for k,v in schema['properties'].items() if k != 'final_scene'},
                                'final_scene': schema['properties']['final_scene']}
    if scene_sequence:
        from backend.runtime_v3.scene_steps import project_schema
        schema = structural(project_schema(schema, version=spatial_version, camera_mode=camera_mode))
    if social and spatial_version >= 11:
        schema['properties']['publications'] = dict(type='array', maxItems=8, description='Только реально опубликованный в сцене новый пост или комментарий. target — ID оригинала. Для действия героя нужна цитата команды.',items=dict(
            type='object',additionalProperties=False,required=['author','text'],properties=dict(
                author=dict(type='string'),text=dict(type='string',minLength=1,maxLength=5000),
                target=dict(type='string'),player_evidence=dict(type='string'))))
    return compact_prompt_schema(schema, agency_audit_required=agency_audit_required, scene_sequence=scene_sequence)


def compact_prompt_schema(schema, *, agency_audit_required, scene_sequence):
    """Existing lossless factoring, shared by the prompt and wire schema."""
    from collections import Counter
    counts = Counter()
    schema_keywords = {'type', 'enum', 'const', 'anyOf'} | ({'properties', 'required', 'allOf', 'oneOf'} if scene_sequence else set())

    def key(node):
        return json.dumps(node, ensure_ascii=False, sort_keys=True, separators=(',', ':'))

    def count(node):
        if isinstance(node, dict):
            if set(node) & schema_keywords and len(key(node)) > 13:
                counts[key(node)] += 1
            for value in node.values(): count(value)
        elif isinstance(node, list):
            for value in node: count(value)
    count(schema)
    # v6 transport expands anchors to standard JSON pointers. Factoring tiny
    # primitives using the shorter legacy anchor cost would grow the wire schema.
    ref_size = 20 if scene_sequence else 13
    shared = {value: ('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'[index] if index<52 else 's'+str(index)) for index, value in enumerate(sorted((k for k, n in counts.items() if n > 1 and n*(len(k)-ref_size)>len(k)+25),key=lambda k:(-counts[k],k)))}

    if agency_audit_required:
        def name_records(node, hint='Record'):
            if isinstance(node, dict):
                value = key(node)
                if value in shared and 'properties' in node:
                    name = ''.join(part.capitalize() for part in hint.split('_'))
                    if name not in shared.values(): shared[value] = name
                for field, child in node.get('properties', {}).items(): name_records(child, field)
                if 'items' in node: name_records(node['items'], hint)
                for child in node.get('anyOf', []): name_records(child, hint)
            elif isinstance(node, list):
                for child in node: name_records(child, hint)
        name_records(schema)

    def compact(node, root=False):
        if isinstance(node, dict):
            if not root and key(node) in shared: return {'$ref':'#'+shared[key(node)]}
            return {name:compact(value) for name, value in node.items()}
        if isinstance(node, list): return [compact(value) for value in node]
        return node
    result = compact(schema)
    result['$defs'] = {**result.get('$defs', {}), **{name:dict(compact(json.loads(value), root=True), **{'$anchor':name}) for value, name in shared.items()}}
    # Counting before factoring can leave definitions referenced only once:
    # their original occurrences now live inside another shared definition.
    # Inline those wrappers losslessly rather than paying for an anchor + ref.
    while True:
        refs = Counter()
        def references(node):
            if isinstance(node, dict):
                if '$ref' in node: refs[node['$ref']] += 1
                for child in node.values(): references(child)
            elif isinstance(node, list):
                for child in node: references(child)
        references(result)
        single = {name for name in result['$defs'] if refs['#'+name] + (refs['#/$defs/'+name] if scene_sequence else 0) == 1}
        if not single: break
        def inline(node):
            if isinstance(node, dict):
                name = node.get('$ref', '').removeprefix('#/$defs/').removeprefix('#')
                if set(node) == {'$ref'} and name in single:
                    return inline({k:v for k,v in result['$defs'][name].items() if k != '$anchor'})
                return {k:inline(v) for k,v in node.items()}
            if isinstance(node, list): return [inline(v) for v in node]
            return node
        expanded = inline(result)
        expanded['$defs'] = {k:v for k,v in expanded['$defs'].items() if k not in single}
        result = expanded
    if scene_sequence:
        from backend.services.structured_extraction import wire_schema
        result = wire_schema(result)
    return result


def repair_feedback(diagnostic, payload, before, previous_complete=None):
    """Retry-only context: never infer scene semantics from prose in Python."""
    if isinstance(payload, str):
        try: payload = json.loads(payload)
        except ValueError: pass  # Preserve malformed output verbatim for repair.
    # Full diagnostics remain in game_jobs; the prompt needs only repair evidence.
    rows = diagnostic if isinstance(diagnostic, list) else [diagnostic]
    details = [{key: row[key] for key in ('code', 'path', 'source_ids', 'reason', 'repair_reason', 'action', 'temporal_boundary', 'related_paths',
                'current_time', 'previous_temporal', 'previous_window', 'previous_anchor',
                'allowed_candidate_ids', 'local_id', 'order', 'source_order', 'location_id') if key in row} for row in rows]
    # Keep the legacy first-error summary, without duplicating its long reason
    # and source lists. The diagnostics array retains every complete record.
    detail = {key:details[0][key] for key in ('code','path') if key in details[0]}
    # Retain topology for referenced endpoints even if relevance omitted them.
    # The context builder removes only copies already in its canonical slice.
    referenced = set()
    def references(value):
        if isinstance(value, dict):
            for child in value.values(): references(child)
        elif isinstance(value, list):
            for child in value: references(child)
        elif isinstance(value, str) and value in before['locations']:
            referenced.add(value)
    references(payload)
    omitted = {}
    if isinstance(previous_complete, str):
        try: previous_complete = json.loads(previous_complete)
        except ValueError: previous_complete = None
    if isinstance(payload, dict) and isinstance(previous_complete, dict):
        omitted = {key:previous_complete[key] for key in ('final_scene', *SECTIONS)
                   if key not in payload and previous_complete.get(key)}
    required = ['final_scene'] + [key for key in SECTIONS if
        (isinstance(payload, dict) and payload.get(key)) or omitted.get(key)]
    return json.dumps(dict(diagnostic=detail, diagnostics=details, original_extraction=payload,
        response_required=required,
        **({'omitted_sections_from_previous_proposal':omitted} if omitted else {}),
        known_locations={lid:{k:v for k,v in before['locations'][lid].items()
                             if k in ('id','name','aliases','parent_id','kind')} for lid in sorted(referenced)},
        canonical_context='Use the supplied immutable current state/camera/locations; original_extraction — предварительный отклонённый ответ, не канон.',
        contract=(
            'narrative-authority-v1: repair INTERPRETATION, not a saved status. original_extraction — предварительный отклонённый ответ, не канон. '
            'Read the unchanged full Narrative against immutable before and current player_input; fix all diagnostics/dependencies together. '
            'Preserve confirmed Events, facts, witnesses, real sources and ALL knowledge acquisitions; repair supported links. '
            'Never remove witnesses while retaining impossible contact, substitute a speaker, invent arrival/consent or suppress confirmed learning. '
            'Recheck both agency directions across prose, including unrecorded replies/gestures/decisions. If Narrative itself violates agency/canon, '
            'return player_agency.status=violated (uncertain if unprovable), using existing reauthor/abandon; do not launder it by editing JSON. '
            'Supplied contact Events: actual actor, verified action quote and delivered recipients. Follow the request schema; omit duplicate quotes, never overwrite explicit conflicts. '
            'Preserve significant player contact and NPC reply/fact_ids/knowledge_gained; no Event per everyday gesture. Never relabel the NPC response as player-authored. '
            'Align events/movements/final_scene/character_changes at scene granularity: future_intent/preparation is not departure; '
            'unknown destination stays unknown. future_intent/departure is not completed_arrival, even at a newly registered endpoint. Movement owns the route; optional sources must agree, not duplicate it. '
            'New locations and autonomous background movement remain valid; no automatic player Knowledge. Observed is visibility, not contact proof. '
            'This is the only automatic repair; return ONLY the full RawTurnResult matching JSON Schema. '
            'For compound input, split distinct clauses/targets into separate PlayerActions when appropriate; a shared action uses one full quote inherited by its Events. Do not invent Events. '
            'Always return final_scene, including unchanged fields, and every response_required section. Omitted sections from an earlier proposal are UNACCEPTED context to recheck, not a patch to apply. '
            'diagnostic, diagnostics, original_extraction, omitted_sections_from_previous_proposal, response_required, known_locations, canonical_context and contract are INPUT feedback keys, '
            'NOT output fields. Do not copy this feedback envelope or return a patch. '
            'Never rewrite before/History or the Narrative.'
        )), ensure_ascii=False, separators=(',', ':'))


def prune_schema_definitions(schema):
    """Drop unreachable definitions after optional wire sections were elided."""
    used=set()
    def visit(node):
        if isinstance(node,dict):
            ref=node.get('$ref','').removeprefix('#/$defs/').removeprefix('#')
            if ref and ref not in used:
                used.add(ref);visit(schema.get('$defs',{}).get(ref,{}))
            for value in node.values():visit(value)
        elif isinstance(node,list):
            for value in node:visit(value)
    visit(schema['properties'])
    schema['$defs']={key:value for key,value in schema.get('$defs',{}).items() if key in used}
    return schema
