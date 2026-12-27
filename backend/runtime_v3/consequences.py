"""Apply independent Extraction proposals with one final StatePatch against the original snapshot."""
from collections import Counter, defaultdict
from copy import deepcopy

from backend.runtime_v3.scene_steps import compile_scene, decode, state_input_schema
from backend.runtime_v3.models import Fact, identity
from backend.runtime_v3.structured_payload import consequence_payload
from backend.runtime_v3.raw import SECTIONS
from backend.services.world_delta_errors import StructuralDeltaError


def identifiers(value, key=''):
    if isinstance(value, dict):
        for name, item in value.items():
            yield from identifiers(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from identifiers(item, key)
    elif isinstance(value, str) and (key in ('id','endpoint','perceived_by','witnesses','supersedes')
                                      or key.endswith(('_id','_ids'))):
        yield key, value


def bind_repeated_reports(proposal, before, warnings):
    """A relay can echo the original inline fact alongside a fresh local ID."""
    earlier = []
    counts = Counter(v for _, v in identifiers(proposal))
    for index, step in enumerate(proposal['scene_steps']):
        if not isinstance(step, dict) or step.get('kind') != 'information' or not isinstance(step.get('claims'), list):
            continue
        for claim in step['claims']:
            if not isinstance(claim, dict) or not isinstance(claim.get('fact'), dict):
                continue
            fact, local = claim['fact'], claim.get('fact_id')
            if local is None and 'id' not in fact:
                earlier.append(fact)
            elif (isinstance(local, str) and local and counts[local] == 1 and local not in before['facts']
                  and 'id' not in fact and earlier.count(fact) == 1):
                # The inline compiler owns the persistent ID and records
                # distinct events, recipients and certainty for each hop.
                earlier[earlier.index(fact)]['id'] = local
                del claim['fact']
                warnings.append(dict(section='scene_steps', index=index, code='repeated_report_bound',
                                     action='use_exact_inline_fact'))


def separate_extended_reports(proposal, before, turn_id, namespace, warnings):
    """Keep an explicitly reported extension separate from the immutable original."""
    facts = proposal.get('facts')
    if not isinstance(facts, list) or not facts:
        return
    references = Counter(v for _, v in identifiers(proposal))
    testimony = defaultdict(list)
    for step in proposal['scene_steps']:
        if not isinstance(step, dict) or step.get('kind') != 'information' or not isinstance(step.get('claims'), list):
            continue
        for claim in step['claims']:
            if (isinstance(claim, dict) and isinstance(claim.get('fact_id'), str)
                    and 'fact' not in claim and not claim.get('expected_revisions') and claim.get('perceived_by')):
                testimony[claim['fact_id']].append(claim)
    for index, row in enumerate(facts):
        if not isinstance(row, dict) or not isinstance(row.get('id'), str):
            continue
        fid, text = row['id'], row.get('text')
        old, links = before['facts'].get(fid), testimony.get(fid, [])
        if not old or references[fid] != 1 + len(links) or not isinstance(text, str):
            continue
        # A standalone private addendum remains private. Prior recipients of
        # the original do not automatically learn the added information.
        private = old['visibility'] == row.get('visibility') == 'secret'
        if not links and not private:
            continue
        if (not old['text'] or not text.startswith(old['text']) or not text[len(old['text']):].strip()
                or old != Fact(id=fid, text=old['text'], visibility=old['visibility'],
                               character_ids=old['character_ids']).model_dump()
                or any(old.get(k) != v for k, v in row.items() if k not in ('text', 'evidence'))):
            continue
        new_id = identity('reported-fact', namespace, turn_id, fid, text)
        if new_id in before['facts'] or new_id in references:
            continue
        facts[index] = dict(row, id=new_id, character_ids=old['character_ids'])
        for claim in links:
            claim['fact_id'] = new_id
        warnings.append(dict(section='facts', index=index, code='extended_report_new_id',
                             action='preserve_original', entity=fid, new_id=new_id))


def components(proposal, before):
    """Union declarations with their local consumers, regardless of submission order."""
    units = []
    for section, value in proposal.items():
        if section == 'scene' and isinstance(value, dict):
            units.extend((section, key, item) for key, item in value.items())
        elif isinstance(value, list):
            units.extend((section, i, item) for i, item in enumerate(value))
        else:
            units.append((section, None, value))
    # Menu annotations consume committed facts. A bad annotation cannot
    # invalidate its source. Evaluate them after all world changes.
    choices = [unit for unit in units if unit[0] == 'choices']
    units = [unit for unit in units if unit[0] != 'choices']
    parents = list(range(len(units)))

    def root(i):
        while i != parents[i]:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    # Updating an existing actor/fact does not redeclare its identity. Other
    # records can already refer to it even if the proposed update is invalid.
    existing_ids = {identifier for section in before.values() if isinstance(section, dict)
                    for identifier, entry in section.items() if isinstance(entry, dict)}
    declarations = defaultdict(list)
    for i, (_, _, item) in enumerate(units):
        for key, value in identifiers(item):
            if key == 'id' and value not in existing_ids:
                declarations[value].append(i)
    for i, (section, field, item) in enumerate(units):
        for _, value in identifiers(item, field if section == 'scene' else ''):
            for owner in declarations.get(value, ()):
                parents[root(i)] = root(owner)
    groups = defaultdict(list)
    for i, unit in enumerate(units):
        groups[root(i)].append(unit)
    yield from groups.values()
    for choice in choices:
        yield [choice]


def scene_with_authored_ending(proposal, authored, before):
    extracted = proposal.get('scene', {})
    scene = {**extracted, **authored} if isinstance(extracted, dict) else dict(authored)
    ending = scene.get('ending')
    second = extracted.get('ending') if isinstance(extracted, dict) else None
    if not isinstance(ending, dict) or not isinstance(second, dict):
        return scene
    location = ending.get('location_id')
    cast, extracted_cast = ending.get('present_ids'), second.get('present_ids')
    if (not isinstance(location, str) or second.get('location_id') != location
            or not isinstance(cast, list) or not isinstance(extracted_cast, list) or len(extracted_cast)>64):
        return scene
    # Extraction can name a host omitted from the author's cast. Enrich the cast
    # only at the same endpoint, without relocating anyone on a disagreement.
    steps = proposal.get('scene_steps', [])
    moving = set()
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict) and step.get('kind') == 'movement' and isinstance(step.get('actor_ids'), list):
                moving.update(cid for cid in step['actor_ids'] if isinstance(cid, str))
    present = list(cast)
    for cid in extracted_cast:
        if len(present) >= 64:
            break
        if isinstance(cid, str) and cid not in present and cid not in moving and before['characters'].get(cid, {}).get('location_id') == location:
            present.append(cid)
    scene['ending'] = {**ending, 'present_ids': present}
    return scene


