from backend.runtime_v3.lifecycle import OPEN, actionable
"""One disposable deterministic relevance scope per request, never canonical state."""
from backend.runtime_v3.calendar import scheduled_boundary as scheduled_due

from dataclasses import dataclass, field
from collections import Counter
import re

FULL_PRESENT = 'FULL_PRESENT'
FULL_OBSERVED = 'FULL_OBSERVED'
FULL_REMOTE = 'FULL_REMOTE'
ACTIVE_REFERENCED = 'ACTIVE_REFERENCED'
COMPACT_REFERENCED = 'COMPACT_REFERENCED'
INDEX = 'INDEX'


STOP_WORDS = {'который', 'которая', 'которые', 'этого', 'этой', 'после', 'перед', 'только', 'себя', 'свои', 'свой', 'очень', 'может', 'было', 'были', 'есть', 'чтобы', 'когда', 'через', 'this', 'that', 'with', 'from', 'have', 'they'}


def words(text):
    return set(re.findall(r'\w{4,}', str(text).casefold())) - STOP_WORDS


def recall_terms(tokens):
    """Allow inflected forms to rank related memories without asserting identity."""
    return {token[:6] for token in tokens if len(token) >= 6}


def earlier_memories(state, viewpoint, terms, fact_terms, scores):
    """Keep the viewpoint's first account of recurring topics in a crowded shortlist."""
    first, last = {}, {}
    for fid, tokens in fact_terms.items():
        shared = terms & tokens
        if not shared or fid not in scores:
            continue
        belief = state['knowledge'].get(f'{viewpoint}:{fid}', {})
        turn = belief.get('source_turn')
        if belief.get('status') != 'known' or type(turn) is not int:
            continue
        rank = (turn, -len(shared), -scores[fid], fid)
        for token in shared:
            first[token] = min(first.get(token, rank), rank)
            last[token] = max(last.get(token, turn), turn)
    origins = {rank for term,rank in first.items()
               if len(term) >= 6 and last[term] - rank[0] >= 12}
    return {entry[-1] for entry in sorted(origins, key=lambda x:(x[1],x[0],x[2],x[3]))[:2]}


def related_testimony(state, actors, ranked, terms, fact_terms):
    """Keep linked answers from the same speaker and receipt together."""
    seeds = set(ranked[:24])
    by_receipt = {}
    for row in state['knowledge'].values():
        event = row.get('source_event_id')
        fid = row['fact_id']
        if (event and row['actor_id'] in actors and row['status']=='known'
                and fid.startswith('information-fact_') and fid in fact_terms
                and not state['facts'][fid].get('story_secret')):
            by_receipt.setdefault((row['actor_id'],event), []).append(fid)
    matches = []
    for group in by_receipt.values():
        for fid in seeds.intersection(group):
            overlap = len(terms & fact_terms[fid])
            if overlap >= 2 and len(group)>1:
                matches.append((-overlap, ranked.index(fid), fid, group))
    if not matches:
        return set()
    _,_,seed,group = min(matches)
    return {seed, *[fid for fid in group if fid not in seeds][:2]}


def report_echoes(state, events):
    """Pick a single retrieval slot for old same-episode copies, keeping all stored IDs."""
    reports = {fid: fact for fid, fact in state['facts'].items()
               if fid.startswith('information-fact_') and not fact.get('claim')
               and not fact.get('story_secret') and not fact.get('origin_remote_event_id')}
    counts = Counter(f['text'] for f in reports.values())
    audiences = {fid: [] for fid, f in reports.items() if counts[f['text']] > 1}
    if not audiences:
        return {}
    # Ordinary scenes record their time at commit. A period additionally
    # dates the individual episode, which takes precedence over that clock.
    stamps = {}
    for event in events:
        minute = event.get('minute')
        if minute is None:
            minute = event.get('recorded_minute')
        if event.get('id') and type(minute) is int:
            stamps[event['id']] = (event.get('calendar_date'), minute)
    for row in state['knowledge'].values():
        if row['fact_id'] in audiences:
            source = row.get('source_event_id')
            audiences[row['fact_id']].append((row['actor_id'], row['status'], row.get('source_turn'),
                                              stamps.get(source, source)))
    groups = {}
    for fid, audience in audiences.items():
        fact = reports[fid]
        if not audience:
            continue
        signature = (fact['text'], fact['visibility'], frozenset(audience))
        subjects = frozenset(fact['character_ids'])
        groups.setdefault(signature, {}).setdefault(subjects, []).append(fid)
    aliases = {}
    for variants in groups.values():
        # A summary sometimes has an empty cast next to the detailed record.
        # Two different named casts cannot disambiguate a third unnamed copy.
        if len(variants) == 2 and frozenset() in variants:
            unnamed = variants.pop(frozenset())
            next(iter(variants.values())).extend(unnamed)
        for ids in variants.values():
            aliases.update((fid, ids[0]) for fid in ids[1:])
    return aliases


