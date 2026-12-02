"""Read projections of the one canonical history, including conservative legacy routing."""
import json
import re


def route(snapshot, kind, config=None):
    state = snapshot.get('world_state', {})
    camera = state.get('camera', {})
    actor = camera.get('controlled_actor_id')
    base = dict(surface='physical', actor_id=actor, call_id=None)
    if kind == 'smartphone':
        cmd = (config or {}).get('smartphone',{})
        return dict(base,surface='phone',app=cmd.get('app'),action=cmd.get('action'),target=cmd.get('target'))
    if kind == 'communication':
        source = state.get('remote_events', {}).get((config or {}).get('communication', {}).get('source_event_id'), {})
        return dict(base, surface='phone', **(dict(app=config['smartphone']['app'],action=config['smartphone']['action']) if (config or {}).get('smartphone') else {}), conversation_id=source.get('conversation_id'),
                    call_id=source.get('id') if source.get('channel') == 'VOICE_CALL' else None)
    if kind != 'turn' or not state: return base
    from backend.runtime_v3.remote import active_call
    call = active_call(state, actor)
    channel = (config or {}).get('interaction_channel', state.get('meta', {}).get('interaction_focus'))
    if channel == 'call' and call and call['status'] == 'answered':
        return dict(base, surface='call', call_id=call['id'])
    return base


def job_route(job):
    return route(json.loads(job.get('before_json') or '{}'), job.get('kind'),
                 json.loads(job.get('config_json') or '{}'))


def committed_route(job, history):
    result = job_route(job)
    if result['surface'] == 'call':
        # Only accepted, explicitly physical Events can cross into the story.
        # Missing legacy tags are ambiguous, never guessed from literary text.
        physical = sorted([e for e in (history or {}).get('events', []) if e.get('interaction_channel')=='physical' and result['actor_id'] in e.get('witnesses',[])], key=lambda e:(e.get('turn_id',0),e.get('order',0)))
        result['physical_events'] = [{k:e[k] for k in ('id','source_record_id','turn_id','order','minute','physical_text','witnesses')} for e in physical if e.get('physical_text')]
        # Preserve accepted legacy cards without fabricating new projection provenance.
        result['physical_text'] = '\n\n'.join(e.get('physical_text',e['text']) for e in physical)
        text = job.get('narrative', '')
        for event in physical:
            # An accepted exact excerpt is a span, never a phrase classifier.
            excerpt=event.get('physical_excerpt',event.get('physical_text',event.get('evidence')))
            if excerpt and excerpt in text:
                text = text.replace(excerpt, '', 1)
        audits=[t['physical_reconciliation'] for t in (history or {}).get('turns',[]) if t.get('physical_reconciliation')]
        for audit in audits:
            for span in audit.get('excluded_spans',[]):text=text.replace(span,'')
        if audits:result['physical_reconciliation']=True
        result['call_text'] = text.strip()
    return result


def reconciled_view(turn):
    """Context/memory read the accepted presentation; original prose stays in History."""
    route=turn.get('presentation',{})
    if not route.get('physical_reconciliation'):return turn
    return {**turn,'assistant_text':route.get('call_text','')+'\n'+route.get('physical_text','')+
        '\n[Runtime: unconfirmed physical claims in this turn were rejected. Continue from canonical WorldState; do not replay discarded prose.]'}


def physical_scene(state):
    """Choice applicability, excluding phone focus, remote Knowledge and clock.

    This is a disposable comparison of existing snapshots, not another scene or
    choice store. Structural presence/location/life changes invalidate suggestions.
    """
    camera=state.get('camera',{})
    present=set(camera.get('present_character_ids',[]))
    return dict(camera={k:camera.get(k) for k in ('controlled_actor_id','pov_actor_id','location_id')},
        present=sorted(present),
        characters={cid:{k:state['characters'][cid].get(k) for k in ('location_id','life_status')}
                    for cid in present if cid in state.get('characters',{})},
        conditions={key:row for key,row in state.get('conditions',{}).items()
                    if row.get('actor_id') in present},
        possessions={key:row for key,row in state.get('possessions',{}).items()
                    if row.get('holder_id') in present or row.get('location_id')==camera.get('location_id')})


def physical_choice_source(turns, state, after_for=None):
    """Latest physical source in the active History lineage, never latest job."""
    actor=state.get('camera',{}).get('controlled_actor_id')
    observer = state.get('camera',{}).get('mode') == 'observer'
    if not actor and not observer:return None
    for turn in reversed(turns):
        presentation=turn['presentation']
        mixed=bool(presentation.get('physical_text'))
        if mixed and (presentation.get('actor_id')!=actor or not presentation.get('physical_events')):
            return None  # Legacy/other actor projection has no applicable choices.
        if not mixed and (presentation['surface']!='physical' or (turn['kind'] not in ('start','turn','pov','long_term') and not (observer and turn['kind']=='background'))):
            continue
        after=(after_for(turn['id']) if after_for else json.loads(turn['after_json'])).get('world_state',{})
        camera=after.get('camera',{})
        if observer != (camera.get('mode')=='observer'):return None
        if observer and camera.get('subject_id') != state['camera'].get('subject_id'):return None
        if not observer and (camera.get('pov_actor_id') or camera.get('controlled_actor_id'))!=actor:
            return None
        if physical_scene(after)!=physical_scene(state):return None
        return dict(turn_id=turn['id'],variant_id=turn['active_variant_id'])
    return None


def visible_turn_text(kind, text):
    # Before LTA 03, the generated footer counted private candidate groups.
    if kind in ('long_term', 'regenerate') and text and text.startswith('Длительный переход: '):
        return re.sub(r'\nРазрешено групп: [0-9]+\. Нерешённых причин: [0-9]+\.\Z', '', text)
    return text


def visible_changes(changes, state, actor):
    """Gameplay summaries only; omniscient Extraction/patches stay author-side."""
    from copy import deepcopy
    result=deepcopy(changes)
    for key in ('raw_turn_result', 'state_patch', 'world_delta', 'interpretation_warnings'):
        result.pop(key, None)
    # Legacy summaries may duplicate the full Fact/Event payload even after the
    # main world projection has hidden it. Unlinked rows have no safe provenance;
    # the original recorded prose and canonical source remain untouched.
    from backend.runtime_v3.secrets import visible_fact_ids
    allowed=visible_fact_ids(state)
    if 'long_term_advance' in result:
        report = result['long_term_advance']
        result['long_term_advance'] = {k: report[k] for k in ('start','actual_target','requested_target','llm_calls') if k in report}
    if 'facts' in result:
        result['facts']=[dict(f,known_by=[actor] if state['knowledge'].get(str(actor)+':'+f.get('id',''),{}).get('status')=='known' else [])
                         for f in result['facts'] if f.get('id') in allowed]
    if 'events' in result:
        result['events']=[e for e in result['events'] if actor in e.get('witnesses',[]) and set(e.get('fact_ids',[]))<=allowed]
    return result
