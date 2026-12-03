"""Bounded #69 remote opportunity selection and event-first acceptance.

One optional planning request for a grounded opportunity set, never per-contact
polling. Accepted events are staged with the job's immutable original context.
"""

import json
from backend.runtime_v3.remote_decision import RemoteDecision, parse as parse_decision, permitted_option, resolve
from copy import deepcopy
from backend.runtime_v3.models import identity, Character, WorldHistoryV3
from backend.runtime_v3.remote_models import RemoteCommand, RemoteProposal
from backend.runtime_v3.remote import apply, active_call, members, participants, recipient_eligible
from backend.runtime_v3.life import capabilities


def opportunities(state):
    from backend.runtime_v3.group_planning import pending as group_pending, ready as group_ready
    cfg = state["meta"]["communication"]
    external = state["camera"]["controlled_actor_id"]
    if not external or not (cfg["text_message"] or cfg["voice_call"]):
        return []
    result = []
    now = state["meta"]["world_time"]
    latest = {}
    for event in state["remote_events"].values():
        cid = event["sender_id"]
        previous = latest.get(cid)
        if previous is None or (
            event["world_time"],
            event["turn_id"],
            event["ordinal"],
        ) > (previous["world_time"], previous["turn_id"], previous["ordinal"]):
            latest[cid] = event
    for e in reversed(list(state["remote_events"].values())):
        if (
            e["sender_id"] == external
            and not e["recipient_ids"]
            and e["status"] in ("sent", "ringing")
        ):
            # No bulk contact generation. An actual player-originated attempt
            # is the only opportunity to establish a previously unknown speaker.
            contact = state["contacts"].get(e["contact_id"], {})
            matches = (
                sorted(
                    {
                        c["character_id"]
                        for c in state["contacts"].values()
                        if c["kind"] == "person"
                        and c["address"] == e["destination"]
                        and c["character_id"]
                    }
                )
                if contact.get("kind") == "person"
                else []
            )
            result.append(
                dict(
                    actor_id="endpoint",
                    basis_ids=[e["id"]],
                    event_id=e["id"],
                    actions=["identify"],
                    destination=e["destination"],
                    label=contact.get("label", ""),
                    existing_ids=matches,
                )
            )
            break
    # Only an actual pending call offers an answer/decline decision.
    for e in reversed(list(state["remote_events"].values())):
        if (
            e["channel"] == "VOICE_CALL"
            and e["status"] == "ringing"
            and e["sender_id"] == external
        ):
            for actor in e["recipient_ids"]:
                if capabilities(state, actor)["can_act"]:
                    result.append(
                        dict(
                            actor_id=actor,
                            basis_ids=[e["id"]],
                            event_id=e["id"],
                            actions=["answer", "decline"],
                        )
                    )
    for e in reversed(list(state["remote_events"].values())):
        if e["channel"] != "TEXT_MESSAGE":
            continue
        conversation = state['conversations'].get(e['conversation_id'])
        if conversation and conversation['group']:
            # Series owns explicit reads by its speakers. Never drain an NPC
            # group backlog through one additional LLM decision per message.
            continue
        for actor in e["delivered_to"]:
            if actor == external or not capabilities(state, actor)["can_act"]:
                continue
            if actor not in e["read_by"]:
                result.append(
                    dict(
                        actor_id=actor,
                        basis_ids=[e["id"]],
                        event_id=e["id"],
                        actions=["read"],
                    )
                )
                if len(result) >= 4:
                    return result[:4]
    # Established intentions/threads motivate initiative. Existing remote
    # history/contacts bound this optional planner's attention, not eligibility:
    # ordinary Narrative can author a direct canonical attempt without either.
    # Enumerating the directory must not add planning calls or per-NPC polling.
    basis = {}
    for cid, c in state["characters"].items():
        if cid == external or not capabilities(state, cid)["can_act"]:
            continue
        ids = [
            r["id"]
            for r in c["intentions"]
            if r["status"] == "active"
            and (r["due_minute"] is None or r["due_minute"] <= now)
        ]
        if ids:
            basis[cid] = ids[:3]
    for t in state["threads"].values():
        if (
            t["status"] not in ("active", "developing")
            or external not in t["character_ids"]
        ):
            continue
        for cid in t["character_ids"]:
            if cid != external and capabilities(state, cid)["can_act"]:
                basis.setdefault(cid, []).append(t["id"])
    for e in reversed(list(state["remote_events"].values())):
        if e["channel"] == "TEXT_MESSAGE" and e["sender_id"] == external:
            for cid in e["read_by"]:
                if cid not in latest or latest[cid]["ordinal"] < e["ordinal"]:
                    basis.setdefault(cid, []).append(e["id"])
    for cid, ids in sorted(basis.items()):
        if not capabilities(state,cid)["can_act"] or not any(
            recipient_eligible(state, cid, external, channel)
            for channel in ("TEXT_MESSAGE", "VOICE_CALL")
        ):
            continue
        recent = latest.get(cid)
        if recent and (
            recent["turn_id"] >= state["meta"]["turn_id"] - 2
            or now - recent["world_time"] < 5
        ):
            continue
        paths = [
            dict(contact_id=c["id"])
            for c in state["contacts"].values()
            if c["owner_id"] == cid
            and c["character_id"] == external
        ]
        paths += [
            dict(conversation_id=c["id"])
            for c in state["conversations"].values()
            if {cid, external} <= members(c) and not group_pending(state, c["id"]) and (not c["group"] or group_ready(state,c))
        ]
        if paths:
            result.append(
                dict(
                    actor_id=cid,
                    basis_ids=ids[:4],
                    paths=paths[:2],
                    actions=(["send"] if cfg["text_message"] else [])
                    + (["call"] if cfg["voice_call"] else []),
                )
            )
        if len(result) >= 4:
            break
    return result[:4]