def ranked_motivations(records, query_words, *, evaluation=False):
    """Rank open records. Extraction also needs blocked plans that may resume."""
    focus = recall_terms(query_words)
    def sequence(row):
        value = row.get('source_sequence') if isinstance(row, dict) else None
        return value if type(value) is int else -1

    def matches(row):
        text = row if isinstance(row, str) else row['text']
        return len(focus & recall_terms(words(text)))

    if not evaluation:
        return sorted((r for r in records if actionable(r)), key=lambda r:(matches(r), sequence(r)), reverse=True)
    # Reserve part of the existing eight-row batch for topic and recency.
    # Review priority and rotation of the remaining rows belong to lifecycle.
    eligible = [r for r in reversed(records) if isinstance(r, dict)
                and r['status'] in OPEN and not r.get('review_required')]
    recent = sorted(eligible, key=sequence, reverse=True)
    topical = sorted((r for r in recent if matches(r)), key=matches, reverse=True)[:2]
    return topical + [r for r in recent if r not in topical][:2]


def literary_match(read, actor, inputs, recent):
    """Rank one older scene by distinctive adjacent terms, even without an Event.

    Player input is a search key only. Context reads the actual published prose
    through the normal POV projection, never the old request or a derived fact.
    """
    phrases = set()
    for text in inputs:
        tokens = re.findall(r'\w+', text.casefold())
        terms = words(text)
        phrases.update((a,b) for a,b in zip(tokens, tokens[1:])
                       if a in terms and b in terms and len(a)+len(b) >= 10)
    if not phrases or not actor:
        return None
    terms = {word for pair in phrases for word in pair}
    frequency = Counter()
    hits = []
    for sequence, action, prose in read(actor):
        if sequence in recent:
            continue
        text = ((action or '') + '\n' + (prose or '')).casefold()
        present = {term for term in terms if term in text}
        frequency.update(present)
        candidates = {(a,b) for a,b in phrases if a in present and b in present}
        if candidates:
            tokens = re.findall(r'\w+', text)
            matches = candidates.intersection(zip(tokens, tokens[1:]))
            if matches:
                hits.append((sequence, matches))
    # Don't retrieve a scene for recurring dialogue or common action pairs.
    ranked = [(sum(1/(frequency[a]*frequency[b]) for a,b in pairs
                   if max(frequency[a], frequency[b]) <= 4), sequence) for sequence,pairs in hits]
    score, sequence = max(ranked, default=(0,None))
    return sequence if score else None


def actor_aliases(card, *, include_id=True, components=True):
    names = [card['name'], *card.get('aliases', [])]
    if include_id:
        names.append(card['id'])
    # Surface name forms only; no semantic classification of emotion/motivation.
    if components:
        for name in list(names):
            if ' ' in name: names.extend(part for part in name.split() if len(part) > 2)
    for name in list(names):
        if not re.fullmatch(r'[А-ЯЁ][а-яё]+', name): continue
        if name.endswith('а'): names.extend(name[:-1]+suffix for suffix in ('ы', 'е', 'у', 'ой', 'ою'))
        elif name.endswith('я'): names.extend(name[:-1]+suffix for suffix in ('и', 'е', 'ю', 'ей', 'ею'))
        elif name.endswith(('й', 'ь')): names.extend(name[:-1]+suffix for suffix in ('я', 'ю', 'ем', 'е'))
        elif name[-1] not in 'ьйеиоуыэю': names.extend(name+suffix for suffix in ('а', 'у', 'ом', 'е'))
    return names


def location_aliases(location):
    # Canonical names may be lowercase. Reuse the same surface inflections for
    # location nouns so "на кухне" resolves existing "Кухня" before extraction.
    return actor_aliases(dict(id=location['id'], name=location['name'].capitalize(), aliases=[location['name'], *location.get('aliases',[])]))


def string_ids(value):
    return {item for item in value if isinstance(item, str)} if isinstance(value, list) else set()


def mentions(text, names):
    return any(re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text, re.I)
               for name in names if name)