def omit_failed_perceptions(raw, error):
    """Keep an utterance intact when only individual Knowledge writes failed."""
    failures = defaultdict(dict)
    for row in error.diagnostics('validation'):
        if (row.get('section') != 'scene_steps' or 'recipient_id' not in row
                or row['code'] not in ('knowledge_revision_conflict','knowledge_perception_unavailable',
                                       'knowledge_actor_protected','knowledge_path_invalid')):
            continue
        failures[row['index'],row['claim_index']][row['recipient_id']] = row['code']
    if not failures:
        return None, []
    candidate = deepcopy(raw.semantic_candidate)
    warnings = []
    for (index, j), rejected in failures.items():
        claim = candidate['scene_steps'][index]['claims'][j]
        kept = [cid for cid in claim['perceived_by'] if cid not in rejected]
        if not kept:
            continue  # Whole-claim rejection belongs to the normal partitioner.
        claim['perceived_by'] = kept
        for cid, code in rejected.items():
            claim.get('expected_revisions', {}).pop(cid, None)
            warnings.append(dict(section='scene_steps', index=index, claim_index=j,
                                 recipient_id=cid, code=code, action='omit_invalid_recipients'))
    return candidate, warnings


def bind_birth_observations(proposal, before, warnings):
    """Some replies give disclosures alongside the birth, keyed by child."""
    births = proposal.get('births')
    if not isinstance(births, list) or not births:
        return
    separate = proposal.get('sex_observations', [])
    if not isinstance(separate, list):
        separate = []
    else:
        proposal.pop('sex_observations', None)
    remaining = list(separate)
    for birth in births:
        if not isinstance(birth, dict) or not isinstance(birth.get('pregnancy_id'), str):
            continue
        process = before.get('pregnancies', {}).get(birth['pregnancy_id'])
        if not process:
            continue
        children = [c['id'] for c in process['children']]
        attached = [o for o in remaining if isinstance(o,dict) and o.get('child_id') in children]
        remaining = [o for o in remaining if o not in attached]
        rows = birth.get('sex_observations', [])
        if not isinstance(rows, list):
            warnings.append(dict(section='births', code='birth_disclosure_invalid', action='omit_disclosure'))
            rows = []
        if not rows and not attached:
            birth.pop('sex_observations', None)
            continue
        from backend.runtime_v3.reproduction import BirthSexObservation
        birth['sex_observations'] = []
        for row in [*rows, *attached]:
            if isinstance(row, dict) and 'sex' in row:
                row = dict(row)
                sex = row.pop('sex')
                row.setdefault('narrative_sex', sex)
                row.setdefault('event_sex', sex)
                row.setdefault('basis', 'observation')
            try:
                observation = BirthSexObservation.model_validate(row).model_dump()
            except ValueError:
                warnings.append(dict(section='births', code='birth_disclosure_invalid', action='omit_disclosure'))
                continue
            if observation not in birth['sex_observations']:
                birth['sex_observations'].append(observation)
    if remaining:
        warnings.append(dict(section='births', code='birth_disclosure_unbound', action='omit_disclosure'))


