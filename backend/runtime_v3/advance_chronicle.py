"""Player-visible chronicle of one immutable interval. No narrative interpretation."""
from backend.runtime_v3 import appearance, dossier, personality, portraits
from backend.runtime_v3.birth_identity import is_game_birth
from backend.runtime_v3.calendar import calendar_label, profile_of
from backend.runtime_v3.kinship import visible_name, visible_relations
from backend.runtime_v3.residence import visible_social_state
from backend.runtime_v3.life import FAMILY
from backend.runtime_v3.lifecycle import active_texts
from backend.runtime_v3.remote import authored_record_visible
from backend.runtime_v3.reproduction import known_birth
from backend.runtime_v3.secrets import visible_fact_ids
from backend.runtime_v3.models import identity

DIMENSIONS = dict(trust='Доверие', affection='Привязанность', attraction='Влечение', respect='Уважение',
                  jealousy='Ревность', fear='Страх', irritation='Раздражение')
RELATIONS = dict(spouse='Брак', partner='Партнёрство', engaged='Помолвка', parent='Родительство',
                 adoptive_parent='Усыновление', guardian='Опека', foster_parent='Приёмная семья',
                 step_parent='Сводная семья', sibling='Братья и сёстры', contact='Знакомство',
                 friend='Дружба', close_friend='Близкая дружба', coworker='Коллеги')
STATUS = dict(active='Действует', closed='Завершено', resolved='Завершено', cancelled='Отменено',
              unknown_outcome='Исход неизвестен', dead='Умер', missing='Пропал', alive='Жив',
              blocked='Приостановлено', completed='Выполнено', retired='В прошлом',
              failed='Не выполнено', superseded='Заменено', expired='Истекло')
STAGES = dict(infant='Младенчество', child='Детство', adolescent='Подростковый возраст',
              adult='Взрослый возраст', unknown='Не установлен')
FIELDS = {'Внешность': 'Внешность', 'Интересы': 'Личность', 'Ценности': 'Ценности',
          **{label: 'Личность' for label in personality.CARD_FIELDS.values()}}


def observer(state):
    return state['camera'].get('pov_actor_id') or state['camera'].get('controlled_actor_id')


def character_side(state, card, actor):
    cid = card['id']
    person = state['characters'][cid]
    profile = appearance.project_card(personality.project_card(card, person, state=state, observer=actor), state, actor)
    from backend.runtime_v3.nature import project_card, displayed_age
    profile = project_card(state,profile,actor)
    fields = {k: profile['fields'][k] for k in FIELDS if profile['fields'].get(k)}
    if not fields.get('Внешность') and profile['fields'].get('Исходное описание внешности'):
        fields['Внешность'] = profile['fields']['Исходное описание внешности']
    detail = dossier.details(state, cid)
    age = None
    if appearance.visual_fields_disclosed(state, cid, actor, ('Возраст',)):
        age = detail['age_at_death'] if detail['life_status'] == 'dead' else displayed_age(state, person, actor)
    if cid == actor:
        goals = [r for r in person['goals'] if authored_record_visible(state, r, actor)]
        fields.update({'Цели': '\n'.join(active_texts(goals)), 'Самочувствие': person['physical_state']})
    fields['Здоровье'] = '\n'.join(sorted(r['description'] for r in detail['conditions'] if r['status'] == 'active'))
    if detail['life_status'] in STATUS:
        fields['Статус'] = STATUS[detail['life_status']]
    return dict(name=visible_name(state, cid, actor, card['name']), age=age, **portraits.projection(state, cid)), fields