@dataclass
class ContextScope:
    controlled_actor_id: str | None
    continuity_decision: dict = field(default_factory=dict)
    development_sources: list = field(default_factory=list)
    pacing_decision: dict = field(default_factory=dict)
    initiative_decision: dict | None = None
    communication: dict = field(default_factory=dict)
    pov_actor_id: str | None = None
    present_actor_ids: set = field(default_factory=set)
    observed_actor_ids: set = field(default_factory=set)
    remote_actor_ids: set = field(default_factory=set)
    active_actor_ids: set = field(default_factory=set)
    acting_scheduled_event_ids: set = field(default_factory=set)
    semantic_scores: dict = field(default_factory=dict)
    semantic_diagnostics: dict = field(default_factory=dict)
    selection_reasons: dict = field(default_factory=dict)
    structural_actor_ids: set = field(default_factory=set)
    referenced_actor_ids: set = field(default_factory=set)
    relevant_actor_ids: set = field(default_factory=set)
    location_ids: list = field(default_factory=list)
    possession_ids: list = field(default_factory=list)
    required_possession_ids: set = field(default_factory=set)
    residence_ids: list = field(default_factory=list)
    role_ids: list = field(default_factory=list)
    organization_ids: list = field(default_factory=list)
    fact_ids: list = field(default_factory=list)
    thread_ids: list = field(default_factory=list)
    event_ids: list = field(default_factory=list)
    scheduled_event_ids: list = field(default_factory=list)
    relationship_pairs: list = field(default_factory=list)
    knowledge_ids: list = field(default_factory=list)
    knowledge_minutes: dict = field(default_factory=dict)
    actor_scores: dict = field(default_factory=dict)
    fact_scores: dict = field(default_factory=dict)
    history_events: list = field(default_factory=list)
    query_words: set = field(default_factory=set)

    def thread_visible(self, thread):
        actors = self.present_actor_ids | self.observed_actor_ids | self.remote_actor_ids | self.active_actor_ids | {self.controlled_actor_id}
        discovered = thread.get('discovered_by')
        if discovered is not None:
            return bool(actors.intersection(discovered))
        return not thread['character_ids'] or bool(actors.intersection(thread['character_ids']))

    def reason(self, kind, entity_id, reason):
        self.selection_reasons.setdefault((kind, entity_id), set()).add(reason)

    def summary(self):
        return {name: sorted(getattr(self, name)) for name in (
            'present_actor_ids', 'observed_actor_ids', 'remote_actor_ids', 'active_actor_ids', 'referenced_actor_ids',
            'location_ids', 'thread_ids', 'scheduled_event_ids')}


class CharacterContextClassifier:
    def classify(self, actor_id, scope):
        if actor_id in scope.present_actor_ids:
            return FULL_PRESENT
        if actor_id in scope.observed_actor_ids:
            return FULL_OBSERVED
        if actor_id in scope.remote_actor_ids:
            return FULL_REMOTE
        if actor_id in scope.active_actor_ids:
            return ACTIVE_REFERENCED
        if actor_id in scope.referenced_actor_ids:
            return COMPACT_REFERENCED
        return INDEX


