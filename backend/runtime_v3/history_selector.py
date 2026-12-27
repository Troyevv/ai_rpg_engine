"""Disposable, bounded history selection; canonical state is never copied into memory."""
import json


def personal_event(state, observer, event):
    """Direct participation in a typed action is distinct from hearing a claim."""
    from backend.runtime_v3.continuity import visible_event
    if visible_event(state, observer, event):
        return True
    if event.get('information_source') or event.get('fact_ids') or not event.get('player_observed'):
        return False
    if event.get('movement_assertion'):
        return observer in event.get('participants', [])
    if event.get('interaction_outcome'):
        return (observer == event.get('actor_id') or
                event['interaction_outcome'] in ('completed','partial') and observer in event.get('target_ids', []))
    return False


def perceived_event(event, observer, hidden, facts):
    """Render what reached the listener, even for one claim in a longer exchange."""
    from backend.runtime_v3.scope import string_ids
    source = event.get('information_source')
    claims = source.get('claims') if isinstance(source, dict) else None
    if not observer or not isinstance(claims, list) or not claims:
        return event
    heard = [c for c in claims if isinstance(c,dict)
             and isinstance(c.get('fact_id'),str) and c['fact_id'] not in hidden
             and observer in string_ids(c.get('perceived_by'))]
    if not heard:
        # Knowing the same fact later does not reveal this conversation.
        return None
    content = [facts[c['fact_id']]['text'] for c in heard if c['fact_id'] in facts]
    text = ' '.join(dict.fromkeys(content)) or 'Полученные сведения'
    if len(heard) == len(claims):
        return dict(event, text=text)
    # The full text may describe a different listener's private exchange.
    # Retain exact links and chronology with no inferred per-claim prose.
    row = {k:event[k] for k in ('id','turn_id','minute','recorded_minute','order','medium',
                                'source_sequence','source_record_id') if k in event}
    witnesses = set().union(*(string_ids(c['perceived_by']) for c in heard))
    participants = [cid for cid in event.get('participants', []) if cid in witnesses or cid == source.get('actor_id')]
    row.update(text=text, participants=participants,
               witnesses=sorted(witnesses),
               fact_ids=[c['fact_id'] for c in heard],
               information_source=dict(actor_id=source.get('actor_id'), claims=heard))
    return row


class HistorySelector:
    def __init__(self, state, history):
        self.state, self.history = state, history or {}

    def select(self, actor_id, scene_id, involved_actor_ids, active_thread_ids, token_budget):
        # Backward-compatible signature; one ranking algorithm for every caller.
        from backend.runtime_v3.scope import ContextScope
        scope = ContextScope(actor_id, present_actor_ids=set(involved_actor_ids),
                             location_ids=[scene_id] if scene_id else [], thread_ids=list(active_thread_ids))
        return self.select_scope(scope, token_budget)

    def select_scope(self, scope, token_budget, *, project=None, source_ids=(), interval=False):
        """Scene causes outrank protagonist participation; age weakens incidental links."""
        from backend.runtime_v3.scope import words, string_ids
        ranked = []
        events = self.history.get('events', [])
        read = self.history.get('_event_query')
        if source_ids and read:
            missing = set(source_ids) - {e.get('id') for e in events if isinstance(e,dict) and isinstance(e.get('id'),str)}
            if missing:
                events = [*read(sorted(missing)), *events]
        now = self.state['meta']['turn_id']
        core = scope.present_actor_ids | scope.remote_actor_ids | scope.active_actor_ids
        selected_facts = set(scope.fact_ids)
        for index, event in enumerate(events):
            if not isinstance(event, dict) or not isinstance(event.get('text'), str): continue
            # Phone lifecycle payloads are projected through the bounded,
            # perception-filtered communication block, never as raw audit rows.
            if event.get('remote_interaction_id'): continue
            participants = event.get('participants', [])
            if not isinstance(participants, list) or any(not isinstance(cid, str) for cid in participants): continue
            if project is not None:
                if not isinstance(event.get('id'),str): continue
                event = project(event)
                if event is None: continue
                participants = event.get('participants', [])
            ids = set(participants)
            turn = event.get('turn_id')
            age = max(0, now-turn) if type(turn) is int else len(events)-index-1
            score = 100*bool(words(event['text']) & scope.query_words)
            if project is not None:
                # Periods have no recent dialogue. Keep the focus actor's last
                # accessible actions ahead of older, topically similar plans.
                if interval and turn == now and scope.pov_actor_id in ids:
                    score += 200
                if event['id'] in source_ids: score += 80
                if age < 3 and core.intersection(string_ids(event.get('witnesses'))):
                    score += (60, 30, 10)[age]
                if score >= 80:
                    scope.reason('history_events', event['id'], 'DIRECT_RECALL')
            score += 100*scope.semantic_scores.get(('history_events', event.get('id')), 0)
            score += 60*bool(string_ids(event.get('fact_ids')) & selected_facts)
            score += 40*bool(ids & (scope.structural_actor_ids - core))
            score += 50*bool(event.get('thread_id') in scope.thread_ids)
            from backend.runtime_v3.continuity import visible_event
            if len(ids & core) >= 2 and visible_event(self.state, scope.pov_actor_id or scope.controlled_actor_id, event):
                score += 45*max(0, 1-age/32)
            if age < 3:
                score += (60, 30, 10)[age]*bool(ids & core)
                score += (40, 20, 5)[age]*bool(event.get('location_id') in scope.location_ids)
            if score:
                if project is not None:
                    # The accepted description and provenance links suffice.
                    # Long duplicate evidence must not evict its own event.
                    event = {k:v for k,v in event.items() if k != 'evidence'}
                ranked.append((score, index, event))
        selected, used = [], 0
        for _, index, event in sorted(ranked, key=lambda row: (-row[0], -row[1])):
            cost = (len(json.dumps(event, ensure_ascii=False).encode())+1)//2 + 4
            if used + cost > max(0, token_budget-36): continue
            selected.append((index, event)); used += cost
            if len(selected) == 16: break
        return [event for _, event in sorted(selected)]