def resolve_consequences(payload, before, narrative, turn_id, suggestions, resolve, *, version=10, namespace=None, authored_scene=None, birth_causes=None, planned_skip=None):
    def evaluate(candidate, *, clock_steps=None):
        def compile_proposal(value):
            return compile_scene(value, before, narrative, turn_id, namespace=namespace, version=version,
                                 suggestions=suggestions, clock_steps=clock_steps, planned_skip=planned_skip)
        raw = compile_proposal(candidate)
        try:
            return raw, resolve(raw)
        except StructuralDeltaError as exc:
            if version < 11:
                raise
            reduced, warnings = omit_failed_perceptions(raw, exc)
            if not warnings:
                raise
            # One local recompilation rebuilds all witness, event and fact links
            # from the same before snapshot. Never patch a partially applied state.
            retry = compile_proposal(reduced)
            retry.warnings.extend(w for w in raw.warnings if w not in retry.warnings)
            retry.warnings.extend(warnings)
            return retry, resolve(retry)

    try:
        proposal, normalization, decoding_warnings = consequence_payload(payload, (*SECTIONS,'scene_steps','choices'))
    except (TypeError, ValueError):
        proposal, normalization = {}, None
        decoding_warnings = [dict(section='extraction', code='raw_root_invalid', action='preserve_scene')]
    extracted_scene = proposal.get('scene', {})
    if authored_scene and isinstance(extracted_scene, dict):
        conflicts = [k for k in authored_scene.keys() & extracted_scene.keys() if authored_scene[k] != extracted_scene[k]]
        if conflicts:
            decoding_warnings.append(dict(section='scene', code='scene_sources_disagree', fields=sorted(conflicts),
                                          action='use_extraction' if version >= 11 else 'use_recorded_narrative'))
    if version >= 11 and authored_scene:
        if not any(w['code'] == 'scene_sources_disagree' for w in decoding_warnings):
            decoding_warnings.append(dict(section='scene', code='unrequested_narrative_ending', action='use_extraction'))
        authored_scene = None
    if authored_scene:
        proposal['scene'] = scene_with_authored_ending(proposal, authored_scene, before)
    if not suggestions and 'choices' in proposal:
        # No author-provided menu exists to annotate. Ignore unsolicited
        # indexes, including malformed ones, before grouping consequences.
        proposal = {k:v for k,v in proposal.items() if k != 'choices'}
    if version >= 11 and not isinstance(proposal.get('scene', {}), dict):
        # A malformed header must not postpone ID assignment until after
        # rejected steps have been removed from the sequence.
        proposal = {**proposal, 'scene': {}}
        decoding_warnings.append(dict(section='scene', code='raw_root_invalid', action='skip_section'))
    # Stabilize server-owned step IDs before isolating any rejected records.
    valid_shape = isinstance(proposal.get('scene_steps', []), list) and isinstance(proposal.get('scene', {}), dict)
    if valid_shape:
        proposal = decode(proposal, version=version)
        if version >= 11:
            bind_birth_observations(proposal, before, decoding_warnings)
            bind_repeated_reports(proposal, before, decoding_warnings)
            separate_extended_reports(proposal, before, turn_id, namespace, decoding_warnings)
        if version >= 11 and planned_skip:
            from backend.runtime_v3.time_skip import anchor_manual_endpoint
            if anchor_manual_endpoint(before, planned_skip, proposal['scene']):
                decoding_warnings.append(dict(section='scene',code='skip_target_relative_clock',
                                              action='use_matching_target_date'))
        # LTA may receive its own due-process ID where a scene-local event ID
        # would normally go. Bind before partitioning so unrelated failures
        # cannot separate a birth from its occurrence.
        if birth_causes and isinstance(proposal.get('births'), list):
            for birth in proposal['births']:
                cause = birth.get('source_event_id') if isinstance(birth, dict) else None
                if not isinstance(cause, str) or cause not in birth_causes or birth_causes[cause] != birth.get('pregnancy_id'):
                    continue
                steps = [step['id'] for step in proposal['scene_steps']
                         if isinstance(step, dict) and step.get('kind') == 'occurrence'
                         and isinstance(step.get('advance_candidate_ids'), list) and cause in step['advance_candidate_ids']]
                if len(steps) == 1:
                    birth['source_event_id'] = steps[0]
                else:
                    # The compact birth operation already identifies this pregnancy.
                    del birth['source_event_id']
    try:
        raw, result = evaluate(proposal)
    except StructuralDeltaError:
        accepted = {}
        raw, result = evaluate(accepted)
        warnings = []
        limits = state_input_schema(version, before)['properties']
        # A broken envelope must not turn an over-budget array into thousands
        # of independent resolver runs or circumvent the section limit.
        bounded = {}
        for section, value in proposal.items():
            if isinstance(value,list) and len(value) > limits.get(section,{}).get('maxItems',128):
                warnings.append(dict(section=section,code='section_budget_exceeded',action='skip_section'))
            else:
                bounded[section] = value

        def include(group):
            candidate = deepcopy(accepted)
            for section, key, item in group:
                if key is None:
                    candidate[section] = item
                else:
                    candidate.setdefault(section, {})[key] = item
            ordered = {section: [rows[k] for k in sorted(rows)]
                       if isinstance(proposal[section], list) else rows for section, rows in candidate.items()}
            # A prefix cannot establish both ends of a relative clock. Keep
            # the submitted time axis while resolving each independent group.
            clock_steps = bounded.get('scene_steps') if version >= 11 else None
            return candidate, *evaluate(ordered, clock_steps=clock_steps)

        for group in components(bounded, before):
            try:
                accepted, raw, result = include(group)
            except StructuralDeltaError as exc:
                # The optional Narrative ending can refer to an ID that neither
                # source declared. Retain a valid endpoint supplied by Extraction.
                fallback = [(s,k,extracted_scene[k]) if s=='scene' and k in (authored_scene or {})
                            and isinstance(extracted_scene,dict) and k in extracted_scene else (s,k,v)
                            for s,k,v in group]
                if fallback != group:
                    try:
                        accepted, raw, result = include(fallback)
                    except StructuralDeltaError:
                        pass
                    else:
                        warnings.append(dict(section='scene',code=exc.code,action='used_extracted_scene'))
                        continue
                if version >= 11 and exc.code in ('possession_invalid','possession_rejected'):
                    # Custody can depend on a conversation, but what people
                    # heard does not depend on registering a notebook or key.
                    reports = {v['id'] for s,k,v in group if s == 'scene_steps' and isinstance(v, dict)
                               and v.get('kind') == 'information' and isinstance(v.get('id'), str)}
                    linked = [(s,k,v) for s,k,v in group if s == 'possession_deltas' and isinstance(v,dict)
                              and isinstance(v.get('source_event_id'), str) and v['source_event_id'] in reports]
                    if linked:
                        try:
                            accepted, raw, result = include([row for row in group if row not in linked])
                        except StructuralDeltaError:
                            pass
                        else:
                            warnings.extend(dict(section=s,index=k,code=exc.code,action='drop_record',
                                                 reason=str(exc)) for s,k,_ in linked)
                            continue
                # Perceptions in a single utterance may have different recipients.
                # Keep independently resolvable claims together in the same event.
                information = [(s,k,v) for s,k,v in group if s=='scene_steps' and isinstance(v,dict)
                               and v.get('kind')=='information' and isinstance(v.get('claims'),list)
                               and 1 < len(v['claims']) <= 16]
                if len(information)==1 and (len(group)==1 or version>=11):
                    section, key, step = information[0]
                    claims = []
                    for i, claim in enumerate(step['claims']):
                        # Revalidate the entire dependency group for every
                        # retained subset, including explicit event references.
                        trial = [(s,k,dict(step,claims=[*claims,claim]) if s==section and k==key else v)
                                 for s,k,v in group]
                        try:
                            accepted, raw, result = include(trial)
                        except StructuralDeltaError as invalid:
                            warnings.append(dict(section=section,index=key,claim_index=i,code=invalid.code,action='skip_claim'))
                        else:
                            claims.append(claim)
                    if claims or len(group)==1:
                        continue
                warning = dict(section=group[0][0], code=exc.code, action='skip_group',
                               records=[dict(section=s, key=k) for s,k,_ in group])
                if version >= 11:
                    warning['reason'] = str(exc)
                warnings.append(warning)
        result.warnings.extend(warnings)
    result.warnings.extend(decoding_warnings)
    if normalization:
        result.warnings.append(dict(section='extraction',code='structured_payload_normalized',action=normalization))
    return raw, result
