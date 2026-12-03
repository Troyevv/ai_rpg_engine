"""Player-authored period directions and receipts for accepted outcomes on this branch."""
import json
import re
from typing import Literal, get_args

from pydantic import Field, ValidationError
from backend.runtime_v3.life import SYMMETRIC
from backend.runtime_v3.models import ObjectiveRelation, StrictModel, identity
from backend.runtime_v3.scope import actor_aliases, mentions


def threads(snapshot, text, *, ordered=False):
    cards = snapshot['character_cards']
    state = snapshot['world_state']
    aliases = {}
    owners = {}
    short_names = {'Софья': 'Соня', 'София': 'Соня', 'Илья': 'Илюша', 'Александр': 'Саша',
                   'Александра': 'Саша', 'Екатерина': 'Катя', 'Мария': 'Маша', 'Дмитрий': 'Дима'}
    for card in cards:
        cid = card['id']
        if cid not in state['characters']:
            continue
        from backend.runtime_v3.nature import project_card
        actor = state['characters'][cid]
        contextual = bool(actor.get('true_name_fact_id') or actor.get('public_identities'))
        card = project_card(state, card, state['camera']['controlled_actor_id'])
        known = [card['name'], *card.get('aliases', [])]
        if not contextual and actor.get('display_name'):
            known.append(actor['display_name'])
        known.extend(short_names[word] for word in set(' '.join(known).split()) if word in short_names)
        aliases[cid] = {form.casefold().replace('ё', 'е') for form in actor_aliases(dict(card, aliases=known), include_id=not contextual)}
        for form in aliases[cid]:
            owners.setdefault(form, set()).add(cid)
    lines = re.split(r'(?<=[.!?])\s+|[\r\n]+', text.strip())
    items = []
    for line in filter(str.strip, lines):
        actors = [cid for cid, forms in aliases.items()
                  if mentions(line.casefold().replace('ё','е'), [f for f in forms if len(owners[f]) == 1])]
        items.append(dict(id=f'w{len(items)+1}', text=line, actors=actors,
                          **({'follows':[w['id'] for w in items if set(w['actors']).intersection(actors)]} if ordered else {}),
                          start=state['meta']['world_time'], first_turn=state['meta']['turn_id']+1,
                          attempts=0, complete=False, proofs=[]))
    return items


class Evidence(StrictModel):
    kind: Literal['relation', 'residence', 'household', 'role', 'event']
    actor: str = ''
    target: str = ''
    co_residents: list[str] = Field(default_factory=list, max_length=32)
    value: str = ''


class Target(StrictModel):
    wish_id: str
    evidence: list[Evidence] = Field(min_length=1, max_length=12)


RELATION_KINDS = get_args(ObjectiveRelation.model_fields['kind'].annotation)


def bind_targets(items, rows, state):
    # An author's intended outcome is a verification target, never a world delta.
    by_id = {w['id']:w for w in items}
    for row in rows if isinstance(rows, list) else []:
        try:
            target = Target.model_validate(row)
        except ValidationError:
            continue
        item = by_id.get(target.wish_id)
        def valid(ref):
            if ref.actor not in state['characters'] or ref.kind == 'event':
                return False
            if ref.kind == 'relation':
                return ref.target in state['characters'] and ref.target != ref.actor and bool(ref.value)
            if ref.kind in ('residence', 'household'):
                return ref.target in state['locations'] and set(ref.co_residents) <= state['characters'].keys()
            return bool(ref.value)
        if not item or not all(valid(ref) for ref in target.evidence):
            continue
        if not item.get('targets'):
            # Keep the whole requested outcome even if a kind needs clarification.
            # Dropping it would allow a narrower wish_outcome to stand in for it.
            item['targets'] = [ref.model_dump() for ref in target.evidence]
            continue
        # Older plans could bind a relation kind that Runtime can never store.
        # Keep every other criterion and respect direction for asymmetric relations.
        for old in item['targets']:
            if old['kind'] == 'relation' and old['value'] not in RELATION_KINDS:
                kinds = {ref.value for ref in target.evidence if ref.kind == 'relation' and ref.value in RELATION_KINDS
                         and ((ref.actor, ref.target) == (old['actor'], old['target'])
                              or ref.value in SYMMETRIC and (ref.target, ref.actor) == (old['actor'], old['target']))}
                if len(kinds) == 1:
                    old['value'] = kinds.pop()


