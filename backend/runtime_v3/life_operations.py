"""Expand compact Extraction/10 operations into the existing phase and profile domains."""
from backend.runtime_v3.models import identity, fatal


def wire_schema(props, version):
    ids = dict(type='array', items=dict(type='string', minLength=1), minItems=1, maxItems=16, uniqueItems=True)
    for name in ('residence_changes', 'role_changes', 'social_relation_changes'):
        item = props[name]['items']
        item['required'] = []
        if version >= 11:
            item['properties']['perceived_by'] = dict(type='array', items=dict(type='string'), maxItems=64)
        if name == 'social_relation_changes':
            item['properties']['kind']['enum'] = [*item['properties']['kind']['enum'], 'divorce']
        else:
            replaces = item['properties']['replaces']
            item['properties']['replaces'] = {'oneOf':[replaces, {'const':'current'}]}
        if name == 'residence_changes':
            item['properties']['actor_ids'] = ids
    experience = props['development_evidence']['items']['properties']
    if version >= 11:
        props['role_changes']['items']['properties']['already_active'] = dict(type='boolean')
        props['condition_changes']['items']['properties']['perceived_by'] = dict(
            type='array', items=dict(type='string'), maxItems=64)
        experience['actor_id']['description'] = 'Владелец собственного опыта или поведения; наблюдатели перечислены в perceived_by.'
        experience['meaning'] = dict(experience['meaning'], maxLength=1000)
        experience['kind']['description'] = (
            'behavior — совершённое действие, для героя из ввода игрока. '
            'experience — пережитое событие. turning_point — поворотный поступок.')
    experience['theme'] = dict(type='string', minLength=1, maxLength=100)
    experience['develops'] = dict(type='object', additionalProperties=False, required=['field','text'],
        properties=dict(field=dict(enum=['habits','traits','communication','preferences','strengths','weaknesses',
                                         'fears','temperament','value']), text=dict(type='string',minLength=1,maxLength=300)))