def planning_context(snapshot, options):
    from backend.runtime_v3.remote_authoring import speaker_context, option_audience, text_style_instructions
    state = snapshot["world_state"]
    actors = {r["actor_id"] for r in options if r["actor_id"] in state["characters"]}
    cards = {c["id"]: c for c in snapshot["character_cards"]}
    data = []
    source_ids = {eid for option in options for eid in option.get('basis_ids', [])}
    for cid in sorted(actors):
        c = state["characters"][cid]
        knowledge = [
            dict(
                id=k,
                text=state["facts"][v["fact_id"]]["text"][:500],
                status=v["status"],
            )
            for k, v in state["knowledge"].items()
            if v["actor_id"] == cid and v["status"] in ("known", "suspected")
        ][:8]
        voice = speaker_context(snapshot, cid, option_audience(state, cid, options))
        from backend.runtime_v3.phone_listings import thread_listings
        threads = {state["remote_events"][eid]["conversation_id"] for eid in source_ids
                   if eid in state["remote_events"] and cid in state["remote_events"][eid]["recipient_ids"] + [state["remote_events"][eid]["sender_id"]]}
        scoped_applications = [pair for thread in threads for pair in thread_listings(state,thread)]
        applications = [(a,v) for a,v in scoped_applications if cid in state["remote_events"][a["event_id"]]["read_by"]]
        dialogue = [e["content"][:800] for e in state["remote_events"].values()
                    if e["conversation_id"] in threads and (e["sender_id"]==cid or cid in e["read_by"])]
        if scoped_applications:
            private_texts = {identity("communicated_text",e["id"]) for e in state["remote_events"].values()
                             if e["conversation_id"] not in threads}
            knowledge = [r for r in knowledge if state["knowledge"][r["id"]]["fact_id"] not in private_texts
                         and (not state["facts"][state["knowledge"][r["id"]]["fact_id"]].get("origin_remote_event_id")
                              or state["facts"][state["knowledge"][r["id"]]["fact_id"]]["origin_remote_event_id"] in source_ids)]
        from backend.runtime_v3.kinship import visible_name
        data.append(
            dict(
                **(dict(vacancies=[v for _,v in applications][-3:], recent_dialogue=dialogue[-8:]) if applications else {}),
                id=cid,
                name=visible_name(state,cid,state["camera"]["controlled_actor_id"],cards.get(cid, {}).get("name", cid)),
                situation=voice["situation"],
                intentions=[
                    r["text"][:300] for r in c["intentions"] if r["status"] == "active"
                ][:3],
                personality=voice['personality'],
                legacy_voice=voice['legacy_voice'],
                relationships=voice['relationships'],
                emotion=voice['emotion'],
                knowledge=knowledge,
                pending=[
                    dict(
                        id=e["id"],
                        channel=e["channel"],
                        status=e["status"],
                        content=e["content"][:1000] if cid in e["read_by"] else None,
                    )
                    for e in state["remote_events"].values()
                    if cid in e["recipient_ids"] and (not source_ids or e['id'] in source_ids)
                ][-4:],
            )
        )
    return [
        dict(
            role="system",
            content="Select at most ONE optional grounded autonomous remote action. "
            'Return a JSON object with required outer action: an operation object or null. No prose. '
            'Example (substitute only listed IDs): {"action":{"actor_id":"npc_1","action":"answer","event_id":"call_1","basis_ids":["call_1"]}}. '
            'No action example: {"action":null}. Outer action is the decision; inner action is the operation. '
            "Do not control the external actor. Do not invent knowledge. Use listed basis IDs and paths only. "
            "For send or call, choose route_index from the matching option's paths (0 for the first or only path). "
            "Never return contact_id, conversation_id or character_id. Runtime supplies the selected address. "
            'Reply example: {"action":{"actor_id":"npc_1","action":"send","route_index":0,'
            '"basis_ids":["message_1"],"content":"Да, удобно."}}. '
            "Message content is authored testimony in the active game language. "
            "Answer or decline only a listed actual pending incoming call; no forced answer. "
            "An endpoint may remain unavailable (action:null). Only a meaningful reached individual "
            "may identify: speaker_name, existing_character_id only from the exact-address existing_ids list. "
            "Do not invent a biography or turn an organization into a person; identify an individual operator. "
            + text_style_instructions(state["meta"]["communication"]) + "Schema: "
            + json.dumps(RemoteDecision.model_json_schema(), ensure_ascii=False),
        ),
        dict(
            role="user",
            content=json.dumps(
                dict(
                    options=options,
                    actors=data,
                    world_time=state["meta"]["world_time"],
                    language=snapshot.get("campaign", {}).get("language", "ru"),
                    communication_profile=state["meta"]["communication"],
                ),
                ensure_ascii=False,
            ),
        ),
    ]