class Outcome(StrictModel):
    wish_id: str
    status: Literal['unfulfilled', 'partial', 'fulfilled']
    obstacle: Literal['deferred', 'declined', 'circumstances'] | None = None
    evidence: list[Evidence] = Field(min_length=1, max_length=12)


def bind_dependencies(items, preceding, rows):
    """Store the author's ordering only when all references belong to this execution."""
    from graphlib import CycleError, TopologicalSorter
    if not isinstance(rows, dict):
        return
    by_id = {w['id']:w for w in (*items, *preceding)}
    graph = {wid:w.get('follows', []) for wid,w in by_id.items()}
    for wid, deps in rows.items():
        if wid not in by_id or not isinstance(deps,list) or any(not isinstance(v,str) or v not in by_id for v in deps):
            return
        graph[wid] = list(dict.fromkeys(deps))
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError:
        return
    for w in items:
        w['follows'] = graph[w['id']]


def known_progress(items, state, actor, history_events=()):
    from backend.runtime_v3.reproduction import known_birth
    from backend.runtime_v3.secrets import visible_fact_ids
    from backend.runtime_v3.kinship import knowledge_status
    # Use the POV's disclosure rules, including domain-specific protected facts.
    proofs = [p for w in items for p in [*w['proofs'], *w.get('progress_events', [])]]
    if not proofs:
        return []
    view = dict(state, camera=dict(state['camera'], controlled_actor_id=actor))
    allowed = visible_fact_ids(view)
    known = {fid for fid in allowed if knowledge_status(state, actor, fid) == 'known'}
    public = known | {fid for fid in allowed if state['facts'][fid]['visibility'] == 'public'}
    ids = {p['event'] for p in proofs if 'event' in p}
    events = {e['id']:e for e in history_events if e['id'] in ids and actor in e.get('witnesses', [])
              and set(e.get('fact_ids', [])) <= public and not e.get('remote_interaction_id')
              and all(known_birth(state, cid, actor) for cid in e.get('participants', []) + e.get('witnesses', []))} if ids else {}
    return list(dict.fromkeys(text for item in items for text in visible_evidence(item, state, known, events)))


def instructions(items, mode, state, actor, history_events, *, interval=False):
    direction = ('Автор задал события периода. Раскрой, как они происходят, их причины и последствия. '
                 'Если мешают канон, риск, запрет или граница полномочий, остановись у этой границы.'
                 if mode == 'authored' else
                 'Это предпочтительное направление; развивай его при подходящих обстоятельствах. Исход открыт.')
    return (' Сюжетные линии этого периода: ' + json.dumps([
        dict(wish_id=w['id'], text=w['text'], actors=w['actors'], previous_attempts=w['attempts'],
             last_result=w.get('blocked'), confirmed=known_progress([w], state, actor, history_events),
             **(dict(follows=w.get('follows', []), accepted_steps=w.get('progress_events', [])) if interval else {}))
        for w in items], ensure_ascii=False) + '. ' + direction +
        ' Участники перечислены для планирования, это не их Knowledge, согласие или физическое присутствие. '
        'Сверяйся с каноном: продолжай начатое, не повторяй совершённое. '
        'Покажи собственные решения участников и различай предложение, взаимность, визит и постоянное жильё.')


EXTRACTION = ('wish_outcomes связывает каждое продвинувшееся пожелание с результатами ЭТОЙ сцены. '
              'fulfilled — достигнут весь исход с учётом прежнего канона, partial — только часть. '
              'Для отношений evidence={kind:"relation",actor:ID,target:ID,value:вид связи}; '
              'для жилья {kind:"residence",actor:ID,target:ID места}; для роли {kind:"role",actor:ID,value:название}. '
              'Для совместного проживания используй household с actor переезжающего, target места и '
              'co_residents — ID всех, с кем он теперь живёт. Проверь их активное жильё. '
              'Эти ссылки требуют обычных social_relation_changes, residence_changes или role_changes. '
              'Для другого самостоятельного события используй {kind:"event",value:локальный id scene_step}. '
              'Не подменяй доменную запись событием. При состоявшемся отказе или препятствии укажи '
              'unfulfilled, obstacle=declined/deferred/circumstances и ссылку на само событие. Иначе оставь список пустым.')