def phase_changes(records, state, turn_id, namespace, version=10, warnings=None):
    for name, collection in [('residence_changes','residences'), ('role_changes','roles'),
                             ('social_relation_changes','objective_relations')]:
        phases = []
        for i, source in enumerate(records[name]):
            def reject(message):
                fatal(message, 'life_phase_ambiguous', section=name, index=i)
            actors = source.get('actor_ids')
            if actors and ('actor_id' in source or 'id' in source and len(actors)>1):
                reject('Для общего переезда укажи участников без ID отдельной фазы.')
            for actor in actors or [source.get('actor_id')]:
                row = dict(source)
                row.pop('actor_ids', None)
                if actor is not None:
                    row['actor_id'] = actor
                if (version >= 11 and collection == 'roles'
                        and row.get('id') not in state['roles'] and not row.get('replaces')
                        and not row.get('fact_id') and not row.get('closure_fact_id')):
                    # The active role has a unique domain key. A seasonal
                    # note can come with a fresh local ID for the same job.
                    matches = [r for r in state['roles'].values() if r['status'] == 'active'
                               and all(row.get(k) == r.get(k) for k in
                                       ('actor_id','title','kind','field','organization_id'))]
                    if len(matches) == 1 and not any(
                            change.get('id') == matches[0]['id'] for change in records[name]):
                        row['id'] = matches[0]['id']
                        if warnings is not None:
                            warnings.append(dict(section=name, index=i, code='active_role_bound',
                                                 action='reuse_phase', entity=row['id']))
                if version >= 11 and name == 'social_relation_changes' and row.get('status', 'active') == 'active':
                    old = state[collection].get(row.get('id'))
                    # A proposal or wedding may quote the ID of the couple's
                    # previous phase. Preserve its identity, dates and fact.
                    if (old and old['status']=='active' and 'fact_id' not in row and 'closure_fact_id' not in row
                            and (old['kind'],row.get('kind')) in {
                                ('partner','engaged'), ('partner','spouse'), ('engaged','spouse')}
                            and {row.get('source_id'),row.get('target_id')} == {old['source_id'],old['target_id']}):
                        del row['id']
                        if warnings is not None:
                            warnings.append(dict(section=name, index=i, code='relation_phase_id_reused',
                                                 action='new_phase', previous_id=old['id']))
                if name == 'social_relation_changes' and row.get('kind') == 'divorce':
                    pair = {row.get('source_id'),row.get('target_id')}
                    matches = [r['id'] for r in state[collection].values() if r['kind']=='spouse' and
                               r['status']=='active' and {r['source_id'],r['target_id']}==pair]
                    if len(matches)!=1 or row.get('id',matches[0])!=matches[0]:
                        reject('Не найден действующий брак указанной пары.')
                    row.update(id=matches[0], kind='spouse', status='closed', outcome='divorced')
                if row.get('replaces') == 'current':
                    prior = [r['id'] for r in state[collection].values() if r['actor_id']==actor and
                             r['status']=='active' and (collection=='residences' or r['kind']==row.get('kind'))]
                    if len(prior)>1:
                        if (version < 11 or collection != 'residences' or row.get('status','active') != 'active'
                                or not row.get('location_id') or row.get('id') in state[collection]):
                            reject('При нескольких действующих фазах укажи точные ID для замены.')
                        # The new residence is explicit. Several older addresses
                        # can coexist, so do not close any without a specific ID.
                        if warnings is not None:
                            warnings.append(dict(section=name, index=i, code='ambiguous_previous_residence',
                                                 action='keep_previous', previous_ids=prior))
                        prior = []
                    if version >= 11 and row.get('status') == 'closed' and prior == [row.get('id')]:
                        row.pop('replaces')  # Closing the sole current phase already names it.
                    else:
                        row['replaces'] = prior
                if 'id' not in row:
                    if row.get('status')=='closed':
                        reject('Для закрытия укажи действующую фазу.')
                    row['id'] = identity('phase', namespace, turn_id, collection, actor,
                        row.get('source_id'),row.get('target_id'),row.get('kind'),row.get('location_id'),
                        row.get('title'),row.get('organization_id'))
                phases.append(row)
        records[name] = phases