def accept(snapshot, proposal, options, operation_id, *, response_request=None):
    p = RemoteProposal.model_validate(proposal)
    permitted = permitted_option(options, p.actor_id, p.action, p.basis_ids)
    state = snapshot["world_state"]
    for key in p.knowledge_ids:
        row = state["knowledge"].get(key)
        if not row or row["actor_id"] != p.actor_id or row["status"] != "known":
            raise ValueError("remote_knowledge")
    if p.action == "identify":
        if p.event_id != permitted["event_id"] or not p.speaker_name.strip():
            raise ValueError("remote_identity_evidence")
        if p.existing_character_id and (
            p.existing_character_id not in permitted["existing_ids"]
            or p.existing_character_id
            == snapshot["world_state"]["camera"]["controlled_actor_id"]
        ):
            raise ValueError("remote_identity_not_address_grounded")
        return _identify_endpoint(snapshot, p, operation_id)
    if p.action in ("send", "call"):
        if not any(
            path.get("contact_id") == p.contact_id
            and path.get("conversation_id") == p.conversation_id
            and path.get("character_id") == p.character_id
            for path in permitted.get("paths", [])
        ):
            raise ValueError("remote_unreachable")
    elif p.event_id != permitted.get("event_id"):
        raise ValueError("remote_event_mismatch")
    cmd = RemoteCommand(
        operation_id=operation_id,
        action=p.action,
        contact_id=p.contact_id,
        character_id=p.character_id,
        conversation_id=p.conversation_id,
        event_id=p.event_id,
        content=p.content,
    )
    return apply(snapshot, cmd, actor_id=p.actor_id, autonomous=True, response_request=response_request)