class RelevanceResolver:
    """Linear scans + deterministic ranking; no graph closure through the protagonist."""
    def resolve(self, snapshot, user_text, recent_views=(), world_history=None, completed_narrative=None, semantic_retriever=None, *, event_scope=False, version=1):
        state = snapshot['world_state']
        camera = state['camera']
        cards = {c['id']: dict(c,name=state['characters'].get(c['id'],{}).get('display_name') or c['name']) for c in snapshot['character_cards']}
        from backend.runtime_v3.nature import project_card
        cards = {cid:project_card(state,c,camera.get('pov_actor_id') or camera['controlled_actor_id']) for cid,c in cards.items()}
        names = {cid: actor_aliases(c) for cid, c in cards.items()}
        if event_scope:
            # Explicitly named off-camera identities also participate in Extraction.
            # A shared word in a compound name is not a reference to an entire cast.
            literal = {}
            for card in snapshot['character_cards']:
                cid = card['id']
                actor = state['characters'][cid]
                labels = [card['name'], *card.get('aliases', []), actor.get('display_name'),
                          *(i['display_name'] for i in actor.get('public_identities', {}).values())]
                labels.extend(row[key] for row in actor.get('name_history', []) for key in ('previous', 'current'))
                full = dict(id=cid, name=card['name'], aliases=[name for name in labels if name])
                literal[cid] = set(actor_aliases(full, components=False))
                names[cid] = set(actor_aliases(full))
            counts = Counter(name for variants in names.values() for name in {n.casefold() for n in variants})
            names = {cid: literal[cid] | {n for n in variants if counts[n.casefold()] == 1}
                     for cid, variants in names.items()}
        scope = ContextScope(camera['controlled_actor_id'],pov_actor_id=camera.get('pov_actor_id') or camera['controlled_actor_id'])
        scope.present_actor_ids = set(camera['present_character_ids'])
        scope.observed_actor_ids = set(camera.get('observed_character_ids', []))
        # A remote flag is a renewed current-scene interaction, not a relevance score.
        scope.remote_actor_ids = {r['actor_id'] for r in camera.get('remote_interactions', [])
                                  if r['last_active_turn'] == state['meta']['turn_id']}
        from backend.services.player_agency import declarations
        remote_input = re.sub(r'«[^»]*»|“[^”]*”|"[^"]*"', '', user_text, flags=re.S)
        for statement in declarations(re.sub(r':[^.\n]*', '', remote_input)):
            # Only an explicit current communication action, never reading old messages,
            # a plan to call, or merely saying somebody's name.
            match = re.match(r'^(?:я\s+)?(?:пишу|звоню|отправляю сообщение|связываюсь по рации с)\s+(.+)', statement, re.I)
            if match:
                target = re.split(r'[:,«"]', match[1], maxsplit=1)[0]
                scope.remote_actor_ids.update(cid for cid, aliases in names.items() if mentions(target, aliases))
        from backend.runtime_v3.remote import active_call, participants, context_projection
        scope.communication = context_projection(state) or {}
        call = active_call(state, camera['controlled_actor_id'])
        if any(state['meta']['communication'][channel] for channel in ('text_message','voice_call')):
            # Canonical calls, never a keyword in player prose, own phone channels.
            scope.remote_actor_ids = participants(call) - {camera['controlled_actor_id']} if call and call['status']=='answered' else set()
        scope.remote_actor_ids -= scope.present_actor_ids | scope.observed_actor_ids
        from backend.runtime_v3.participation import active_actors
        scope.active_actor_ids = active_actors(snapshot, user_text, names, recent_views, world_history) - scope.present_actor_ids - scope.remote_actor_ids - scope.observed_actor_ids
        if version >= 11 and recent_views and recent_views[-1].get('kind') == 'long_term':
            # The opening can introduce a speaker after the terminal snapshot.
            # Carry that person's perspective into a named follow-up, without
            # treating a narrative mention as a position or a perception.
            opening = recent_views[-1].get('assistant_text') or ''
            for cid, aliases in names.items():
                if (cid not in scope.present_actor_ids | scope.remote_actor_ids | scope.observed_actor_ids
                        and mentions(user_text, aliases) and mentions(opening, aliases)):
                    scope.active_actor_ids.add(cid)
        core = scope.present_actor_ids | scope.observed_actor_ids | scope.remote_actor_ids | scope.active_actor_ids
        scores = {cid: 0 for cid in cards}
        query = user_text + '\n' + (completed_narrative or '')
        scope.query_words = words(query)
        for cid, aliases in names.items():
            if mentions(query, aliases): scores[cid] += 50
            for age, view in enumerate(reversed(list(recent_views)[-3:])):
                if mentions(view.get('assistant_text', ''), aliases): scores[cid] += (40, 25, 10)[age]
        def motivation_terms(cid, key):
            records = state['characters'][cid][key]
            if version < 11:
                return [r for r in records if actionable(r)]
            from backend.runtime_v3.remote import authored_record_visible
            visible = [r for r in records if authored_record_visible(
                state, r, scope.pov_actor_id or scope.controlled_actor_id)]
            return ranked_motivations(visible, scope.query_words)[:3]

        motivations = '\n'.join(r if isinstance(r, str) else r['text']
                                for cid in sorted(core) for key in ('goals', 'intentions', 'obligations')
                                for r in motivation_terms(cid,key))
        for cid, aliases in names.items():
            if mentions(motivations, aliases): scores[cid] += 30
        structural_scores = dict(scores)
        if completed_narrative is None:
            from backend.runtime_v3.semantic import retrieve, documents
            # A long unrelated scene or plan can dominate a single query
            # embedding. Only supply that context for sparse player input.
            latest = recent_views[-1].get('assistant_text', '') if recent_views else ''
            semantic_query = user_text[:1200]
            if version < 11:
                semantic_query += '\n' + latest[-600:] + '\n' + motivations[:400]
            elif len(scope.query_words) < 4:
                semantic_query += '\n' + (latest.strip()[-280:] or motivations[:280])
            result = (semantic_retriever.search(documents(snapshot, world_history), semantic_query)
                      if semantic_retriever is not None else retrieve(snapshot, world_history, semantic_query))
            scope.semantic_scores, scope.semantic_diagnostics = result.scores, result.diagnostics
            for (kind, eid), similarity in result.scores.items():
                scope.reason(kind, eid, 'SEMANTIC')
                if kind == 'characters' and eid in scores: scores[eid] += 25 + similarity*10
        else: scope.semantic_diagnostics = dict(status='not_requested')
        semantic = lambda kind, eid: scope.semantic_scores.get((kind, eid), 0)
        topic_words = scope.query_words | words(motivations)
        continuity_words = words(recent_views[-1].get('assistant_text', '')) if recent_views else set()
        for relationship in state['relationships'].values():
            pair = {relationship['source_id'], relationship['target_id']}
            if pair & core and words(relationship['context']) & topic_words:
                for cid in pair-core:
                    scores[cid] = scores.get(cid, 0) + 20
                    structural_scores[cid] = structural_scores.get(cid, 0) + 20
        current_location = camera['location_id']
        locations = {current_location} if current_location else set()
        for lid, location in state['locations'].items():
            if mentions(query + '\n' + motivations, location_aliases(location)): locations.add(lid)
        events = [e for e in (world_history or {}).get('events', [])
                  if isinstance(e, dict) and isinstance(e.get('text'), str) and not e.get('remote_interaction_id')
                  and isinstance(e.get('participants'), list)
                  and all(isinstance(cid, str) for cid in e['participants'])]
        structural_locations = set(locations)
        locations.update(eid for kind, eid in scope.semantic_scores if kind == 'locations' and eid in state['locations'])
        recent = []
        for index, event in enumerate(events):
            turn = event.get('turn_id')
            age = state['meta']['turn_id'] - turn if type(turn) is int else len(events)-index-1
            witnessed = version >= 11 and core.intersection(string_ids(event.get('witnesses')))
            if 0 <= age < 3 and (set(event['participants']) & core or witnessed or event.get('location_id') == current_location):
                recent.append(event)
                for cid in event['participants']:
                    if cid in scores:
                        scores[cid] += (25, 15, 5)[age]
                        structural_scores[cid] += (25, 15, 5)[age]
        semantic_only = {cid for (kind, cid) in scope.semantic_scores if kind == 'characters' and structural_scores.get(cid, 0) < 25}
        mentioned = {cid for cid, score in scores.items() if score >= 25} - semantic_only
        scope.structural_actor_ids = mentioned | core
        ranked_threads = []
        for tid, thread in state['threads'].items():
            if thread['status'] not in ('active', 'developing'):
                if version < 11 or thread['status'] not in ('paused','dormant'): continue
                if camera['mode']=='actor' and not scope.thread_visible(thread): continue
                if not scope.query_words.intersection(words(thread['description']+' '+thread['state'])): continue
            ids = set(thread['character_ids'])
            topic = bool(topic_words & words(thread['description'] + ' ' + thread['state']))
            # Sharing only the controlled actor is not enough.
            score = 60*topic + 25*bool(continuity_words & words(thread['description'] + ' ' + thread['state'])) + 35*bool(ids & (core - {scope.controlled_actor_id})) + 30*bool(ids & (mentioned-core))
            score += 70*semantic('threads', tid)
            if score:
                ranked_threads.append((score + thread['relevance']*10, tid))
        scope.thread_ids = [tid for _, tid in sorted(ranked_threads, key=lambda x: (-x[0], x[1]))[:6]]
        for tid in scope.thread_ids:
            for cid in state['threads'][tid]['character_ids']:
                scores[cid] = scores.get(cid, 0) + 35
                thread = state['threads'][tid]
                if words(thread['description']+' '+thread['state']) & (topic_words | continuity_words) or set(thread['character_ids']) & (core - {scope.controlled_actor_id}):
                    scope.structural_actor_ids.add(cid)
        scope.actor_scores = scores
        referenced = {cid for cid, score in scores.items() if score >= 25 and cid not in core}
        scope.referenced_actor_ids = referenced if event_scope else set(
            sorted(referenced, key=lambda cid: (-scores[cid], cid))[:12])
        scope.relevant_actor_ids = core | scope.referenced_actor_ids
        now = state['meta']['world_time']
        ranked_scheduled = []
        acting_scheduled = set()
        # A thread can still quote an old appointment long after the short
        # recency window expires. Retrieve its resolution alongside the plan.
        thread_terms = set()
        if version >= 11:
            for tid in scope.thread_ids:
                thread = state['threads'][tid]
                if camera['mode'] != 'actor' or scope.thread_visible(thread):
                    thread_terms.update(words(thread['state']))
            if thread_terms:
                for cid in scope.relevant_actor_ids:
                    thread_terms.difference_update(words(state['characters'].get(cid, {}).get('display_name', '')))
        for eid, event in state['scheduled_events'].items():
            due = scheduled_due(state, event)
            pending = event['status'] == 'pending'
            imminent = pending and due is not None and due <= now + 60
            linked = bool(set(event['character_ids']) & scope.relevant_actor_ids) or bool(event.get('location_id') and event['location_id'] in locations)
            terms = words(event['description'])
            topic = bool(topic_words & terms)
            historical = len(terms & thread_terms) if not pending and linked else 0
            if historical:
                scope.reason('scheduled_events', eid, 'THREAD_HISTORY')
            structural_link = bool(set(event['character_ids']) & scope.structural_actor_ids) or event.get('location_id') in structural_locations
            if pending and due is not None and due <= now and (structural_link or event.get('interrupts')):
                acting_scheduled.add(eid)
            recent_terminal = not pending and event.get('source_turn') is not None and state['meta']['turn_id']-event['source_turn'] <= 8
            recent_plan = (version >= 11 and pending
                           and bool(set(event['character_ids']) & core) and type(event.get('source_turn')) is int
                           and 0 <= state['meta']['turn_id'] - event['source_turn'] < 3)
            active_interval = pending and event.get('started_minute') is not None
            if historical or recent_plan or linked and (recent_terminal or active_interval) or (imminent and (linked or event.get('interrupts'))) or (linked and (topic or due is None)) or semantic('scheduled_events', eid):
                ranked_scheduled.append((100*imminent + 40*linked + 30*topic + min(60, 10*historical) + 55*recent_plan + 70*semantic('scheduled_events', eid), eid))
        ordered = [eid for _, eid in sorted(ranked_scheduled, key=lambda x: (-x[0], x[1]))]
        if version >= 11:
            # Keep completed appointments available for recall, without letting
            # years of matches on a participant's name crowd out live plans.
            live = [eid for eid in ordered if state['scheduled_events'][eid]['status']=='pending']
            past = [eid for eid in ordered if state['scheduled_events'][eid]['status']!='pending']
            ordered = live + past[:4]
        scope.scheduled_event_ids = ordered[:12]
        scope.acting_scheduled_event_ids = acting_scheduled & set(scope.scheduled_event_ids)
        for eid in scope.scheduled_event_ids:
            event = state['scheduled_events'][eid]
            if event.get('location_id') and (version < 11 or event['status']=='pending'):
                locations.add(event['location_id'])
        thread_text = '\n'.join(state['threads'][tid]['description'] + ' ' + state['threads'][tid]['state'] for tid in scope.thread_ids)
        for lid, location in state['locations'].items():
            if mentions(thread_text, location_aliases(location)): locations.add(lid)
        # Imminent arrivals are referenced, never physically present or remote yet.
        for eid in scope.scheduled_event_ids:
            event = state['scheduled_events'][eid]
            if event['status'] == 'pending' and scheduled_due(state, event) is not None and scheduled_due(state, event) <= now + 60:
                scope.referenced_actor_ids.update(set(event['character_ids']) - core)
        # Director due actions are personalized output requests, not presence.
        for eid in scope.scheduled_event_ids:
            event = state['scheduled_events'][eid]
            if eid in acting_scheduled:
                scope.active_actor_ids.update(set(event['character_ids']) - scope.present_actor_ids - scope.remote_actor_ids - scope.observed_actor_ids)
                for cid in event['character_ids']: scope.reason('characters', cid, 'SCHEDULED')
        core |= scope.active_actor_ids
        scope.referenced_actor_ids -= core
        scope.relevant_actor_ids = core | scope.referenced_actor_ids
        from backend.runtime_v3.residence import select_social_ids
        social = select_social_ids(state, scope.relevant_actor_ids, query)
        scope.residence_ids, scope.role_ids, scope.organization_ids = (
            social['residences'], social['roles'], social['organizations'])
        locations.update(state['residences'][rid]['location_id'] for rid in scope.residence_ids)
        locations.update(lid for oid in scope.organization_ids for lid in state['organizations'][oid]['location_ids'])
        locations.update(state['characters'][cid]['location_id'] for cid in (scope.relevant_actor_ids if completed_narrative is not None else scope.observed_actor_ids)
                         if state['characters'][cid]['location_id'] is not None)
        # Structural ancestors do not change participant/actor relevance or Knowledge.
        for lid in list(locations):
            parent = state['locations'][lid].get('parent_id')
            while parent and parent not in locations:
                locations.add(parent); parent = state['locations'][parent].get('parent_id')
        scope.location_ids = sorted(locations)
        location_words = set().union(*(words(state['locations'][lid]['name']) for lid in locations)) if locations else set()
        event_facts = set().union(*(string_ids(e.get('fact_ids')) for e in recent))
        # Sources of recent actions are causal context. A matching word in
        # an older event is a retrieval signal, not a mandatory dependency.
        source_facts = event_facts.copy()
        from backend.runtime_v3.knowledge import slot, CURRENT
        knowledge_actors = scope.relevant_actor_ids if completed_narrative is not None else core
        recent_beliefs, accessible = set(), set()
        distinct_beliefs = {}
        if version >= 11:
            viewpoint = scope.pov_actor_id or scope.controlled_actor_id
            interlocutors = (scope.present_actor_ids | scope.remote_actor_ids) - {viewpoint}
            if scope.pov_actor_id:
                # The viewpoint may be outside the physical cast. Looking
                # through that person's eyes does not make them an actor here.
                knowledge_actors = knowledge_actors | {scope.pov_actor_id}
            for row in state['knowledge'].values():
                if row['actor_id'] not in knowledge_actors or row['status'] not in CURRENT: continue
                accessible.add(row['fact_id'])
                turn = row.get('source_turn')
                if type(turn) is int and 0 <= state['meta']['turn_id'] - turn < 3:
                    recent_beliefs.add(row['fact_id'])
                if (completed_narrative is None and viewpoint and row['actor_id'] in interlocutors
                        and type(turn) is int and 0 <= state['meta']['turn_id'] - turn < 12
                        and state['knowledge'].get(viewpoint+':'+row['fact_id'],{}).get('status') not in CURRENT):
                    distinct_beliefs.setdefault(row['actor_id'], []).append((turn,row['fact_id']))
            # Recall the facts of a named event even when its description
            # and the propositions the witnesses learned use different words.
            query_ids = query.casefold() if event_scope else ''
            for event in events:
                if string_ids(event.get('fact_ids')) and words(event['text']) & scope.query_words:
                    event_facts.update(string_ids(event['fact_ids']) & accessible)
                if (query_ids and isinstance(event.get('id'), str) and event['id'].casefold() in query_ids
                        and mentions(query, [event['id']])):
                    source_facts.update(string_ids(event.get('fact_ids')))
        # A follow-up question can have a different dominant topic from
        # the previous scene. Reward multiple shared terms in both turns.
        repeated = (recall_terms(scope.query_words) & recall_terms(continuity_words)
                    if version >= 11 and completed_narrative is None else set())
        # A change of POV can otherwise bury a scene partner's latest news
        # under dozens of shared memories. Keep the existing 24-fact budget.
        echoes = report_echoes(state, events) if version >= 11 and completed_narrative is None else {}
        unique_news = sorted((entry for rows in distinct_beliefs.values()
                              for entry in sorted({(turn, echoes.get(fid, fid)) for turn, fid in rows},
                                                  reverse=True)[:2]), reverse=True)
        partner_facts = {fid for _,fid in unique_news[:4]}
        # A vector match or event link may point at the less detailed copy.
        fact_similarity = {}
        for (kind, fid), score in scope.semantic_scores.items():
            if kind == 'facts':
                key = echoes.get(fid, fid)
                fact_similarity[key] = max(score, fact_similarity.get(key, 0))
        event_facts.update(echoes[fid] for fid in echoes if fid in event_facts)
        # A long action often mentions several common things before asking
        # about one particular memory. Rank explicit, uncommon query terms
        # independently of motivation/context matches and semantic retrieval.
        fact_terms = {fid:words(f['text']) for fid,f in state['facts'].items() if fid not in echoes}
        frequency = Counter()
        if version >= 11:
            for fid, terms in fact_terms.items():
                if camera['mode'] != 'actor' or fid in accessible or state['facts'][fid].get('visibility') != 'secret':
                    frequency.update(terms & scope.query_words)
        for fid, text_words in fact_terms.items():
            fact = state['facts'][fid]
            ids = set(fact['character_ids'])
            score = 100*bool(text_words & topic_words) + 60*(fid in event_facts) + 35*bool(text_words & continuity_words)
            if frequency:
                score += min(200, sum(round(160 / frequency[t]**0.5) for t in text_words & frequency.keys()))
            score += 40*bool(text_words & location_words) + 30*bool(ids & (scope.structural_actor_ids - core))
            score += 25*(len(ids & core) >= 2)
            score += 80*fact_similarity.get(fid, 0)
            if len(repeated) >= 2 and len(repeated & recall_terms(text_words)) >= 2:
                score += 100
                scope.reason('facts', fid, 'CONTINUITY')
            if fid in recent_beliefs:
                score += 55
                scope.reason('facts', fid, 'RECENT_KNOWLEDGE')
            if fid in partner_facts:
                score += 100
                scope.reason('facts', fid, 'RECENT_KNOWLEDGE')
            if score: scope.fact_scores[fid] = score
        ranked = sorted(scope.fact_scores, key=lambda fid: (-scope.fact_scores[fid], fid))
        if version >= 11 and camera['mode']=='actor':
            # Hidden records must not consume the shortlist before the context
            # builder applies its final per-domain visibility checks.
            ranked.sort(key=lambda fid: state['facts'][fid].get('visibility')=='secret' and fid not in accessible)
        # High topical/causal facts are mandatory; bounded lower-relevance support.
        scope.fact_ids = ranked[:24]
        if version >= 11 and len(ranked) > 24 and completed_narrative is None:
            # One incidental shared word can otherwise outrank every vector
            # match. Reserve up to four of the same 24 slots for usable hits.
            eligible = [fid for fid in ranked if fact_similarity.get(fid) and (
                camera['mode'] != 'actor' or state['facts'][fid].get('visibility') != 'secret' or fid in accessible)]
            top = set(sorted(eligible, key=lambda fid: -fact_similarity[fid])[:4]) | partner_facts
            if viewpoint:
                top.update(earlier_memories(state, viewpoint, scope.query_words, fact_terms, scope.fact_scores))
            companions = related_testimony(state, knowledge_actors, ranked, scope.query_words, fact_terms)
            for fid in sorted(companions):
                if fid not in scope.fact_scores:
                    scope.fact_scores[fid] = 1
                    ranked.append(fid)
            top.update(companions)
            if top.difference(scope.fact_ids):
                leading = [fid for fid in scope.fact_ids if fid not in top][:24-len(top)]
                keep = top.union(leading)
                scope.fact_ids = [fid for fid in ranked if fid in keep]
        if event_scope:
            # Keep source assertions that identify the involved actors, their forms,
            # genealogy and recent causes, even when their prose shares no words.
            from backend.runtime_v3.nature import identity_facts
            required = identity_facts(state, scope.relevant_actor_ids) | source_facts
            required.update(fid for fid in state['facts'] if mentions(query, [fid]))
            for edge in state['objective_relations'].values():
                if {edge['source_id'], edge['target_id']} & scope.relevant_actor_ids:
                    required.update([edge.get('fact_id'), edge.get('closure_fact_id')])
            for fid in sorted(required.intersection(state['facts'])):
                scope.reason('facts', fid, 'CANON_REFERENCE')
                scope.fact_scores[fid] = max(100, scope.fact_scores.get(fid, 0))
                if fid not in scope.fact_ids:
                    scope.fact_ids.append(fid)
        # One hop: identify actors attached to retrieved facts, without expanding
        # back into their other facts, relationships or knowledge.
        neighbors = sorted({cid for fid in scope.fact_ids if fact_similarity.get(fid) for cid in state['facts'][fid]['character_ids']} - core)[:6]
        scope.referenced_actor_ids.update(neighbors)
        scope.relevant_actor_ids |= set(neighbors)
        facts = set(scope.fact_ids)
        selected_slots = {slot(state['facts'][fid]) for fid in facts} - {None}
        replacements = {row.get('replaced_by') for row in state['knowledge'].values()
                        if row['actor_id'] in knowledge_actors and row['fact_id'] in facts}
        replacements.discard(None)
        candidates = [(key, row) for key, row in state['knowledge'].items()
                      if row['actor_id'] in knowledge_actors
                      and (row['status'] in CURRENT | {'unknown'} or completed_narrative is not None)
                      and (row['fact_id'] in facts or row['fact_id'] in replacements or slot(state['facts'][row['fact_id']]) in selected_slots)]
        if version >= 11:
            candidates.sort(key=lambda pair: (pair[1]['status'] not in CURRENT,
                -scope.fact_scores.get(pair[1]['fact_id'], 0),
                pair[1]['actor_id'] != scope.pov_actor_id, pair[0]))
        else:
            candidates.sort(key=lambda pair: (pair[1]['status'] not in CURRENT,
                pair[1]['actor_id'] != scope.controlled_actor_id,
                -scope.fact_scores.get(pair[1]['fact_id'], 0), pair[0]))
        if version >= 11 and completed_narrative is None:
            # Budget the propositions, never a partial audience. A third
            # witness used to displace the recipients of later selected facts.
            linked = facts | {row['fact_id'] for _, row in candidates[:48]}
            candidates = [(key, row) for key, row in candidates if row['fact_id'] in linked]
            sources = {row.get('source_event_id') for _, row in candidates}
            sources.discard(None)
            scope.knowledge_minutes = {e['id']:e['minute'] for e in events
                                       if e.get('id') in sources and type(e.get('minute')) is int}
        elif not event_scope:
            candidates = candidates[:48]
        scope.knowledge_ids = [key for key, _ in candidates]
        # Include the immutable content of an old belief even when retrieval
        # primarily selected the newer world assertion in the same slot.
        for _, row in candidates:
            if row['fact_id'] not in facts:
                scope.fact_ids.append(row['fact_id']); facts.add(row['fact_id'])
                scope.fact_scores.setdefault(row['fact_id'], 100)
                scope.reason('facts', row['fact_id'], 'KNOWLEDGE_BOUNDARY')
        scope.relationship_pairs = [key for key, r in state['relationships'].items()
                                    if r['source_id'] in scope.relevant_actor_ids and r['target_id'] in scope.relevant_actor_ids
                                    and (event_scope or r['source_id'] in core or r['target_id'] in core)]
        if version < 11:
            # Current prompts rank after applying the POV and channel filters.
            from backend.runtime_v3.history_selector import HistorySelector
            scope.history_events = HistorySelector(state, world_history).select_scope(scope, 2400)
            scope.event_ids = [e['id'] for e in scope.history_events if isinstance(e.get('id'), str)]
        for cid in scope.relevant_actor_ids:
            if cid in scope.present_actor_ids: scope.reason('characters', cid, 'PRESENT')
            if cid in scope.observed_actor_ids: scope.reason('characters', cid, 'OBSERVED_BOUNDARY')
            if cid in scope.remote_actor_ids: scope.reason('characters', cid, 'REMOTE')
            if cid in scope.active_actor_ids: scope.reason('characters', cid, 'ACTIVE_NARRATIVE')
            if mentions(query, names.get(cid, [])): scope.reason('characters', cid, 'EXPLICIT_MENTION')
            if event_scope and completed_narrative and mentions(completed_narrative, names.get(cid, [])):
                scope.reason('characters', cid, 'NARRATED_ACTOR')
            if any(mentions(v.get('assistant_text', ''), names.get(cid, [])) for v in recent_views[-3:]): scope.reason('characters', cid, 'CONTINUITY')
            if mentions(motivations, names.get(cid, [])): scope.reason('characters', cid, 'MOTIVATION')
            if any(cid in state['threads'][tid]['character_ids'] for tid in scope.thread_ids): scope.reason('characters', cid, 'THREAD')
        for fid in scope.fact_ids:
            text_words = words(state['facts'][fid]['text'])
            if text_words & topic_words: scope.reason('facts', fid, 'TOPIC')
            if text_words & continuity_words: scope.reason('facts', fid, 'CONTINUITY')
            if fid in event_facts: scope.reason('facts', fid, 'HISTORY')
            if not scope.selection_reasons.get(('facts', fid)): scope.reason('facts', fid, 'RELATIONSHIP')
        for kind, ids, reason in [('locations', scope.location_ids, 'SCENE'), ('threads', scope.thread_ids, 'THREAD'),
                ('scheduled_events', scope.scheduled_event_ids, 'SCHEDULED'), ('history_events', scope.event_ids, 'HISTORY'),
                ('relationships', scope.relationship_pairs, 'RELATIONSHIP'), ('knowledge', scope.knowledge_ids, 'KNOWLEDGE_BOUNDARY')]:
            for eid in ids: scope.reason(kind, eid, reason)
        return scope