def established_in_interval(row, item):
    # A previous period or an intervening ordinary decision can own the phase.
    return (row.get('since') is not None and row['since'] >= item['start']
            and row.get('source_turn') is not None and row['source_turn'] >= item['first_turn'])


def receipt(ref, before, resolved, turn, namespace, item):
    actors = set(item['actors'])
    if ref.kind == 'event':
        for event in resolved.history['events']:
            if (event.get('local_id') == identity('scene-step', turn, namespace, ref.value)
                    and (not actors or actors.intersection(event.get('participants', [])))):
                return dict(event=event['id'])
        return None
    if actors and not actors.intersection([ref.actor, ref.target]):
        return None
    section = {'relation':'objective_relations', 'residence':'residences', 'role':'roles'}[ref.kind]
    for key, row in resolved.state[section].items():
        if row['status'] != 'active' or (before[section].get(key) == row and not established_in_interval(row, item)):
            continue
        if ref.kind == 'relation':
            matches = {row['source_id'], row['target_id']} == {ref.actor, ref.target} and row['kind'] == ref.value
        elif ref.kind == 'residence':
            matches = row['actor_id'] == ref.actor and row['location_id'] == ref.target
        else:
            matches = row['actor_id'] == ref.actor and row['title'] == ref.value
        if matches:
            return dict(section=section, entity=key, fact=row.get('fact_id'))
    return None


def household_receipts(ref, before, resolved, item):
    actors = set(item['actors'])
    members = {ref.actor, *ref.co_residents}
    if len(members) < 2 or not actors.issubset(members):
        return [None]
    homes = {row['actor_id']:row for row in resolved.state['residences'].values()
             if row['actor_id'] in members and row['location_id'] == ref.target and row['status'] == 'active'}
    changed = {cid for cid, row in homes.items()
               if before['residences'].get(row['id']) != row or established_in_interval(row, item)}
    if ref.actor not in changed:
        return [None]
    return [dict(section='residences', entity=homes[cid]['id'], fact=homes[cid].get('fact_id'),
                 preexisting=cid not in changed)
            if cid in homes else None for cid in sorted(members)]


def record(items, outcomes, before, resolved, turn, namespace, partial):
    by_id = {w['id']: w for w in items}
    for data in outcomes if isinstance(outcomes, list) else []:
        try:
            claim = Outcome.model_validate(data)
        except ValidationError:
            continue  # Optional report metadata cannot invalidate an accepted world change.
        item = by_id.get(claim.wish_id)
        if item is None:
            continue
        evidence = []
        for ref in claim.evidence:
            if ref.kind == 'household':
                evidence.extend(household_receipts(ref, before, resolved, item))
            else:
                evidence.append(receipt(ref, before, resolved, turn, namespace, item))
        if claim.status == 'unfulfilled':
            # An accepted refusal explains the obstacle; it does not fulfill the wish.
            witness = next((p for p in evidence if p and 'event' in p), None)
            if witness and claim.obstacle:
                item['obstacle'] = dict(kind=claim.obstacle, event=witness['event'])
            continue
        if item.get('targets'):
            if claim.status == 'partial':
                milestones = item.setdefault('progress_events', [])
                milestones.extend(p for p in evidence if p and 'event' in p and p not in milestones)
            continue  # Check the bound outcome below, independently of this claim.
        for proof in evidence:
            if proof and proof not in item['proofs']:
                item['proofs'].append(proof)
        if claim.status == 'fulfilled' and all(evidence) and (not partial or all('fact' in p for p in evidence)):
            item['complete'] = True
            item.pop('obstacle', None)

    for item in items:
        if not item.get('targets'):
            continue
        proofs = []
        for data in item['targets']:
            ref = Evidence.model_validate(data)
            if ref.kind == 'household':
                proofs.extend(household_receipts(ref, before, resolved, item))
            else:
                proofs.append(receipt(ref, before, resolved, turn, namespace, item))
        for proof in filter(None, proofs):
            existing = next((p for p in item['proofs'] if p.get('section') == proof.get('section')
                             and p.get('entity') == proof.get('entity')), None)
            if existing is None:
                item['proofs'].append(proof)
            else:
                existing.update(proof)
        if all(proofs):
            item['complete'] = True
            item.pop('obstacle', None)