def bind_phase_observers(records, state, turn_id, namespace, order, warnings):
    """Use the same private fact for the phase transition and its actual recipients."""
    actors = set(state['characters']) | {row['id'] for row in records['promotions']}
    for section, collection in (('role_changes', 'roles'), ('residence_changes', 'residences'),
                                ('condition_changes', 'conditions'),
                                ('social_relation_changes', 'objective_relations')):
        for index, row in enumerate(records[section]):
            observers = row.pop('perceived_by', [])
            recipients = list(dict.fromkeys(cid for cid in observers if cid in actors))
            if set(observers) - actors:
                warnings.append(dict(section=section, index=index, code='invalid_phase_recipient',
                                     action='omit_invalid_recipients'))
            previous = state[collection].get(row['id'], {})
            if collection == 'conditions':
                # Observing a recovery does not disclose the original diagnosis.
                actor = row.get('actor_id', previous.get('actor_id'))
                if not recipients or actor not in actors:
                    continue
                text = row.get('evidence') or row.get('description')
                if not text:
                    continue
                fid = row.get('fact_id')
                if not fid:
                    fid = row['fact_id'] = identity('condition-fact', namespace, turn_id, row['id'], index)
                    records['facts'].append(dict(id=fid, text=text, character_ids=[actor], visibility='secret'))
                records['information_events'].append(dict(
                    id=identity('condition-notice', namespace, turn_id, row['id'], index),
                    text=text, source_actor_id=None, medium='discovery', order=order+1,
                    claims=[dict(fact_id=fid, perceived_by=recipients, assertion='observation', status='known')]))
                continue
            # A new circumstance of the same job does not rewrite its opening
            # or confer knowledge of the opening fact on today's listeners.
            if (collection == 'roles' and previous.get('status') == 'active'
                    and row.get('status', 'active') == 'active' and not row.get('replaces')
                    and row.get('context') and row['context'] != previous.get('context')
                    and all(row.get(k, previous.get(k)) == previous.get(k)
                            for k in ('actor_id','title','kind','field','organization_id','fact_id'))):
                note = row.pop('context')
                fid = identity('role-note', namespace, turn_id, row['id'], index)
                records['facts'].append(dict(id=fid, text=note, character_ids=[previous['actor_id']],
                                             visibility='secret'))
                if recipients:
                    records['information_events'].append(dict(
                        id=identity('role-notice', fid), text=note, source_actor_id=None,
                        medium='discovery', order=order+1,
                        claims=[dict(fact_id=fid, perceived_by=recipients, assertion='observation', status='known')]))
                warnings.append(dict(section=section, index=index, code='active_role_note', action='record_separately'))
                continue
            phase = {**previous, **row}
            closed = phase.get('status') == 'closed'
            link = 'closure_fact_id' if closed else 'fact_id'
            fid = phase.get(link)
            # An already established unlinked opening is historical; never change its identity.
            if previous and not closed and not fid:
                continue
            affected = ([phase.get('source_id'), phase.get('target_id')] if collection == 'objective_relations'
                        else [phase.get('actor_id')])
            if any(cid not in actors for cid in affected):
                continue  # The phase owner diagnoses an invalid identity.
            label = phase.get('title') or phase.get('kind')
            if collection == 'residences':
                location = phase.get('location_id')
                label = state['locations'].get(location, {}).get('name') or location
            names = ', '.join(state['characters'].get(cid, {}).get('display_name') or cid for cid in affected)
            text = f"{names} — {label} ({'завершено' if closed else 'установлено'})."
            if not fid:
                fid = row[link] = identity('phase-fact', namespace, turn_id, collection, row['id'], link)
                records['facts'].append(dict(id=fid, text=text, character_ids=affected, visibility='secret'))
            if recipients:
                records['information_events'].append(dict(
                    id=identity('phase-notice', namespace, turn_id, collection, row['id'], link),
                    text=text, source_actor_id=None, medium='discovery', order=order+1,
                    claims=[dict(fact_id=fid, perceived_by=recipients, assertion='observation', status='known')]))


def consolidate_experience(records, state, turn_id, namespace):
    for row in records['development_evidence']:
        change = row.pop('develops', None)
        theme = row.get('theme')
        if not (change and theme):
            continue
        cid = row['actor_id']
        actor = state['characters'].get(cid, {})
        profile = actor.get('personality') or {}
        recent = {entry.get('source_period') or entry['source_turn']:entry['id'] for entry in profile.get('evidence', {}).values()
                  if entry.get('theme')==theme and (entry.get('source_period') or entry['source_turn'] != turn_id)}
        if len(recent)<2:
            continue
        reference = row.setdefault('id', identity('experience', namespace, turn_id, cid, row['meaning']))
        field = change['field']
        item_id = identity('profile', cid, theme, field)
        values = field == 'value'
        old = ((actor.get('values') or {}) if values else profile.get('items', {})).get(item_id)
        if old and old.get('text') == change['text']:
            continue
        op = dict(item_id=item_id, text=change['text'], operation='refine' if old else 'establish')
        # Full meaning is already attached to the supporting experience.
        rationale = row['meaning'] if len(row['meaning']) <= 600 else theme
        common = dict(actor_id=cid, rationale=rationale, evidence_ids=[*list(recent.values())[-7:],reference])
        if values:
            records['value_deltas'].append(dict(common, **op, basis='sustained_behavior'))
        else:
            records['personality_deltas'].append(dict(common, developmental_fit='established_capability',
                                                       operations=[dict(op,field=field)]))