def _identify_endpoint(snapshot, proposal, operation_id):
    """Accepted endpoint response establishes a minimal person, never a business."""
    from backend.runtime_v3.remote import resolve_identity, _event_history, _read
    from backend.runtime_v3.models import assert_world_state_v3_invariants

    result = deepcopy(snapshot)
    s = result["world_state"]
    e = s["remote_events"][proposal.event_id]
    previous = deepcopy(e)
    contact = s["contacts"].get(e["contact_id"])
    batch = WorldHistoryV3()
    cid = proposal.existing_character_id or identity("endpoint_speaker", e["id"])
    if cid not in s["characters"]:
        s["characters"][cid] = Character(
            id=cid, display_name=proposal.speaker_name, life_status="alive"
        ).model_dump()
        result["character_cards"].append(
            dict(
                id=cid,
                name=proposal.speaker_name,
                aliases=[],
                fields={},
                is_player=False,
            )
        )
        batch.state_changes.append(
            dict(kind="remote_person_established", entity=cid, source_event_id=e["id"])
        )
    caps = capabilities(s, cid)
    if (
        not caps["can_act"]
        or not caps["can_perceive"]
        or (e["channel"] == "VOICE_CALL" and not caps["can_speak"])
    ):
        raise ValueError("remote_endpoint_unavailable")
    if contact and (contact["blocked"] or not contact["available"]):
        raise ValueError("remote_endpoint_unavailable")
    if any(
        c["owner_id"] == cid and c["character_id"] == e["sender_id"] and c["blocked"]
        for c in s["contacts"].values()
    ):
        raise ValueError("remote_endpoint_blocked")
    if contact and contact["kind"] == "person":
        result = resolve_identity(
            result,
            contact["id"],
            address=contact["address"],
            evidence="endpoint_response:" + e["id"],
            character_id=cid,
        )
        s = result["world_state"]
        e = s["remote_events"][proposal.event_id]
        batch.state_changes.append(
            dict(
                kind="contact_identity",
                entity=contact["id"],
                source_event_id=e["id"],
                after=deepcopy(s["contacts"][contact["id"]]),
            )
        )
    # A service/shared endpoint keeps no persistent Character link. This call's
    # individual speaker can differ from the next call's grounded operator.
    e["recipient_ids"] = [cid]
    e["updated_at"] = s["meta"]["world_time"]
    if e["channel"] == "VOICE_CALL":
        e["status"] = "answered"
        s["meta"]["interaction_focus"] = "call"
    else:
        e.update(status="delivered", delivered_to=[cid])
        conv = s["conversations"][e["conversation_id"]]
        if cid not in members(conv):
            conv["members"].append(
                dict(
                    actor_id=cid,
                    joined_at=s["meta"]["world_time"],
                    left_at=None,
                    provenance="endpoint_response:" + e["id"],
                )
            )
    _event_history(batch, s, e, previous)
    if e["channel"] == "TEXT_MESSAGE":
        _read(s, e, cid, batch)
    # The return path is proven by the actual incoming communication, not by a
    # friendship or an organization relationship.
    from backend.runtime_v3.remote_models import Contact

    contact_id = identity("return_path", cid, e["sender_id"], e["id"])
    s["contacts"][contact_id] = Contact(
        id=contact_id,
        owner_id=cid,
        character_id=e["sender_id"],
        label=e["sender_id"],
        address="return:" + e["id"],
        identity_visible=False,
        provenance="established_remote_channel:" + e["id"],
        created_at=s["meta"]["world_time"],
    ).model_dump()
    result["world_state"] = assert_world_state_v3_invariants(s)
    return result, batch.to_dict()


class _RequestFailure(Exception):
    pass


class _ProviderUnavailable(Exception):
    pass