def social_fields(state, cards, actor):
    """Group authorized phases once per boundary; a secret closure stays active."""
    fields = {cid: {} for cid in cards}
    phases = visible_social_state(state, actor, set(cards))
    for section, rows in phases.items():
        for row in rows:
            if row['certainty'] != 'known' or row['status'] != 'active':
                continue
            label = 'Жильё' if section == 'residences' else (
                'Образование' if row['kind'] in ('education', 'training') else 'Карьера')
            text = ' · '.join(filter(None, (row['label'], row.get('organization'))))
            fields[row['actor_id']].setdefault(label, []).append(text)
    for row in visible_relations(state, actor):
        source, target = row['source_id'], row['target_id']
        if row['certainty'] != 'known' or row['status'] != 'active' or source not in cards or target not in cards:
            continue
        label = 'Семья' if row['kind'] in FAMILY else 'Отношения'
        for cid, other in ((source, target), (target, source)):
            name = visible_name(state, other, actor, cards[other]['name'])
            fields[cid].setdefault(label, []).append(f"{RELATIONS[row['kind']]} · {name}")
    for rel in state['relationships'].values():
        target = rel['target_id']
        if rel['source_id'] != actor or actor not in cards or target not in cards:
            continue
        name = visible_name(state, target, actor, cards[target]['name'])
        parts = [f"{DIMENSIONS[k]} {v:g}" for k, v in rel['dimensions'].items() if k in DIMENSIONS]
        if rel.get('context'):
            parts.append(rel['context'])
        if parts:
            fields[actor].setdefault('Отношения', []).append(name + ' · ' + ', '.join(parts))
    return {cid: {label: '\n'.join(sorted(values)) for label, values in groups.items()}
            for cid, groups in fields.items()}


def transition_changes(change, state, actor, known, events):
    """Only a domain's visible outcome, never its private evidence or rationale."""
    kind, cid = change.get('kind'), change.get('entity')
    old, new = change.get('before') or {}, change.get('after') or {}
    if not isinstance(new, dict) or not isinstance(old, dict):
        return
    def emit(category, label, ids, before, after):
        return dict(category=category, label=label, actors=ids, before=before, after=after)

    if kind in ('roles', 'residences', 'organizations', 'objective_relations', 'social_relation_changes', 'condition_changes'):
        if new.get('fact_id') not in known and not (
                kind == 'condition_changes' and not new.get('fact_id') and new.get('actor_id') == actor):
            return
        if new.get('status') == 'closed' and new.get('closure_fact_id') not in known:
            return
        if kind == 'roles':
            category = 'Образование' if new['kind'] in ('education', 'training') else 'Карьера'
            label, ids = new['title'], [new['actor_id']]
        elif kind == 'residences':
            category, label, ids = 'Жильё', state['locations'][new['location_id']]['name'], [new['actor_id']]
        elif kind == 'organizations':
            category, ids = 'Мир', []
            label = new['name_history'][0]['previous'] if new.get('name_history') else new['name']
            for rename in new.get('name_history', []):
                if rename.get('fact_id') in known:
                    label = rename['current']
                    if rename not in old.get('name_history', []):
                        yield emit(category, 'Название организации', ids, rename['previous'], label)
        elif kind == 'condition_changes':
            category, label, ids = 'Здоровье', new['description'], [new['actor_id']]
        else:
            category = 'Семья' if new['kind'] in FAMILY else 'Отношения'
            label, ids = RELATIONS[new['kind']], [new['source_id'], new['target_id']]
        yield emit(category, label, ids, STATUS.get(old.get('status')), STATUS.get(new.get('status')))
    elif kind == 'life_changes':
        if cid == actor or new.get('life_fact_id') in known:
            yield emit('Персонажи', 'Статус', [cid], STATUS.get(old.get('life_status')), STATUS.get(new.get('life_status')))
        for phase in new.get('name_history', []):
            if phase not in old.get('name_history', []) and (cid == actor or phase.get('fact_id') in known):
                yield emit('Персонажи', 'Имя', [cid], phase['previous'], phase['current'])
    elif kind == 'appearance_delta' and cid in state['characters']:
        if not appearance.visible(state, cid, change, actor):
            return
        prior = old.get('text') if appearance.visible(state, cid, old, actor) else None
        yield emit('Внешность', 'Внешность', [cid], prior, new.get('text'))
    elif kind in ('value_delta', 'personality_delta'):
        sources = change.get('sources', [])
        pairs = [(old, new)] if kind == 'value_delta' else [(old.get(k) or {}, v or {}) for k, v in new.items()]
        for prior, item in pairs:
            if not personality.visible_item(state, cid, item, actor):
                continue
            if not item and cid != actor and not (sources and all(actor in s.get('witnesses', []) for s in sources)):
                continue
            label = 'Ценности' if kind == 'value_delta' else personality.CARD_FIELDS.get((item or prior).get('field'), 'Характер')
            yield emit(FIELDS[label], label, [cid], prior.get('text') if personality.visible_item(state, cid, prior, actor) else None,
                       item.get('text') if item.get('status') != 'retired' else None)
    elif kind == 'motivation_transition' and (cid == actor or new.get('source_event_id') in events):
        if authored_record_visible(state, new, actor):
            label = {'goals':'Цель', 'intentions':'Намерение', 'obligations':'Обязательство'}.get(change.get('field'))
            if label:
                def motivation(row):
                    return ' · '.join(filter(None, (row.get('text'), STATUS.get(row.get('status'))))) or None
                prior_visible = (cid == actor or old.get('source_event_id') in events) and authored_record_visible(state, old, actor)
                yield emit('Цели', label, [cid], motivation(old) if prior_visible else None, motivation(new))
    elif kind == 'thread_observation' and change.get('actor_id') == actor and set(change.get('source_fact_ids', [])) <= known:
        thread = change['value']
        yield emit('Мир', thread['description'], thread.get('character_ids', []), None, thread.get('state') or STATUS.get(thread.get('status')))


