"""Deterministic claims -> patch, with field/record-local optional salvage."""
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import unicodedata
import uuid
from typing import Literal
from pydantic import ValidationError
from backend.runtime_v3.models import (Character, Location, Fact,
    Thread, ScheduledEvent, StatePatch, WorldHistoryV3, identity, fatal, assert_world_state_v3_invariants)
from backend.runtime_v3.lifecycle import active_texts, replace_active, apply_changes
from backend.runtime_v3.raw import RawTurnResult
from backend.runtime_v3.history import INFORMATION_MEDIA
from backend.services.player_agency import PLAYER_FIELDS, supported_player_field


def normalized(text):
    value=unicodedata.normalize('NFC',text).translate(str.maketrans({c:chr(34) for c in '«»“”„'}))
    return ' '.join(value.split())


def matches_player_quote(quote, player_input, version):
    """Extraction may wrap a verbatim excerpt in one pair of quotation marks."""
    if not isinstance(quote, str) or not (value := normalized(quote)):
        return False
    source = normalized(player_input)
    if value in source:
        return True
    if version >= 11 and len(value) > 2 and value[0] == value[-1] == '"':
        excerpt = value[1:-1].strip()
        return bool(excerpt) and excerpt in source
    return False


@dataclass
class ResolvedTurn:
    state: dict
    patch: StatePatch
    history: dict
    warnings: list
    choices: list
    cards: list
    pending_reviews: dict