def visible_evidence(item, state, facts, events, *, with_progress=True):
    texts = []
    changed = False
    for proof in item['proofs']:
        fid = proof.get('fact')
        if fid is None and proof.get('section') == 'residences':
            # Imported phases can predate fact_id. Only a disclosed, typed
            # statement about this resident at this address can stand in for it.
            home = state['residences'].get(proof['entity'])
            if home:
                claim = dict(subject_id=home['actor_id'], predicate='residence', value=home['location_id'], scope='')
                fid = next((f for f in sorted(facts) if state['facts'][f].get('claim') == claim
                            and home['actor_id'] in state['facts'][f]['character_ids']), None)
        if fid in facts:
            texts.append(state['facts'][fid]['text'])
        elif proof.get('event') in events:
            texts.append(events[proof['event']]['text'])
        else:
            continue
        changed |= not proof.get('preexisting', False)
    # Knowing the old residents cannot reveal that someone secretly moved in.
    visible = texts if changed else []
    if with_progress:
        visible.extend(events[p['event']]['text'] for p in item.get('progress_events', []) if p['event'] in events)
    return visible


def public_results(report, state, facts, events):
    results = []
    for item in report.get('wish_threads', []):
        visible = visible_evidence(item, state, facts, events)
        evidence = visible_evidence(item, state, facts, events, with_progress=False)
        complete = item['complete'] and bool(evidence) and len(evidence) == len(item['proofs'])
        obstacle = item.get('obstacle') or {}
        barrier = events.get(obstacle.get('event'))
        status = 'fulfilled' if complete else 'partial' if visible else 'unfulfilled'
        if visible:
            reason = ' '.join(dict.fromkeys(visible))
        elif barrier:
            reason = barrier['text']
        elif report.get('awaiting_decision'):
            reason = 'Переход остановлен для решения игрока.'
        elif item.get('blocked') == 'lta_npc_assent_missing':
            reason = 'В доступной истории нет подтверждения взаимного согласия.'
        elif item.get('blocked') == 'lta_explicit_limit':
            reason = 'Предложенное развитие выходит за заданные игроком ограничения.'
        elif item.get('blocked') == 'lta_assessment_missing':
            reason = 'Проверка не подтвердила полномочия героя для предложенного события.'
        elif item.get('rejection') == 'unknown_home':
            reason = 'Для переезда предложено место, которое не удалось сопоставить с жильём в игровом мире.'
        elif item.get('rejection') == 'residence_transition_invalid':
            reason = 'Проверка не подтвердила предложенное изменение постоянного жилья.'
        elif item.get('rejection') == 'risk_denied':
            reason = 'Предложенное событие выходит за выбранные ограничения риска.'
        elif item.get('blocked') == 'unaddressed':
            reason = 'В рассмотренном периоде для этой линии нет подтверждённого изменения.'
        elif item.get('blocked') == 'lta_partnership_ineligible':
            reason = 'Правила мира не допускают предложенное партнёрство.'
        elif item.get('blocked') == 'rejected':
            reason = 'Предложенное последствие не прошло проверку игрового мира.'
        elif not report.get('max_llm_calls') or report.get('stop_reason') == 'budget':
            reason = 'В пределах выделенного бюджета подтверждения не получено.'
        else:
            reason = 'Доступная герою история периода не подтверждает этот исход.'
        more_periods = report.get('actual_target', 0) < report.get('requested_target', 0)
        if (report.get('recovery_contract') and more_periods and (report.get('resumable') or report.get('awaiting_decision'))
                and status == 'unfulfilled' and not barrier and item.get('blocked') != 'lta_explicit_limit'):
            status = 'pending'
        if report.get('interval_contract') and status == 'unfulfilled' and not barrier:
            status = 'unconfirmed'
        if status == 'partial':
            reason += ' ' + (barrier['text'] if barrier else 'Остальная часть пожелания пока не подтверждена.')
        results.append(dict(text=item['text'], status=status, reason=reason))
    return results