def phone_entries(start_state, state, actor, known, cards, add):
    # A publication is testimony. Merely opening a chronicle cannot mark it as read.
    comm = state['meta']['communication']
    if comm.get('social'):
        from backend.runtime_v3.smartphone import activity, external_posts, read_domain
        from backend.runtime_v3.phone_listings import available, question_activity
        data = read_domain(state)
        previous = read_domain(start_state)
        external = external_posts(data)
        for key, article in data['articles'].items():
            if key not in previous['articles']:
                add(data['publications'][key]['minute'], 'Смартфон', 'Новость · ' + article['source'], [], after=article['title'])
        for app, section, label in [('events', 'listings', 'Афиша'), ('work', 'vacancies', 'Вакансия')]:
            if available(state, app):
                for key, listing in data[section].items():
                    if listing != previous[section].get(key):
                        add(listing['minute'], 'Смартфон', label, [], after=listing['title'])
        for reaction in activity(state, actor):
            if reaction.get('kind') in ('like', 'repost') and reaction['sequence'] > previous['sequence']:
                label = 'Отметка на публикации' if reaction['kind'] == 'like' else 'Репост публикации'
                add(reaction['minute'], 'Смартфон', label, [actor, reaction['author']])
        stamps = {r['sequence']:r['minute'] for section in ('questions', 'publications', 'reactions')
                  for r in data[section].values()}
        for seq, qid, label in question_activity(data, actor):
            if seq > previous['sequence'] and not data['questions'][qid]['hidden']:
                add(stamps.get(seq), 'Смартфон', label, [actor])
        prior = start_state['smartphone']['publications']
        for key, post in state['smartphone']['publications'].items():
            if key in prior:
                continue
            read = post['author'] == actor or identity('public_statement', key) in known
            if read:
                add(post['minute'], 'Смартфон', 'Публикация', [post['author']] if post['author'] else [], after=post['text'])
            elif (post['post_id'] or key) not in external and post['author'] in cards:
                add(post['minute'], 'Смартфон', 'Новая публикация в ленте', [post['author']])
    for key, message in state['remote_events'].items():
        if message == start_state['remote_events'].get(key) or message['channel'] not in ('TEXT_MESSAGE', 'VOICE_CALL'):
            continue
        if key in start_state['remote_events']:
            # Only a newly read incoming message is a new personal outcome.
            if actor == message['sender_id'] or actor in start_state['remote_events'][key]['read_by'] or actor not in message['read_by']:
                continue
        if actor == message['sender_id'] or actor in message['read_by']:
            add(message['world_time'] if key not in start_state['remote_events'] else None, 'Смартфон', 'Звонок' if message['channel'] == 'VOICE_CALL' else 'Сообщение',
                [actor], after=message['content'] or None)
        elif actor in message.get('delivered_to', []):
            add(message['world_time'], 'Смартфон', 'Доставлено сообщение' if message['channel'] == 'TEXT_MESSAGE' else 'Входящий звонок', [actor])