class StateResolver:
    def __init__(self, before, narrative, player_input, *, turn_id=None, observed=True, actor_names=None, protected_actor_id=None, mode: Literal["turn", "background"] = "turn", protected_knowledge_actor_ids=None, milestone_query=None, development_query=None, death_policy=None, pacing_decision=None, initiative_decision=None, continuity_decision=None, minimal_promotion_ids=None, event_namespace=None, runtime_time_skip=False, require_elapsed=False, relationship_query=None, relationship_receipts=None, remote_semantic_sources=None, call_sources=None, letter_sources=None, require_player_agency=False, require_due_birth_assessment=False, agency_audit_required=False, consequence_first=False, preserve_scene_locations=False, choice_grounding_required=False, semantic_slice=False, chronology_events=None, scene_sequence=False, scene_version=6, advance_period_id=None, period_authority=None, hero_assessment=None, advance_external=False):
        if mode not in ("turn", "background"):
            raise ValueError("Неизвестный режим StateResolver.")
        from backend.services.letter_sources import parse, enabled
        sources = letter_sources if letter_sources is not None else parse(narrative) if enabled(before) else []
        self.scene_version = scene_version
        self.scene_sequence = scene_sequence
        self.semantic_slice = semantic_slice
        self.chronology_events = {e['id']:e for e in (chronology_events or []) if isinstance(e, dict) and isinstance(e.get('id'), str)}
        self.agency_audit_required = agency_audit_required
        self.consequence_first = consequence_first
        self.preserve_scene_locations = preserve_scene_locations or mode == 'background'
        self.choice_grounding_required = choice_grounding_required
        self.require_player_agency = require_player_agency or agency_audit_required
        self.require_due_birth_assessment = require_due_birth_assessment
        self.letter_sources = {a["id"]: a for a in sources}
        self.call_sources = call_sources or {}
        self.remote_semantic_sources = remote_semantic_sources or {}
        self.minimal_promotion_ids = set(minimal_promotion_ids or ())
        self.relationship_query = relationship_query
        self.relationship_receipts = relationship_receipts or []
        self.period_authority = period_authority
        self.hero_assessment = hero_assessment
        self.advance_external = advance_external and advance_period_id is not None
        self.advance_period_id = advance_period_id
        self.event_namespace = event_namespace
        self.protected_actor_id = protected_actor_id or before['camera']['controlled_actor_id']
        from backend.runtime_v3.pacing import NarrativeDeathPolicy
        self.death_policy = death_policy or NarrativeDeathPolicy()
        self.pacing_decision = pacing_decision
        self.initiative_decision = initiative_decision
        self.continuity_decision = continuity_decision
        self.mode = mode
        self.runtime_time_skip = runtime_time_skip
        self.require_elapsed = require_elapsed
        self.protected_knowledge_actor_ids = set(protected_knowledge_actor_ids or [self.protected_actor_id])
        self.milestone_query = milestone_query
        self.development_query = development_query
        self.actor_names=actor_names or {}
        self.before = assert_world_state_v3_invariants(before)
        self.state = deepcopy(self.before)
        from backend.runtime_v3.migration import initialize_calendar
        initialize_calendar(self.state)
        self.sources = [normalized(narrative), normalized(player_input)]
        self.player_input, self.narrative, self.observed = player_input, narrative, observed
        self.turn_id = turn_id if turn_id is not None else before['meta']['turn_id'] + 1
        self.warnings, self.cards = [], []
        self.pending_reviews = {}
        self.history = WorldHistoryV3()

    def warn(self, section, index, reason, field=None, entity=None, code='optional_record_invalid'):
        section={'character_changes':'characters','relationship_changes':'relationships','knowledge_gained':'knowledge','thread_changes':'threads','scheduled_event_changes':'scheduled_events'}.get(section,section)
        value = dict(type='sanitized_delta',section=section,index=index,reason=reason,code=code,
            action='drop_field' if field else 'drop_record')
        if field: value['field'] = field
        if entity: value['entity'] = entity
        self.warnings.append(value)

    def supported(self, record):
        """Extraction owns semantics. A current-turn record has turn provenance.

        Player-owned evidence and external-source ownership are checked by their
        domain handlers; this method never interprets literary wording.
        """
        return isinstance(record, dict) and isinstance(record.get('evidence', ''), str)

    def records(self, raw, section, *, evidence=True):
        seen=set()
        for i, item in enumerate(raw.records[section]):
            if not isinstance(item, dict):
                self.warn(section,i,'ожидался объект')
            elif evidence and not self.supported(item) and not (section=='scheduled_event_changes' and self.remote_commitment_supported(item)):
                self.warn(section,i,'нет подтверждённого источника', code='evidence_unsupported')
            else:
                key=item.get('id')
                if section=='relationship_changes':
                    key=(item.get('source_id'),item.get('target_id')) if all(isinstance(item.get(k),str) for k in ('source_id','target_id')) else None
                if section not in ('movements','knowledge_gained') and (isinstance(key,str) or isinstance(key,tuple)):
                    if key in seen:fatal('повторный canonical ID записи','canonical_id_conflict',repairable=True,section=section,index=i)
                    seen.add(key)
                yield i, item

    def remote_commitment_supported(self, record):
        from backend.runtime_v3.remote import commitment_sources
        from backend.runtime_v3.call_continuity import commitment_sources as voice_sources
        quote=record.get('evidence')
        if record.get('call_evidence'):
            return isinstance(quote,str) and bool(normalized(quote)) and any(normalized(quote) in normalized(e['content']) for e in voice_sources(self,record))
        return isinstance(quote,str) and bool(normalized(quote)) and any(
            normalized(quote) in normalized(e['content']) for e in commitment_sources(self.before,record,delivered=bool(self.remote_semantic_sources)))

    def actor(self, value, section, index):
        if not isinstance(value,str) or value not in self.state['characters']:
            fatal('неизвестный обязательный character_id', 'unknown_character', repairable=True, section=section,index=index)
        return value

    def movement_authorized(self, item, events, actions):
        # Called only after Event provenance, physical presence and completions
        # have been validated on the isolated candidate. Never authorize from raw.
        quote = item.get('player_evidence')
        source = item.get('source_event_id')
        event = events.get(source) if isinstance(source, str) else None
        action = (event or {}).get('player_action')
        reference = item.get('player_action_id')
        if reference is not None:
            direct = actions.get(reference) if isinstance(reference, str) else None
            if not direct or action and action['id'] != reference:
                return False
            action = direct.model_dump()
        linked = (self.consequence_first and action
                  and (reference is not None or event.get('actor_id') == self.protected_actor_id)
                  and action['meaning'] == 'preserved'
                  and action['outcome'] in ('completed', 'partial'))
        if linked and 'player_evidence' in item:
            if not isinstance(quote, str) or normalized(quote) != normalized(action['player_evidence']):
                return False
        if item.get('player_assertion') == 'explicit_choice':
            if linked and 'player_evidence' not in item:
                return True
            return isinstance(quote, str) and bool(normalized(quote)) and normalized(quote) in normalized(self.player_input)
        if 'player_assertion' not in item and linked:
            return True
        return (item.get('player_assertion') == 'involuntary' and not linked
                and event is not None and self.protected_actor_id in event['participants'])

    def typed(self, model, values, section, index, *, required_code=None):
        try:
            return model.model_validate(values).model_dump()
        except ValidationError as exc:
            if required_code:
                error = exc.errors(include_input=False, include_url=False, include_context=False)[0]
                path = f'{section}[{index}]'
                for part in error['loc']:
                    path += f'[{part}]' if isinstance(part, int) else f'.{part}'
                fatal(error['msg'], required_code, repairable=True, section=section,
                      index=index, entity=values.get('id'), path=path)
            self.warn(section,index,'некорректная необязательная запись', code='optional_schema_invalid')
            return None

    def raise_independent_errors(self, raw, events, rejected_events, elapsed, errors):
        """Finish independent domain diagnostics on a disposable failed candidate.

        No resolve retries, payload deletion or persistence. Temporal validation
        must see accepted Life/Birth/Commitment transitions; an invalid source
        or transition makes that dependent check inconclusive, not another error.
        """
        from copy import copy
        from backend.services.world_delta_errors import StructuralDeltaError
        from backend.runtime_v3.life import apply_life
        from backend.runtime_v3.reproduction import apply_reproduction
        from backend.runtime_v3.commitments import apply_commitments
        from backend.runtime_v3.continuity import validate_temporal_boundaries
        probe = copy(self)
        probe.state, probe.history = deepcopy(self.state), deepcopy(self.history)
        probe.warnings = deepcopy(self.warnings)
        probe.cards, probe.pending_reviews = deepcopy(self.cards), deepcopy(self.pending_reviews)
        errors = list(errors)
        candidate = deepcopy(raw)
        temporal_ready = not any(row['section'] in ('births', 'reproductive_events', 'naming_decisions')
                                 for error in errors for row in error.diagnostics('preflight'))
        try:
            apply_life(probe, candidate)
        except StructuralDeltaError as exc:
            errors.append(exc)
            temporal_ready = False
        birth_sources_invalid = any(isinstance(row, dict) and isinstance(row.get('source_event_id'), str)
                                    and row['source_event_id'] in rejected_events
                                    for section in ('births', 'reproductive_events', 'naming_decisions')
                                    for row in candidate.records[section])
        if temporal_ready and not birth_sources_invalid:
            try:
                apply_reproduction(probe, candidate, events)
            except StructuralDeltaError as exc:
                errors.append(exc)
                temporal_ready = False
        else:
            temporal_ready = False
        try:
            apply_commitments(probe, candidate)
        except StructuralDeltaError as exc:
            errors.append(exc)
            temporal_ready = False
        if temporal_ready:
            try:
                validate_temporal_boundaries(probe, elapsed)
            except StructuralDeltaError as exc:
                errors.append(exc)
        raise StructuralDeltaError.combine(errors)

    def resolve(self, payload):
        from backend.services.world_delta_errors import StructuralDeltaError
        try:
            result = self._resolve(payload)
            if self.period_authority:
                self.period_authority.check_assent(self, result, self.hero_assessment)
            raw = getattr(self, 'source_raw', None)
            if raw is not None and raw.semantic_candidate:
                from backend.runtime_v3.scene_steps import source_diagnostic
                result.warnings = [source_diagnostic(raw, row) for row in result.warnings]
            return result
        except StructuralDeltaError as exc:
            raw=getattr(self,'source_raw',None)
            if raw is None or not raw.semantic_candidate:raise
            from backend.runtime_v3.scene_steps import source_diagnostic
            errors=[]
            pending = getattr(self, 'preflight_errors', [])
            rows = exc.diagnostics('validation')
            for prior in pending:
                for row in prior.diagnostics('validation'):
                    if not any(r['code']==row['code'] and r.get('path')==row.get('path') for r in rows): rows.append(row)
            for row in rows:
                translated=source_diagnostic(raw,row)
                path={k:v for k,v in translated.items() if k not in ('code','repair_error_code','repair_error_type','repair_reason','stage')}
                errors.append(StructuralDeltaError(row.get('repair_reason',str(exc)),row['code'],repairable=exc.repairable,**path))
            raise StructuralDeltaError.combine(errors) from exc

    def _resolve(self, payload):
        from backend.services.world_delta_errors import StructuralDeltaError
        if self.scene_sequence and not isinstance(payload, RawTurnResult):
            from backend.runtime_v3.scene_steps import compile_scene
            raw = compile_scene(payload, self.before, self.narrative, self.turn_id, namespace=self.event_namespace, version=self.scene_version, defer_errors=True)
        else:
            raw = deepcopy(payload) if isinstance(payload, RawTurnResult) else RawTurnResult.parse(payload)
        if self.semantic_slice:
            from backend.runtime_v3.raw import compile_semantic
            raw = compile_semantic(raw, self.before, self.narrative, self.turn_id, namespace=self.event_namespace)
            from backend.runtime_v3.continuity import validate_chronology
            if self.scene_version < 10:
                validate_chronology(self, raw)
        elif raw.records['information_events'] or raw.records['chronology_claims']:
            fatal('Семантический срез недоступен в записанной версии запроса.', 'contract_version_mismatch', repairable=True)
        if self.period_authority:
            self.period_authority.check(self, raw, self.hero_assessment)
            # This disposable observer resolution has no EXTERNAL participant after
            # the server has checked the exact proposal against the scoped grant.
            self.protected_actor_id = None
            self.protected_knowledge_actor_ids.discard(self.period_authority.actor)
        self.source_raw = raw
        self.warnings.extend(raw.warnings)
        from backend.runtime_v3.continuity import validate_due_birth_assessments
        if self.scene_version < 10:
            validate_due_birth_assessments(self, raw)
        from backend.runtime_v3.player_actions import review
        preflight_errors = []
        for row in raw.preflight_errors:
            path={k:v for k,v in row.items() if k not in ('code','repair_error_code','repair_error_type','repair_reason','stage')}
            preflight_errors.append(StructuralDeltaError(row['repair_reason'], row['code'], **path))
        self.preflight_errors = preflight_errors
        player_actions = {} if self.scene_version >= 10 else review(self, raw, errors=preflight_errors if self.scene_sequence else None)
        s = self.state
        from backend.runtime_v3.pacing import validate_risk
        if self.scene_version < 10 or self.advance_period_id:
            validate_risk(self, raw)
        from backend.runtime_v3.residence import apply_locations
        apply_locations(self, raw)
        for i, item in self.records(raw,'promotions'):
            cid = item.get('id')
            if any(cid==ch['id'] for p in s['pregnancies'].values() for ch in p['children']):
                self.warn('promotions',i,'Reserved birth identity is created only by Runtime.',code='birth_identity_reserved'); continue
            from backend.services.npc_review import promotion_card, identity_card, assign_new_portrait
            from backend.runtime_v3.life import _proof
            creator = ((item.get('character') or {}).get('nature') or {}).get('creator_id')
            decision_actor = item.get('decision_actor_id')
            if decision_actor and decision_actor not in s['characters']:
                self.warn('promotions', i, 'Неизвестный автор решения.', code='creation_actor_invalid')
                continue
            decision = decision_actor or (creator if item.get('involuntary') is not True else None)
            if self.protected_actor_id and self.protected_actor_id == decision and not _proof(self, item):
                self.warn('promotions', i, 'Создание по решению героя требует ввода игрока.', code='creation_agency_missing')
                continue
            card = promotion_card(item)
            if cid in s['characters']:
                fatal('конфликт canonical character ID', 'canonical_id_conflict', repairable=True)
            from backend.runtime_v3.npc_identity import initial_character, validate_dates
            try:
                s['characters'][cid] = initial_character(cid, card['name'], item.get('character', {}))
                validate_dates(s, cid)
            except ValueError as exc:
                fatal(str(exc), 'promotion_character_invalid', repairable=True, section='promotions')
            form = item.get('portrait_form')
            if not self.advance_period_id or form == 'human':
                assign_new_portrait(s, cid)
            self.history.state_changes.append(dict(kind='npc_identity_created', entity=cid, turn_id=self.turn_id,
                source='extraction', evidence=item['evidence'], initial_character=deepcopy(s['characters'][cid])))
            if cid in self.minimal_promotion_ids:
                # LTA's bounded promotion policy remains authoritative.
                card['fields'] = deepcopy(item['fields'])
                self.cards.append(card)
                from backend.runtime_v3.personality import initialize_profiles
                initialize_profiles(dict(world_state=s, character_cards=[card]))
            else:
                self.cards.append(identity_card(card))
                self.pending_reviews[cid] = dict(card=card, status='pending_review', revision=0,
                    created_turn=self.turn_id, creation_id=uuid.uuid4().hex, audience_ids=list(self.protected_knowledge_actor_ids),
                    proposals={}, extracted_fields=deepcopy(card['fields']), evidence=item['evidence'])
        scene = raw.final_scene
        lid, present = scene.get('location_id'), scene.get('present_character_ids')
        if lid is not None and (not isinstance(lid,str) or lid not in s['locations']):
            error = StructuralDeltaError('неизвестное конечное место камеры', 'camera_location_invalid',
                                         section='final_scene', field='location_id')
            if not self.scene_sequence: fatal(str(error), error.code, repairable=True)
            preflight_errors.append(error)
        if not isinstance(present,list) or any(not isinstance(cid,str) for cid in present):
            fatal('повреждены участники final_scene', 'camera_invalid', repairable=True)
        reserved = {ch['id'] for p in s['pregnancies'].values() if p['status']!='born' for ch in p['children']}
        if reserved & set(present): self.warn('final_scene',0,'Runtime adds children only after accepted birth.',code='birth_presence_deferred')
        if len(set(present)) != len(present):
            fatal('повторные участники final_scene', 'camera_invalid', repairable=True)
        present = [cid for cid in present if cid not in reserved]
        observed = scene.get('observed_character_ids', [])
        if not isinstance(observed, list) or any(not isinstance(cid, str) for cid in observed) or len(set(observed)) != len(observed) or set(observed) & set(present):
            fatal('повреждены наблюдаемые участники', 'camera_observed_invalid', repairable=True)
        for cid in observed: self.actor(cid, 'final_scene', 0)
        observed = [cid for cid in observed if s['characters'][cid]['life_status'] != 'dead']
        from backend.runtime_v3.life import capabilities
        dead_present = [cid for cid in present if s['characters'].get(cid, {}).get('life_status') == 'dead']
        for cid in dead_present:
            self.warn('final_scene',0,'Мёртвый персонаж не участвует в текущей сцене.',entity=cid)
        present = [cid for cid in present if cid not in dead_present]
        for cid in present: self.actor(cid,'final_scene',0)
        scene['present_character_ids']=present
        from backend.runtime_v3.call_continuity import prepare_scene
        prepare_scene(self, raw)
        lid, present = scene.get('location_id'), scene['present_character_ids']
        camera = deepcopy(s['camera'])
        if camera['mode']=='actor' and camera['controlled_actor_id'] not in present and s['characters'].get(camera['controlled_actor_id'], {}).get('life_status') != 'dead':
            error = StructuralDeltaError('controlled actor отсутствует в final_scene', 'camera_actor_missing',
                                         section='final_scene', field='present_character_ids')
            if not self.scene_sequence: fatal(str(error), error.code, repairable=True)
            preflight_errors.append(error)
        if self.require_elapsed and 'elapsed_minutes' not in scene:
            fatal('Extraction не указал elapsed_minutes.', 'elapsed_minutes_missing', repairable=True, section='final_scene', path='final_scene.elapsed_minutes')
        elapsed = scene.get('elapsed_minutes',0)
        if type(elapsed) is not int or not 0 <= elapsed <= 10080:
            fatal('некорректная длительность хода', 'invalid_time', repairable=True)
        if self.mode == 'background' and elapsed:
            # The enclosing turn/Time Skip already owns the clock. Ignore the
            # proposal before deriving event/history timestamps or StatePatch.
            self.warn('final_scene', 0, 'Длительность фоновой симуляции проигнорирована: время задано Runtime.',
                      'elapsed_minutes', code='background_elapsed_ignored')
            self.warnings[-1].update(proposed_minutes=elapsed, applied_minutes=0)
            elapsed = 0
        if (self.before['meta'].get('clocks') or {}).get('stopped'):
            elapsed = 0
        from backend.runtime_v3.continuity import validate_compression, validate_temporal_boundaries
        if self.scene_version < 10:
            validate_compression(self, scene, elapsed)
        situation = scene.get('situation',camera['situation'])
        if not isinstance(situation,str):
            fatal('некорректное описание камеры', 'camera_invalid', repairable=True)
        remote = []
        claims = scene.get('remote_interactions', [])
        if not isinstance(claims, list):
            fatal('remote_interactions должен быть списком.', 'camera_remote_invalid', repairable=True, section='final_scene', path='final_scene.remote_interactions')
        for index, interaction in enumerate(claims):
            if not isinstance(interaction, dict):
                fatal('Повреждена запись удалённого контакта.', 'camera_remote_invalid', repairable=True, section='final_scene', path=f'final_scene.remote_interactions[{index}]')
            cid = interaction.get('actor_id')
            if not isinstance(cid, str) or cid not in s['characters'] or cid in present + observed or any(r['actor_id'] == cid for r in remote):
                fatal('Неизвестный, повторный или физически доступный remote actor.', 'camera_remote_invalid', repairable=True, section='final_scene', path=f'final_scene.remote_interactions[{index}].actor_id')
            if not capabilities(s,cid)['can_act']:
                self.warn('final_scene',index,'Участник недоступен для взаимодействия.'); continue
            from backend.runtime_v3.models import RemoteInteraction
            record = self.typed(RemoteInteraction, dict(actor_id=cid, channel=interaction.get('channel'),
                                last_active_turn=self.turn_id), 'final_scene', index)
            if record is None:
                fatal('Некорректный канал удалённого контакта.', 'camera_remote_invalid', repairable=True, section='final_scene', path=f'final_scene.remote_interactions[{index}].channel')
            remote.append(record)
        from backend.runtime_v3.remote import active_call, participants
        call = active_call(s, camera['controlled_actor_id'])
        if any(s['meta']['communication'][channel] for channel in ('text_message','voice_call')):
            remote = [dict(actor_id=cid, channel='phone', last_active_turn=self.turn_id)
                      for cid in sorted(participants(call) - set(present) - set(observed))] if call and call['status']=='answered' else []
        camera['remote_interactions'] = remote
        camera.update(location_id=lid,present_character_ids=present,observed_character_ids=observed,situation=situation)
        s['camera'] = camera
        from backend.runtime_v3.space_time import advance
        advance(s, s['meta']['world_time'] + elapsed, origin=self.before)
        s['meta']['turn_id'] = self.turn_id
        if self.scene_version >= 10 and (s['meta'].get('clocks') or s['meta']['world_time']//1440 != self.before['meta']['world_time']//1440):
            from backend.runtime_v3.calendar import update_developmental_stages
            update_developmental_stages(s, self.history.state_changes)
        moves = {}
        episode_origins = {}
        movement_errors, invalid_moves, invalid_route_actors = [], set(), set()
        for i, item in self.records(raw,'movements'):
            try:
                cid = self.actor(item.get('actor_id'),'movements',i)
                if cid != self.protected_actor_id and item.get('player_action_id') is not None:
                    fatal('PlayerAction управляемого персонажа не является действием другого actor.',
                          'movement_agency', repairable=True, section='movements', index=i, entity=cid)
                departure = item.get('assertion') == 'departure'
                if self.consequence_first and 'assertion' not in item:
                    fatal('Movement фиксирует только completed_arrival или departure. Будущее намерение остаётся планом.',
                          'movement_assertion_invalid', repairable=True, section='movements', index=i, field='assertion')
                if 'assertion' in item and item['assertion'] not in ('completed_arrival', 'departure'):
                    fatal('Перемещение требует завершённого прибытия.', 'movement_assertion_invalid', repairable=True,
                          section='movements', index=i, field='assertion', entity=cid)
                target = item.get('to_location_id')
                if (departure and self.scene_version >= 11 and self.advance_period_id
                        and cid not in moves and s['characters'][cid]['location_id'] is None
                        and item.get('from_location_id') is None and type(item.get('order')) is int):
                    # The prior snapshot can predate this visit by months.
                    origins = {e['location_id'] for e in raw.records['events']
                               if e.get('medium') == 'observation' and cid in e.get('participants', [])
                               and type(e.get('order')) is int and e['order'] < item['order']
                               and e.get('location_id') in s['locations']}
                    # A speaker can leave immediately after talking in person
                    # to someone explicitly still at the stated endpoint.
                    # A witness, a call or a later arrival supplies no origin.
                    ending = ((raw.semantic_candidate or {}).get('scene', {}).get('ending') or {})
                    if (ending.get('location_id') == lid and lid in s['locations']
                            and cid not in present and isinstance(ending.get('present_ids'), list)):
                        stationary = set(present).intersection(ending['present_ids'])
                        stationary.difference_update(m.get('actor_id') for m in raw.records['movements']
                                                     if m.get('order',0) >= item['order'])
                        for e in raw.records['events']:
                            if (e.get('interaction_channel') == 'physical' and e.get('actor_id') == cid
                                    and e.get('order') == item['order'] - 1
                                    and stationary.intersection(e.get('target_ids', []))
                                    and e.get('location_id') in (None, lid)):
                                origins.add(lid)
                    if len(origins) == 1:
                        episode_origins[cid] = origins.pop()
                        item = dict(item, from_location_id=episode_origins[cid])
                if departure and (target is not None or not isinstance(item.get('from_location_id'), str)):
                    fatal('Уход без известного назначения требует to_location_id=null и известного from_location_id.',
                          'movement_endpoint_invalid', repairable=True, section='movements', index=i, field='to_location_id', entity=cid)
                if not departure and (not isinstance(target,str) or target not in s['locations']):
                    exit_instruction = ('и используй Movement assertion=departure, to_location_id=null, известный from_location_id. '
                                        if self.preserve_scene_locations else 'и опусти только неподтверждённую запись прибытия. ')
                    fatal('Для фактически завершённого в Narrative прибытия укажи ID установленной локации. '
                          'Названный пункт назначения или будущий план не доказывает прибытие. Если описан только уход, '
                          'сохрани факт ухода, исключи отсутствующего в конце из final_scene.present_character_ids '
                          + exit_instruction + 'Не угадывай ID. Сохрани подтверждённые этапы маршрута.',
                          'movement_endpoint_invalid', repairable=True, section='movements', index=i,
                          field='to_location_id', entity=cid)
                # Authority is checked after accepted Event/Action provenance below;
                # tentative geography is needed by the shared presence validator.
                order = item.get('order')
                if order is not None and (type(order) is not int or order < 0):
                    self.warn('movements',i,'некорректный необязательный order',field='order'); order = None
                moves.setdefault(cid,[]).append((order,target,item['evidence'],item))
            except StructuralDeltaError as exc:
                movement_errors.append(exc)
                invalid_moves.add(i)
                if isinstance(item.get('actor_id'), str):
                    invalid_route_actors.add(item['actor_id'])
        for cid, route in moves.items():
            if cid in invalid_route_actors:
                continue  # Dependent geography is inconclusive, never publish this candidate.
            history_start = len(self.history.movements)
            try:
                if len({r[1] for r in route}) > 1:
                    if any(r[0] is None for r in route) or len({r[0] for r in route}) != len(route):
                        fatal('неоднозначное перемещение','movement_ambiguous',repairable=True,entity=cid)
                    route.sort(key=lambda r:r[0])
                if self.scene_version < 10 and cid in present:
                    if route[-1][1] != lid:
                        fatal('конечное перемещение участника противоречит final_scene',
                              'scene_movement_conflict', repairable=True, entity=cid,
                              scene_location_id=lid, movement_location_id=route[-1][1])
                origin = episode_origins.get(cid, s['characters'][cid]['location_id'])
                for order,target,evidence,item in route:
                    if 'from_location_id' in item and item['from_location_id'] != origin:
                        fatal('Исходное место маршрута противоречит канону.', 'movement_origin_invalid', repairable=True, section='movements', entity=cid)
                    self.history.movements.append(dict(actor_id=cid,from_location_id=origin,to_location_id=target,
                        evidence=evidence,order=order,turn_id=self.turn_id,
                        **({'assertion': item['assertion']} if 'assertion' in item else {}),
                        **{key:item[key] for key in ('player_assertion','player_evidence') if key in item},
                        **({'player_action':player_actions[item['player_action_id']].model_dump()}
                           if isinstance(item.get('player_action_id'),str) and item['player_action_id'] in player_actions else {}),
                        **({'source_event_id':item['source_event_id']} if item.get('source_event_id') else {})))
                    origin = target
                s['characters'][cid]['location_id'] = origin
            except StructuralDeltaError as exc:
                if not self.scene_sequence: raise
                # Do not let a rejected partial route become diagnostic history
                # for other actors/earlier encounters. Independent routes proceed.
                del self.history.movements[history_start:]
                invalid_route_actors.add(cid)
                movement_errors.append(exc)
        scene_errors = []
        for cid in present:
            if cid in invalid_route_actors:
                continue
            origin = s['characters'][cid]['location_id']
            initial_placement = (self.before['meta']['turn_id'] == 0 and self.before['camera']['location_id'] is None
                                 and self.before['characters'].get(cid, {}).get('location_id') is None)
            if origin != lid:
                if (not initial_placement and cid in self.before['characters'] and
                        (self.scene_version < 10 or self.mode == 'background' and cid in self.protected_knowledge_actor_ids)):
                    scene_errors.append(StructuralDeltaError(
                        f'final_scene не подтверждает прибытие {cid} из {origin} в {lid}. '
                        'Если неизменный Narrative действительно описывает приход, добавьте Movement '
                        'с assertion=completed_arrival и правильным actor/endpoint; Event необязателен в consequence-first. '
                        'Порядок нужен для неоднозначного маршрута или встречи; новые локации и самостоятельный приход допустимы. '
                        'Если только Extraction ошиблась составом сцены, исправьте её. Если сама проза изображает '
                        'отсутствующего персонажа без установленного прихода, укажите player_agency.status=violated '
                        'для явного reauthor/abandon. Не выдумывайте прибытие и не скрывайте противоречие удалением Events.',
                        'scene_arrival_unproven', repairable=True, section='final_scene',
                        field='present_character_ids', entity=cid, source_ids=[cid]))
                    # Rejected end composition is not a route, even in diagnostic
                    # scratch state: it must not invalidate earlier encounters.
                    continue
                self.history.movements.append(dict(actor_id=cid,from_location_id=origin,to_location_id=lid,
                    derived_from='final_scene',turn_id=self.turn_id))
            s['characters'][cid]['location_id'] = lid
        # Visibility never establishes departure. Keep the old ordinary producer's
        # membership convention only for recorded pre-v4 jobs, not new turns/LTA.
        absent = set() if self.preserve_scene_locations else set(self.before['camera']['present_character_ids'])
        for cid in absent - set(present) - set(observed):
            if cid not in moves and s['characters'][cid]['location_id'] == lid:
                s['characters'][cid]['location_id'] = None
                self.history.state_changes.append(dict(kind='scene_position', entity=cid, location_id=None, derived_from='final_scene', turn_id=self.turn_id))
        controlled=camera['controlled_actor_id']
        if controlled is not None and 'situation' in scene:
            s['characters'][controlled]['situation']=situation
        self.scene_character_situation=s['characters'].get(controlled,{}).get('situation')
        for i, item in self.records(raw,'facts'):
            fields = {key:item[key] for key in ('id','text','visibility','character_ids','claim','story_secret','secret_subject_ids','secret_keeper_ids','secret_biography_ids','secret_existence') if key in item}
            if 'claim' in fields and fields['claim'] is not None:
                from backend.runtime_v3.models import Claim
                try: fields['claim'] = Claim.model_validate(fields['claim']).model_dump()
                except ValidationError:
                    fields.pop('claim')
                    self.warn('facts', i, 'Некорректная идентичность утверждения.', field='claim', code='optional_schema_invalid')
            if 'claim' not in fields and isinstance(fields.get('id'), str) and fields['id'] in s['facts']:
                fields['claim'] = s['facts'][fields['id']].get('claim')
            if fields.get('id') in s['facts']:
                for key in ('story_secret','secret_subject_ids','secret_keeper_ids','secret_biography_ids','secret_existence','origin_remote_event_id'):
                    fields.setdefault(key, s['facts'][fields['id']][key])
            entry = self.typed(Fact,fields,'facts',i, required_code='fact_invalid' if self.semantic_slice else None)
            if entry:
                for cid in entry['character_ids'] + entry['secret_subject_ids'] + entry['secret_keeper_ids'] + entry['secret_biography_ids']: self.actor(cid,'facts',i)
                previous = s['facts'].get(entry['id'])
                if (self.scene_version >= 11 and self.advance_period_id and previous
                        and not previous['character_ids'] and entry['character_ids']
                        and dict(entry, character_ids=[]) == previous):
                    # A repeated proposition with subject tags is still the
                    # original fact. Tags neither modify it nor add listeners.
                    self.warn('facts', i, 'Сохранены исходные связи повторённого факта.',
                              field='character_ids', code='repeated_fact_subjects')
                    continue
                if previous and entry != previous:
                    fatal('конфликт canonical fact ID','canonical_id_conflict',repairable=True,entity=entry['id'])
                if entry['id'] not in s['facts'] and getattr(self,'remote_origin_id',None):
                    entry['origin_remote_event_id']=self.remote_origin_id
                s['facts'][entry['id']] = entry
        events = {}
        event_indices = {}
        scene_start = self.before['meta']['world_time']
        scene_end = s['meta']['world_time']
        event_errors = list(preflight_errors) + list(scene_errors) + movement_errors
        self.preflight_errors = list(event_errors)
        rejected_events = set()
        for i, item in self.records(raw,'events'):
            error_start = len(event_errors)
            eid = item.get('id')
            action_ref = item.get('player_action_id')
            if isinstance(action_ref, str) and action_ref in getattr(self, 'rejected_player_actions', set()):
                rejected_events.add(eid)
                continue  # Dependent authority is inconclusive, not a second source error.
            if 'minute' in item:
                minute = item['minute']
                if type(minute) is not int or not scene_start <= minute <= scene_end:
                    event_errors.append(StructuralDeltaError(f'Event.minute: укажите абсолютную целую минуту в [{scene_start}, {scene_end}] '
                          'или опустите поле, если точное время неизвестно.',
                          'event_minute_invalid', repairable=True, section='events', index=i,
                          field='minute', entity=eid if isinstance(eid, str) else None))
            if not isinstance(eid,str) or not eid or not isinstance(item.get('text'),str):
                self.warn('events',i,'отсутствует ID или текст'); continue
            lists = {key:item.get(key,[]) for key in ('participants','witnesses','fact_ids')}
            if any(not isinstance(v,list) or any(not isinstance(x,str) for x in v) for v in lists.values()):
                self.warn('events',i,'повреждены ссылки Event'); continue
            unknown = next(((role, n, cid) for role in ('participants', 'witnesses')
                            for n, cid in enumerate(lists[role]) if cid not in s['characters']), None)
            if unknown:
                role, n, cid = unknown
                if self.semantic_slice and item.get('information_source'):
                    fatal('Информационное событие ссылается на неизвестного персонажа.',
                          'information_actor_unknown', repairable=True, section='information_events', entity=cid)
                self.warn('events', i, f'Неизвестный персонаж {cid} в Event {eid}.', entity=eid,
                          code='event_character_unknown')
                self.warnings[-1].update(path=f'events[{i}].{role}[{n}]', source_ids=[eid, cid])
                continue
            if set(lists['fact_ids']) - s['facts'].keys():
                self.warn('events',i,'ссылки на отсутствующие факты отброшены','fact_ids',eid,'event_fact_reference_dropped')
                lists['fact_ids']=[fid for fid in lists['fact_ids'] if fid in s['facts']]
            if eid in events:
                fatal('неоднозначный ID Event этого хода','canonical_id_conflict',repairable=True)
            medium=item.get('medium','action')
            if not isinstance(medium,str) or medium not in INFORMATION_MEDIA | {'action'}:
                self.warn('events',i,'неизвестный канал Event');continue
            event_id = identity('event',self.turn_id,eid,self.narrative,self.event_namespace) if self.event_namespace else identity('event',self.turn_id,eid,self.narrative)
            event = dict(id=event_id,local_id=eid,text=item['text'],
                **lists,medium=medium,evidence=item['evidence'],turn_id=self.turn_id,
                player_observed=self.observed,recorded_minute=scene_end)
            if eid in raw.event_routes:
                route_id = raw.event_routes[eid]
                event['during_event_id'] = identity('event',self.turn_id,route_id,self.narrative,self.event_namespace) if self.event_namespace else identity('event',self.turn_id,route_id,self.narrative)
            if self.semantic_slice and item.get('information_source'):
                event['information_source'] = deepcopy(item['information_source'])
            if self.scene_version >= 11 and raw.semantic_candidate:
                # Preserve the typed result in History. A planned or attempted
                # interaction must not be remembered as a completed one.
                source = raw.event_sources.get(i, {})
                if source.get('section') == 'scene_steps':
                    step = raw.semantic_candidate['scene_steps'][source['index']]
                    if step['kind'] == 'interaction':
                        event['interaction_outcome'] = step['outcome']
                    elif step['kind'] == 'movement':
                        event['movement_assertion'] = step['assertion']
            if item.get('interaction_channel') is not None:
                event['interaction_channel']=item['interaction_channel']
            if 'minute' in item and type(item['minute']) is int and scene_start <= item['minute'] <= scene_end:
                from backend.runtime_v3.calendar import current_time
                event['minute'] = item['minute']
                event['calendar_date'] = current_time(s, item['minute'])['date']
            if type(item.get('order')) is int and item['order'] >= 0:
                event['order'] = item['order']
            if item.get('location_id') is not None: event['location_id']=item['location_id']
            if item.get('author_id') is not None:
                author = item['author_id']
                if isinstance(author, str) and author in lists['participants'] and medium == 'message':
                    event['author_id'] = author
                else:
                    self.warn('events', i, 'Автор должен быть участником сообщения.', 'author_id', eid,
                              'event_author_invalid')
                    self.warnings[-1]['path'] = f'events[{i}].author_id'
            from backend.runtime_v3.player_actions import event_provenance, movement_component
            if self.scene_version < 10:
                item = movement_component(self, raw, item, player_actions, i)
            try:
                if self.scene_version < 10:
                    event_provenance(self, item, event, i, player_actions)
                if self.semantic_slice and item.get('actor_id') is not None and not event.get('player_action'):
                    actor, targets = item['actor_id'], item.get('target_ids', [])
                    if (not isinstance(actor, str) or actor not in event['participants'] or
                            not isinstance(targets, list) or any(not isinstance(t, str) for t in targets) or
                            not set(targets) <= set(event['participants'] + event['witnesses']) or actor in targets):
                        if item.get('information_source') and self.scene_version < 10:
                            fatal('Автор/адресаты NPC-взаимодействия не согласованы с участниками.',
                                'event_contact_invalid', repairable=True, section='events', index=i)
                        self.warn('events', i, 'Снята некорректная вспомогательная аннотация контакта.', code='event_contact_annotation_ignored')
                    else:
                        event.update(actor_id=actor, target_ids=list(targets))
            except StructuralDeltaError as exc:
                event_errors.append(exc)
                rejected_events.add(eid)
                continue
            if len(event_errors) != error_start:
                rejected_events.add(eid)
                continue
            event_indices[eid] = i
            events[eid] = event
            self.history.events.append(event)
        from backend.runtime_v3.narrative_remote import apply_extracted_remote
        remote_history, written_sources = apply_extracted_remote(self, raw, events)
        from backend.runtime_v3.event_presence import situation_supported, validate_event_presence
        from backend.runtime_v3.event_presence import validate_movement_sources
        try:
            if self.scene_version < 10:
                validate_movement_sources(self, raw, events, rejected_events, invalid_moves)
        except StructuralDeltaError as exc:
            event_errors.append(exc)
        situation_actors = {}
        for eid, event in list(events.items()):
            if invalid_route_actors & set(event['participants'] + event['witnesses']):
                rejected_events.add(eid)
                del events[eid]
                continue  # Provenance was checked; presence depends on the rejected route.
            try:
                situation_actors[eid] = set(event['participants'] + event['witnesses']) if self.scene_version >= 10 else validate_event_presence(self, event, event_indices[eid], written_sources.get(eid))
            except StructuralDeltaError as exc:
                event_errors.append(exc)
                rejected_events.add(eid)
                del events[eid]
        from backend.runtime_v3.player_actions import validate_completions
        # Rejected sources cannot prove completion or produce missing-coverage
        # cascades. Actions with independent sources remain checkable.
        rejected_actions = {row.get('player_action_id') if isinstance(row.get('player_action_id'), str) else None
                            for row in raw.records['events']
                            if isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'] in rejected_events
                            and (row.get('player_action_id') is not None
                                 or row.get('player_assertion') == 'completed_interaction'
                                 or self.protected_actor_id and row.get('actor_id') == self.protected_actor_id)}
        if None in rejected_actions:
            # A missing source→action reference cannot yet be assigned to one
            # action. Coverage is inconclusive until that source is repaired.
            rejected_actions.update(player_actions)
        try:
            if self.scene_version < 10:
                validate_completions(self, player_actions,
                                 {eid: event for eid, event in events.items()
                                  if event.get('player_action', {}).get('id') not in rejected_actions},
                                 event_indices, written_sources, rejected_actions=rejected_actions)
        except StructuralDeltaError as exc:
            event_errors.append(exc)
        for i, item in self.records(raw, 'movements'):
            source = item.get('source_event_id')
            if item.get('actor_id') != self.protected_actor_id or isinstance(source, str) and source in rejected_events:
                continue
            initial_placement = (self.before['meta']['turn_id'] == 0 and self.before['camera']['location_id'] is None
                                 and self.before['characters'][self.protected_actor_id]['location_id'] is None)
            if self.scene_version < 10 and not initial_placement and not self.movement_authorized(item, events, player_actions):
                event_errors.append(StructuralDeltaError(
                    'Перемещение требует explicit_choice с цитатой ввода, involuntary с принятым источником '
                    'или проверенного player_action_id (напрямую либо через принятый source_event_id). '
                    'Противоречащие собственные поля Movement не наследуются.',
                    'movement_agency', repairable=True, section='movements', index=i,
                    entity=self.protected_actor_id, source_ids=[item.get('source_event_id')]))
        from backend.runtime_v3.knowledge import apply_knowledge
        from backend.runtime_v3.reproduction import validate_birth_knowledge
        unvalidated_facts = set()
        try:
            validate_birth_knowledge(self, raw, events, rejected_event_ids=rejected_events)
        except StructuralDeltaError as exc:
            event_errors.append(exc)
            # Birth disclosure is a prerequisite only for its protected facts.
            # Diagnose unrelated acquisitions without applying dependent claims.
            unvalidated_facts = exc.unvalidated_fact_ids
        try:
            apply_knowledge(self, raw, events, rejected_event_ids=rejected_events,
                            unvalidated_fact_ids=unvalidated_facts)
        except StructuralDeltaError as exc:
            event_errors.append(exc)
        if (event_errors and all(e.code == 'camera_invalid' and e.path.get('field') == 'observer_location_id' for e in event_errors)
                and raw.semantic_candidate and self.before['camera']['mode']=='actor'
                and raw.semantic_candidate['scene'].get('observer_location_id') == lid):
            # The complete independently validated route already establishes this
            # place. A legacy observer annotation adds no authority or outcome.
            self.warn('scene', 0, 'Избыточная observer-аннотация не меняет принятую географию.',
                      field='observer_location_id', code='camera_annotation_ignored')
            event_errors = []
            self.preflight_errors = []
        if event_errors:
            self.raise_independent_errors(raw, events, rejected_events, elapsed, event_errors)
        from backend.runtime_v3.secrets import apply_disclosures
        apply_disclosures(self, raw)
        from backend.runtime_v3.remote import deliver_due
        # Life changes are committed at this turn's boundary. Earlier postal
        # deadlines must observe the earlier life state, not a later death.
        deliver_due(s, remote_history, before=s['meta']['world_time'])
        # A completed hang-up belongs to its initiator. Apply it while the call
        # is open, before end-of-turn Life changes can require a system closure.
        from backend.runtime_v3.call_continuity import apply_lifecycle
        apply_lifecycle(self, raw, remote_history)
        from backend.runtime_v3.life import apply_life
        apply_life(self,raw)
        from backend.runtime_v3.space_time import apply_clock_changes
        apply_clock_changes(self,raw)
        from backend.runtime_v3.initiative import validate_actions
        validate_actions(self, raw, events)
        from backend.runtime_v3.residence import apply_residence, close_deceased_phases
        apply_residence(self,raw)
        if self.scene_version >= 11:
            close_deceased_phases(self,raw)
        for i, item in self.records(raw,'character_changes',evidence=False):
            cid = self.actor(item.get('id'),'character_changes',i)
            actor = s['characters'][cid]
            for protected in ('personality','values','fields','appearance','portraits','procedural_portrait','portrait_mode'):
                if protected in item:
                    self.warn('character_changes',i,'Личность изменяется только частичной evidence-bound дельтой.',protected,cid,'personality_full_replace_rejected')
            if actor['life_status'] == 'dead':
                self.warn('character_changes',i,'Мёртвый персонаж не получает обычные изменения состояния.',entity=cid); continue
            if 'birth_date' in item:
                from backend.runtime_v3.calendar import date_parts, profile_of, current_time
                try:
                    birth = item['birth_date']
                    date_parts(birth, profile_of(s))
                    if not self.supported(item):
                        raise ValueError('birth date must be explicitly stated in evidence')
                    from backend.runtime_v3.birth_identity import establish_birth_date
                    correction = (self.scene_version >= 11 and actor.get('birth_date') is not None
                                  and item.get('corrects_birth_date') == actor['birth_date']
                                  and actor.get('birth_date_provenance', {}).get('source') == 'extraction')
                    establish_birth_date(self, cid, birth, item['evidence'], correct_initial=correction)
                except (ValueError,TypeError):
                    self.warn('character_changes',i,'дата рождения не подтверждена или некорректна','birth_date',cid)
            if actor['developmental_stage']=='infant':
                for field in ('goals','intentions','obligations'):
                    if field in item or field+'_updates' in item:
                        self.warn('character_changes',i,'Infant motivation requires later development.',entity=cid,code='infant_motivation_invalid')
                        item.pop(field,None); item.pop(field+'_updates',None)
            for key in ('situation','physical_state','emotion','goals','intentions','obligations'):
                if key not in item: continue
                value = item[key]
                valid_type = isinstance(value,str) if key in ('situation','physical_state','emotion') else isinstance(value,list) and all(isinstance(v,str) for v in value)
                if not valid_type:
                    self.warn('character_changes',i,'неправильный тип поля',key,cid); continue
                if key == 'situation' and self.mode == 'background' and cid == self.protected_actor_id and value != actor[key]:
                    fatal('Фон меняет ситуацию управляемого персонажа.', 'background_agency_invalid', repairable=True,
                          section='character_changes', index=i, field=key, entity=cid)
                if key == 'situation' and self.scene_version < 10 and not situation_supported(self, item, situation_actors):
                    self.warn('character_changes', i, 'Ситуация не подтверждена сценой, перемещением или принятым Event.',
                              key, cid, 'situation_source_unconfirmed')
                    continue
                if cid == self.protected_actor_id and key in PLAYER_FIELDS:
                    if self.mode == 'background':
                        self.warn('character_changes',i,'Фон не меняет EXTERNAL мотивацию.',key,cid,'controlled_actor_unsupported'); continue
                    evidence = item.get('player_evidence')
                    proof=evidence.get(key) if isinstance(evidence,dict) else None
                    if proof is None and isinstance(item.get('evidence'),str):
                        proof=item['evidence'] if key=='emotion' else [item['evidence']]
                    if self.scene_version >= 11 and key != 'emotion':
                        from backend.runtime_v3.lifecycle import player_list_change
                        value = player_list_change(key, actor[key], value, self.player_input, proof,
                                                   infer_source=not evidence or key not in evidence)
                        supported = value is not None
                    else:
                        supported = supported_player_field(key,value,active_texts(actor[key]) if key != 'emotion' else actor[key],self.player_input,proof,emotion_assertion=item.get('emotion_assertion'))
                    if not supported:
                        self.warn('character_changes',i,'состояние controlled actor не задано игроком',key,cid,'controlled_actor_unsupported'); continue
                elif not self.supported(item):
                    self.warn('character_changes',i,'нет подтверждённого источника',key,cid,'evidence_unsupported'); continue
                if key in ('goals','intentions','obligations'):
                    # Legacy NPC lists are additions only. A validated explicit
                    # player declaration retains its replacement semantics.
                    prior = deepcopy(actor[key])
                    texts = value if cid == self.protected_actor_id else list(dict.fromkeys([r['text'] for r in actor[key] if r['status']=='active']+value))
                    actor[key] = replace_active(actor[key], texts, cid, key, self.turn_id-1)
                    from backend.runtime_v3.lifecycle import record_change
                    for row in actor[key]:
                        old=next((r for r in prior if r['id']==row['id']),None)
                        if row != old:
                            row['evidence']=item.get('evidence','')
                            record_change(self,cid,key,old,row)
                else:
                    actor[key] = deepcopy(value)
                if key == 'emotion' and cid == camera['controlled_actor_id']: actor['emotion_source_sequence'] = self.turn_id-1
            apply_changes(self, item, cid, i, events)
        from backend.runtime_v3.relationships import apply_relationships
        apply_relationships(self, raw, events)
        for i, item in self.records(raw, 'thread_changes'):
            if not isinstance(item.get('id'), str) or not item['id']:
                self.warn('thread_changes', i, 'отсутствует ID'); continue
            fields = deepcopy(s['threads'].get(item.get('id'), {}))
            fields.update({key:item[key] for key in Thread.model_fields if key in item and key not in ('source_event_id', 'discovered_by')})
            entry = self.typed(Thread, fields, 'thread_changes', i)
            if entry:
                for cid in entry['character_ids']: self.actor(cid, 'thread_changes', i)
                source = events.get(item.get('source_event_id'), {})
                if entry['id'] not in self.before['threads']:
                    entry['source_event_id'] = source.get('id')
                    entry['discovered_by'] = []
                if entry['discovered_by'] is not None and source:
                    from backend.runtime_v3.secrets import visible_fact_ids
                    for witness in source.get('witnesses', []):
                        if self.scene_version >= 11 and 'perceived_by' in item and witness not in item['perceived_by']:
                            continue
                        if (not self.observed or self.mode == 'background') and witness in self.protected_knowledge_actor_ids:
                            continue
                        view = dict(s, camera=dict(s['camera'], controlled_actor_id=witness))
                        if set(source.get('fact_ids', [])) <= visible_fact_ids(view):
                            entry['discovered_by'] = sorted(set(entry['discovered_by']) | {witness})
                            self.history.state_changes.append(dict(kind='thread_witness', thread_id=entry['id'],
                                actor_id=witness, source_event_id=source['id']))
                s['threads'][entry['id']] = entry
        from backend.runtime_v3.reproduction import apply_reproduction
        apply_reproduction(self, raw, events)
        from backend.runtime_v3.appearance import apply_appearance
        apply_appearance(self, raw, events)
        from backend.runtime_v3.possessions import apply_possessions
        apply_possessions(self, raw, events)
        from backend.runtime_v3.commitments import apply_commitments
        apply_commitments(self, raw)
        from backend.runtime_v3.commitments import invalidate_dead_commitments
        invalidate_dead_commitments(self,{cid for cid,c in s['characters'].items() if c['life_status']=='dead'})
        from backend.runtime_v3.personality import apply_personality
        apply_personality(self, raw, events)
        from backend.runtime_v3.values import apply_values
        apply_values(self, raw, events)
        from backend.runtime_v3.lifecycle import queue_invalidations
        queue_invalidations(self)
        from backend.runtime_v3.protagonist import reconcile
        reconcile(s)
        from backend.runtime_v3.pacing import validate_developments, validate_threads, validate_resolved_consequences
        if self.scene_version < 10:
            validate_resolved_consequences(self, raw)
        if self.scene_version < 10:
            validate_threads(self, raw)
        accepted = validate_developments(self, raw)
        if accepted:
            s['meta']['pacing_recent'] = (s['meta']['pacing_recent'] + accepted)[-12:]
            self.history.state_changes.append(dict(kind='narrative_developments',accepted=accepted,turn_id=self.turn_id))
        from backend.runtime_v3.continuity import apply as apply_continuity, turn_signal, filter_choices
        apply_continuity(self, raw, events)
        validate_temporal_boundaries(self, elapsed)
        if self.require_due_birth_assessment:
            validate_due_birth_assessments(self, raw, require=True)
        from backend.runtime_v3.remote import advance as advance_remote
        for section, values in remote_history.to_dict().items():
            getattr(self.history, section).extend(values)
        from backend.runtime_v3.group_planning import resolve_responses
        resolve_responses(self, raw)
        from backend.runtime_v3.smartphone import narrative_publications, publication_patch
        try:
            narrative_publications(self,raw.records.get('publications',[]))
        except ValueError as exc:
            fatal(str(exc),'social_publication_invalid',repairable=True,section='publications')
        advance_remote(s, self.history)
        from backend.runtime_v3.call_continuity import project_physical
        project_physical(self, raw)
        from backend.runtime_v3.player_actions import validate_targets
        if self.scene_version < 10:
            validate_targets(self, player_actions)
        upserts = {section:{key:deepcopy(value) for key,value in s[section].items() if value != self.before[section].get(key)}
            for section in ('characters','locations','facts','knowledge','relationships','threads','scheduled_events','objective_relations','conditions','residences','roles','organizations','reproductive_events','pregnancies','naming_decisions','possessions','contacts','conversations','remote_events')}
        social_delta = publication_patch(self.before['smartphone'],s['smartphone'])
        if social_delta:
            upserts['smartphone'] = social_delta
        digest = sha256(json.dumps(self.before,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        patch = StatePatch(digest,deepcopy(s['meta']),deepcopy(s['camera']),upserts)
        state = patch.apply(self.before)
        self.history.state_changes.append(dict(turn_id=self.turn_id,upserts=deepcopy(upserts),
            before_scheduled_events={eid:deepcopy(self.before['scheduled_events'].get(eid)) for eid in upserts['scheduled_events']},
            before_characters={cid:deepcopy(self.before['characters'].get(cid)) for cid in upserts['characters']},player_observed=self.observed))
        record_id=identity('record',self.turn_id,self.narrative,self.observed, *([self.advance_period_id] if self.advance_period_id else []))
        for event in self.history.events:
            event.update(source_record_id=record_id,source_sequence=self.turn_id-1)
        for change in self.history.state_changes:
            if change.get('id'):
                change['source_record_id'] = record_id
        self.history.turns.append(dict(id=record_id,turn_id=self.turn_id,sequence=self.turn_id-1,
            narrative=self.narrative,player_input=self.player_input,
            continuity=turn_signal(self), camera_before=deepcopy(self.before['camera']),camera=deepcopy(state['camera']),
            game_time_before=self.before['meta']['world_time'],world_time=state['meta']['world_time'],
            player_observed=self.observed))
        if getattr(self,'physical_reconciliation',None):
            self.history.turns[-1]['physical_reconciliation']=self.physical_reconciliation
        from backend.runtime_v3.remote import active_call
        source_call=active_call(self.before,self.protected_actor_id)
        if source_call and self.before['meta']['interaction_focus']=='call':
            self.history.turns[-1].update(call_id=source_call['id'],controlled_actor_id=self.protected_actor_id)
        choices = raw.choices if self.mode != 'background' and camera['mode'] == 'actor' and controlled and capabilities(state,controlled)['can_act'] else []
        if any(s['meta']['communication'][channel] for channel in ('text_message','voice_call')):
            choices = [c for c in choices if c.get('device_control') is None]
        choices = filter_choices(self, choices)
        if any(s['meta']['communication'][channel] for channel in ('text_message','voice_call')):
            choices = [dict(c, interaction_channel=c.get('interaction_channel',self.before['meta']['interaction_focus'])) for c in choices]
            if self.before['meta']['interaction_focus']=='call' and not any(e.get('physical_text') for e in self.history.events):
                choices = [c for c in choices if c['interaction_channel']!='physical']
        for movement in self.history.movements:
            if movement.get('source_event_id') in events:
                movement['source_event_id'] = events[movement['source_event_id']]['id']
        return ResolvedTurn(state,patch,self.history.to_dict(),self.warnings,choices,self.cards,self.pending_reviews)