def stage(snapshot, generate, operation_id, *, context_limit=32768, history_events=(), cancelled=None,
          provider_errors=(RuntimeError,)):
    def request(stage_name, messages, limit, temperature):
        try:
            return ''.join(generate(stage_name, messages, limit, temperature, response_format={'type':'json_object'}))
        except provider_errors as exc:
            if cancelled is not None and cancelled.is_set():
                raise _RequestFailure() from exc
            raise _ProviderUnavailable() from exc
        except Exception as exc:
            # Journal/revision/budget failures belong to the job, never the optional candidate.
            raise _RequestFailure() from exc

    if "_remote_batch" in snapshot:
        return snapshot
    from backend.runtime_v3.group_planning import opportunities as group_options, context as group_context
    from backend.runtime_v3.group_planning import GroupSemantics, accept_series, record_attempt, GROUP_TEXT_CONTEXT
    from backend.runtime_v3.remote_decision import RemoteStageDecision, decode

    options = opportunities(snapshot['world_state'])
    groups = group_options(snapshot['world_state'], history_events)
    if not options and not groups:
        return snapshot
    messages = planning_context(snapshot, options)
    if groups:
        messages[0]['content'] = messages[0]['content'].split('Schema: ', 1)[0] + (
            ' Alternatively choose ONE optional group_series, or null if no conversation is appropriate. '
            'New canonical context permits an attempt immediately; its importance is YOUR creative judgment. '
            'Spontaneous conversation needs no new event or prior intention: everyday life, work, relationships, '
            'rumours, humour, invitations and old topics are welcome. The conversation ID in basis is a scheduling '
            'opportunity only, never factual evidence. Cooldown limits attempts, not subject matter. '
            'A short series uses different autonomous speakers; never author the controlled actor. '
            'Each speaker may use ONLY their own knowledge and read history. Subsequent speakers '
            'must set read_previous=true to perceive preceding messages in this series; cite the initiating basis IDs. '
            'event_cues and gm_story_context are author-only context, NEVER character knowledge. A thread ID is a planning cue, '
            'not proof the speaker knows its secrets. Use it to motivate an inquiry, not to assert unknown information. '
            'No filler or mandatory reply. No physical movement. '
            + GROUP_TEXT_CONTEXT + 'Schema: '
            + json.dumps(RemoteStageDecision.model_json_schema(), ensure_ascii=False))
        data = json.loads(messages[1]['content'])
        data.update(groups=group_context(snapshot, groups), controlled_actor_id=snapshot['world_state']['camera']['controlled_actor_id'],
                    controlled_actor_name=snapshot['world_state']['characters'].get(snapshot['world_state']['camera']['controlled_actor_id'], {}).get('display_name'))
        messages[1]['content'] = json.dumps(data, ensure_ascii=False)
    from context_builder import estimate
    limit = 2400 if groups else 1200
    if estimate(messages) + limit + 512 > context_limit:
        result = deepcopy(snapshot)
        batch = {'state_changes':[dict(kind='remote_deferred', code='group_context_budget')]}
        if groups:
            record_attempt(result, groups[0]['conversation_id'], operation_id, batch,
                event_ids=[e['id'] for e in groups[0].get('event_cues', [])])
        result['_remote_batch'] = batch
        return result
    result = deepcopy(snapshot)
    batch = {'state_changes': []}
    attempted = groups[0]['conversation_id'] if groups else None
    try:
        answer = request('remote_initiative', messages, limit, 0.2)
        value = decode(answer)
        if groups and isinstance(value, dict) and 'group_series' in value:
            decision = RemoteStageDecision.model_validate(value)
            proposed = resolve(decision.action, options)
            series = decision.group_series
            diagnostic = dict(contract='remote-group/1')
        else:
            proposed, diagnostic = parse_decision(answer, options)
            series = None
        if series:
            if series.conversation_id not in {g['conversation_id'] for g in groups}:
                raise ValueError('group_not_offered')
            attempted = series.conversation_id
            from backend.runtime_v3.calendar import current_time
            semantic_messages = [dict(role='system', content=(
                'Group response extraction/1. Interpret ONLY the supplied authored messages. '
                'Return one valid JSON object matching the schema, for example {"requests":[]} when no answer is needed. '
                'Return requests for explicit questions, invitations or voluntary decisions addressed to '
                'controlled_actor_id. Mere mentions/greetings need no answer. Never invent a player reply. '
                'Each request cites message_index, target_id, exact evidence and expires_at in canonical minutes '
                'when the request loses relevance, using the stated deadline or present scene context, not an arbitrary distant date. '
                'No arbitrary consent, facts or physical changes. Schema: '
                + json.dumps(GroupSemantics.model_json_schema(), ensure_ascii=False))),
                dict(role='user', content=json.dumps(dict(series=series.model_dump(),
                    controlled_actor_id=snapshot['world_state']['camera']['controlled_actor_id'],
                    world_time=snapshot['world_state']['meta']['world_time'],
                    current_time=current_time(snapshot['world_state'])), ensure_ascii=False))]
            if estimate(semantic_messages) + 1200 + 512 > context_limit:
                raise ValueError('group_semantic_context_budget')
            semantics = GroupSemantics.model_validate_json(request('remote_group_semantics', semantic_messages, 1200, 0.1))
            result, batch = accept_series(snapshot, series, semantics, groups, operation_id)
        elif proposed is not None:
            result, batch = accept(snapshot, proposed, options, operation_id)
            conv = snapshot['world_state']['conversations'].get(proposed.get('conversation_id'))
            if proposed['action'] == 'send' and conv and conv['group']:
                attempted = conv['id']
        else:
            batch = {'state_changes':[dict(kind='remote_no_action')]}
        batch.setdefault('state_changes', []).append(dict(kind='remote_decision_parser', **diagnostic))
    except _RequestFailure as exc:
        raise exc.__cause__
    except (ValueError, KeyError, TypeError, _ProviderUnavailable) as exc:
        if cancelled is not None and cancelled.is_set():
            raise
        result = deepcopy(snapshot)
        batch = {'state_changes':[dict(kind='remote_deferred' if isinstance(exc, _ProviderUnavailable) else 'remote_rejected',
            code='group_provider_failed' if isinstance(exc, _ProviderUnavailable) else 'decision_runtime',
            error_type=type(exc.__cause__ if isinstance(exc, _ProviderUnavailable) else exc).__name__)]}
    if attempted:
        record_attempt(result, attempted, operation_id, batch,
            event_ids=[e['id'] for g in groups if g['conversation_id']==attempted for e in g.get('event_cues', [])])
    result['_remote_batch'] = batch
    return result