def compare_characters(start_state, state, old_cards, cards, timeline, actor, hero):
    involved = {cid for row in timeline for cid in row['actors']}
    old_social = social_fields(start_state, old_cards, actor)
    new_social = social_fields(state, cards, actor)
    people = []
    for cid, card in cards.items():
        if not actor and cid not in involved and cid != observer(state):
            continue
        had_card = cid in old_cards
        right, fields = character_side(state, card, actor)
        left, prior = character_side(start_state, old_cards[cid], actor) if had_card else (None, {})
        prior.update(old_social.get(cid, {}))
        fields.update(new_social[cid])
        changes = []
        for label in dict.fromkeys([*prior, *fields]):
            old, new = prior.get(label) or None, fields.get(label) or None
            if old == new:
                continue
            category = FIELDS.get(label, {'Статус':'Персонажи', 'Самочувствие':'Здоровье'}.get(label, label))
            # An unseen replacement can make a once-visible trait disappear from
            # a dossier projection. Its disappearance is not an observed change.
            if cid != actor and old and label in FIELDS and not any(
                    r['label'] == label and cid in r['actors'] for r in timeline):
                continue
            changes.append(dict(category=category, label=label, before=old, after=new))
        if not had_card:
            changes.insert(0, dict(category='Персонажи', label='Новый персонаж', before=None, after=right['name']))
        elif left['age'] != right['age'] and appearance.visual_fields_disclosed(state, cid, actor, ('Возраст',)):
            changes.insert(0, dict(category='Возраст', label='Возраст', before=left['age'], after=right['age']))
        if (had_card and portraits.authorized(start_state, cid) and portraits.authorized(state, cid)
                and (left.get('portrait') or left.get('procedural_portrait')) != (right.get('portrait') or right.get('procedural_portrait'))):
            changes.append(dict(category='Внешность', label='Портрет', before=None, after=None))
        if left and left['name'] != right['name']:
            changes.append(dict(category='Персонажи', label='Имя', before=left['name'], after=right['name']))
        if changes or cid in involved:
            people.append(dict(id=cid, name=right['name'], hero=cid == hero,
                               before=left, after=right, changes=changes))
    return sorted(people, key=lambda c: (not c['hero'], c['name']))


def build(before, after, batches, partial=False, current_facts=None):
    report = after['last_long_term_advance']
    start_state, state = before['world_state'], after['world_state']
    # POV supplies witnesses. Private dossiers, Knowledge and assets remain
    # governed by the controlled actor, including a camera with no actor.
    pov = observer(state)
    actor = state['camera']['controlled_actor_id']
    start = start_state['meta']['world_time']
    end = state['meta']['world_time']
    known = {k['fact_id'] for k in state['knowledge'].values() if k['actor_id'] == actor and k['status'] == 'known'}
    allowed = visible_fact_ids(state)
    if current_facts is not None:
        allowed &= current_facts
    known &= allowed
    public_facts = {fid for fid in allowed if fid in known or state['facts'][fid]['visibility'] == 'public'}
    cards = {c['id']: c for c in after['character_cards'] if c['id'] in state['characters'] and known_birth(state, c['id'], actor)}
    old_cards = {c['id']: c for c in before['character_cards'] if c['id'] in start_state['characters'] and known_birth(start_state, c['id'], actor)}
    events, timeline = {}, []
    dates = {}
    def date(minute):
        if minute not in dates:
            dates[minute] = calendar_label(state, minute)
        return dates[minute]

    def add(minute, category, label, actors, before=None, after=None, basis=None):
        if any(cid not in cards for cid in actors):
            return
        if type(minute) is not int:
            minute = None
        timeline.append(dict(minute=minute, date=date(minute) if minute is not None else None,
                             category=category, label=label, actors=list(dict.fromkeys(actors)),
                             before=before, after=after, basis=basis))

    for batch in batches:
        for event in batch.get('events', []):
            if (not isinstance(event.get('id'), str) or not isinstance(event.get('text'), str) or
                    any(not isinstance(event.get(k, []), list) or any(not isinstance(v, str) for v in event[k])
                        for k in ('participants', 'witnesses', 'fact_ids') if k in event)):
                partial = True
                continue
            if not pov or pov not in event.get('witnesses', []):
                continue
            if (not event.get('text') or event.get('remote_interaction_id') or
                not set(event.get('fact_ids', [])) <= public_facts or
                not set(event.get('participants', []) + event.get('witnesses', [])) <= cards.keys()):
                continue
            if event.get('id') and event['id'] not in events:
                events[event['id']] = event
                add(event.get('minute'), 'События', event['text'], event.get('participants', []))

    # New off-camera identities need a witnessed introduction or confirmed fact.
    # A stage/portrait receipt alone cannot introduce them by name.
    disclosed = set(old_cards) | {cid for event in events.values() for cid in event.get('participants', [])}
    disclosed.update(cid for fid in known for cid in state['facts'][fid]['character_ids'])
    disclosed.update(cid for cid in cards if is_game_birth(state, cid) or cid == actor)
    cards = {cid: card for cid, card in cards.items() if cid in disclosed}

    for batch in batches:
        changes = [c for c in batch.get('state_changes', []) if isinstance(c, dict)]
        period = next((c for c in changes if c.get('kind') == 'long_term_period'), {})
        observed_threads = {c.get('thread_id') for c in changes if c.get('kind') == 'thread_observation' and c.get('actor_id') == actor}
        for c in changes:
            try:
                refs = [c.get('source_event_id'), *(s.get('source_event_id') for s in c.get('sources', []))]
                basis = '\n'.join(dict.fromkeys(events[r]['text'] for r in refs if r in events)) or None
                prior_actor = c.get('before_characters', {}).get(actor) or {}
                next_actor = c.get('upserts', {}).get('characters', {}).get(actor) or {}
                if prior_actor and next_actor and prior_actor.get('physical_state') != next_actor.get('physical_state'):
                    add(c.get('minute'), 'Здоровье', 'Самочувствие', [actor],
                        prior_actor.get('physical_state') or None, next_actor.get('physical_state') or None)
                if c.get('kind') == 'developmental_stage' and c.get('entity') in cards and actor and appearance.visual_fields_disclosed(
                        state, c['entity'], actor, ('Возраст',)):
                    add(c.get('minute'), 'Возраст', 'Период жизни', [c['entity']], STAGES.get(c.get('before')), STAGES.get(c.get('after')))
                if c.get('kind') == 'thread_witness' and c.get('actor_id') == actor and c.get('source_event_id') in events:
                    tid = c['thread_id']
                    thread = next((r['upserts']['threads'][tid] for r in changes
                                   if tid in r.get('upserts', {}).get('threads', {})), None)
                    if tid not in observed_threads and thread and actor in (thread.get('discovered_by') or []):
                        add(c.get('minute'), 'Мир', thread['description'], thread['character_ids'], after=thread['state'])
                        observed_threads.add(tid)
                if c.get('kind') == 'process_due':
                    p = state['pregnancies'].get(c.get('entity'), {})
                    if p.get('fact_id') in known:
                        add(c.get('minute'), 'Семья', 'Наступил срок родов', [p['gestational_actor_id']])
                for row in transition_changes(c, state, actor, known, events):
                    if row['after'] != row['before']:
                        add(c.get('minute', period.get('end')), **row, basis=basis)
            except (KeyError, IndexError, AttributeError, TypeError, ValueError):
                # Historical batches predate typed domain receipts. A malformed
                # optional receipt must not invalidate the accepted transition.
                partial = True
        for move in batch.get('movements', []):
            source = events.get(move.get('source_event_id'), {})
            if not actor or (move.get('actor_id') != actor and not source):
                continue
            old = state['locations'].get(move.get('from_location_id'), {}).get('name')
            new = state['locations'].get(move.get('to_location_id'), {}).get('name')
            if old != new:
                add(move.get('minute', source.get('minute')), 'Мир', 'Перемещение', [move['actor_id']], old, new)
        for c in batch.get('relationship_changes', []):
            new = c.get('after') or {}
            refs = c.get('source_event_ids', [])
            if not actor or not new or not (new.get('source_id') == actor or c.get('player_observed') and refs and all(r in events for r in refs)):
                continue
            old = c.get('before') or {}
            ids = [new['source_id'], new['target_id']]
            minute = c.get('minute', next((events[r].get('minute') for r in refs if r in events), None))
            for key, value in new['dimensions'].items():
                prior = old.get('dimensions', {}).get(key)
                if key in DIMENSIONS and value != prior:
                    add(minute, 'Отношения', DIMENSIONS[key], ids, prior, value)
            if new.get('context') and new['context'] != old.get('context'):
                add(minute, 'Отношения', 'Отношение', ids, old.get('context') or None, new['context'])

    if actor and actor == pov and state['meta']['communication']['presentation'] == 'phone':
        phone_entries(start_state, state, actor, known, cards, add)

    # Knowledge can authorize a specific fact without authorizing its source scene.
    mentioned = {fid for event in events.values() for fid in event.get('fact_ids', [])}
    newly_known = (known & public_facts) - {k['fact_id'] for k in start_state['knowledge'].values()
                                         if k['actor_id'] == actor and k['status'] == 'known'}
    for batch in batches:
        minutes = {e.get('id'):e.get('minute') for e in batch.get('events', [])}
        for row in batch.get('knowledge_acquisitions', []):
            fid = row.get('fact_id')
            if row.get('actor_id') != actor or row.get('status') != 'known' or fid not in newly_known or fid in mentioned:
                continue
            fact = state['facts'][fid]
            if not fact.get('origin_remote_event_id'):
                add(minutes.get(row.get('source_event_id')), 'Мир', 'Стало известно', fact['character_ids'], after=fact['text'])
                mentioned.add(fid)
    people = compare_characters(start_state, state, old_cards, cards, timeline, actor, after['world_state']['camera']['controlled_actor_id'])
    timeline.sort(key=lambda r: (r['minute'] is None, r['minute'] or 0))
    reason = report.get('stop_reason')
    if report.get('interruption'):
        kind = report['interruption'].get('kind')
        reason = {'hero_decision':'decision', 'remote_call':'call', 'protagonist_required':'protagonist'}.get(kind, 'boundary')
    profile = profile_of(state)
    calendar = {k:profile[k] for k in ('system', 'month_names') if k in profile}
    unresolved = {r.get('reason') for r in report.get('unresolved', [])}
    from backend.runtime_v3.advance_wishes import public_results
    wish_results = public_results(report, state, known, events)
    return dict(version=1, **({'wishes':wish_results} if wish_results else {}), calendar=calendar, start=date(start), end=date(end), target=date(report['requested_target']),
                **({'failure': {k:report['failure'][k] for k in ('code', 'stage')}} if report.get('failure') else {}),
                **({'review_reason':report['review_reason']} if reason == 'story_review' and report.get('review_reason') else {}),
                stop=reason if reason in ('decision', 'budget', 'arrival_error', 'call', 'protagonist', 'boundary', 'story_review', 'provider_error') else None,
                intermediate=bool(end < report['requested_target'] or report.get('interruption') or report.get('pending_stages')
                                  or (report.get('chapter_contract') and not report.get('chapter'))),
                incomplete=partial, calendar_only=report.get('status') == 'calendar_only',
                rejected=bool((report.get('coverage') or {}).get('rejected_causes') or 'rejected' in unresolved),
                unattempted=bool(unresolved & {'budget', 'group_limit'}),
                unknown=bool(unresolved - {'budget', 'group_limit', 'rejected', 'player_decision', 'interrupted'}),
                people=people, timeline=timeline)
