"""Player authority belongs to a single LTA request and its active History branch."""
from dataclasses import dataclass
import json
from typing import Literal

from pydantic import Field
from backend.runtime_v3.life import FAMILY, VOLUNTARY, capabilities
from backend.runtime_v3.models import StrictModel, identity
from backend.runtime_v3.structured_payload import object_payload

Autonomy = Literal['player_controlled', 'natural', 'full']
Domain = Literal['relocation', 'career', 'relationships', 'family', 'appearance', 'personality', 'commitments']
DECISIONS = {
    'relocation': 'Реши, хочет ли герой менять место жительства.',
    'career': 'Реши, какой шаг герой сделает в работе или учёбе.',
    'relationships': 'Реши, как герой ответит на изменение отношений.',
    'family': 'Реши, готов ли герой к переменам в семье.',
    'appearance': 'Реши, хочет ли герой изменить внешность.',
    'personality': 'Определи, как герой отнесётся к перемене в своей жизни.',
    'commitments': 'Реши, готов ли герой принять новое обязательство.',
}


# Only Runtime-authored decision text is shown to the player. Private scene
# drafts and newly proposed entity names may contain GM-only information.
OPTIONS = {
    'education': 'Предстоит решение об учёбе. Поступить на обучение или отказаться?',
    'employment': 'Появилась возможность начать новую работу. Согласиться или отказаться?',
    'leave_role': 'Продолжить нынешнюю работу или учёбу либо уйти?',
    'spouse': 'Вступить в брак или сохранить нынешние отношения?',
    'engaged': 'Согласиться на помолвку или отложить её?',
    'partner': 'Начать партнёрские отношения или отказаться?',
    'tattoo': 'Сделать татуировку или сохранить прежний облик?',
    'piercing': 'Сделать пирсинг или сохранить прежний облик?',
    'relocation': 'Согласиться на переезд или остаться на прежнем месте?',
}


def decision_context(domain, option=None):
    return OPTIONS.get(option) or DECISIONS.get(domain, DECISIONS['commitments'])


class Assessment(StrictModel):
    """Extraction interprets the entire scene, including choices expressed only in prose."""
    domains: list[Domain] = Field(max_length=7)
    choice: Literal['external', 'routine', 'significant', 'irreversible']
    conflicts_with_limits: bool
    assent_steps: list[str] = Field(default_factory=list, max_length=16)


class AgencyBoundary(Exception):
    """Outside consequence salvage: unapproved prose and its dependencies never enter History."""
    def __init__(self, code, domain=None, option=None):
        super().__init__(code)
        self.code = code
        self.domain = domain
        self.option = option


@dataclass(frozen=True)
class PeriodAuthority:
    actor: str
    period_id: str
    turn: int
    start: int
    end: int
    mode: Autonomy
    blocked: frozenset[Domain]
    wishes: str
    limits: str
    interval: bool = False

    def instructions(self, *, tracked=False):
        settings = dict(mode=self.mode, wishes=self.wishes, limits=self.limits, forbidden=sorted(self.blocked))
        if self.interval:
            return (f'Герой периода {self.actor}. ' + json.dumps(settings, ensure_ascii=False)
                    + ' В natural герой может выбирать отношения, учебу, работу и обычное жильё. '
                    'Остановись перед радикальным или необратимым выбором. В player_controlled оставь '
                    'игроку значимые решения. В full делегированы также большие перемены. '
                    'Во всех режимах сохраняй явные запреты, самостоятельное согласие, риск, знания и правила мира.')
        return (
            f'Герой периода {self.actor}. Настройки игрока на этот интервал: '
            + json.dumps(settings, ensure_ascii=False)
            + ('. Пожелания задают направление, а не исход или чувства других людей. ' if not tracked else '. ')
            + 'Учитывай характер, возраст, доступные герою сведения и опыт. В player_controlled оставь '
            'значимый выбор открытым, в natural остановись перед необратимым выбором (переезд, семья, '
            'крупная перемена карьеры, постоянная смена внешности или ценностей); в full возможен '
            'самостоятельный путь. Запреты обязательны везде. При остановке опиши возможность без исхода.'
        )

    def read(self, payload):
        try:
            wire, _ = object_payload(payload)
            assessment = Assessment.model_validate(wire.pop('hero_agency'))
        except (KeyError, ValueError, TypeError):
            raise AgencyBoundary('lta_assessment_missing') from None
        return wire, assessment

    def check(self, resolver, raw, assessment):
        state = resolver.before
        if (resolver.mode != 'background' or resolver.advance_period_id != self.period_id
                or resolver.protected_actor_id != self.actor or resolver.turn_id != self.turn
                or state['camera']['pov_actor_id'] != self.actor or state['camera']['controlled_actor_id'] is not None
                or not self.start <= state['meta']['world_time'] <= self.end or assessment is None):
            raise AgencyBoundary('lta_authority_invalid')
        ranks = ('external', 'routine', 'significant', 'irreversible')
        severity = ranks.index(assessment.choice)
        domains = set(assessment.domains)
        decisive = next(iter(assessment.domains), 'commitments')
        option = None
        for domain, rank, detail in hero_changes(raw, state, self.actor, interval=self.interval):
            domains.add(domain)
            if rank >= severity:
                decisive, option = domain, detail
            severity = max(rank, severity)
        if assessment.conflicts_with_limits or (severity and domains & self.blocked):
            raise AgencyBoundary('lta_explicit_limit')
        if severity and not capabilities(state, self.actor)['can_act']:
            raise AgencyBoundary('lta_actor_unavailable')
        if severity >= {'player_controlled': 2, 'natural': 3, 'full': 4}[self.mode]:
            raise AgencyBoundary('player_decision', decisive, option)

    def check_assent(self, resolver, result, assessment):
        for key, row in result.state['objective_relations'].items():
            if key in resolver.before['objective_relations'] or row['kind'] not in VOLUNTARY:
                continue
            pair = {row['source_id'], row['target_id']}
            if self.actor not in pair:
                continue
            def eligible(cid):
                caps = capabilities(result.state, cid)
                if caps['adult_eligible']:
                    return True
                actor = result.state['characters'][cid]
                # Agreeing to date does not establish an NPC's age. A new
                # character may have only a name and a card, as in a turn.
                if (self.interval and resolver.scene_version >= 11 and row['kind'] == 'partner'
                        and cid != self.actor and caps['can_act'] and actor['developmental_stage'] == 'unknown'):
                    from backend.runtime_v3.space_time import experienced_age
                    age = experienced_age(result.state, actor)
                    return age is None or age >= 18
                return False
            if row['kind'] in ('spouse', 'partner', 'engaged') and not all(map(eligible, pair)):
                if self.interval:
                    from backend.services.world_delta_errors import StructuralDeltaError
                    raise StructuralDeltaError('Проверь стадию развития и возможность выбора участников. '
                                               'Для установленного взрослого укажи life_changes.developmental_stage=adult.',
                                               'lta_partnership_ineligible',section='social_relation_changes')
                raise AgencyBoundary('lta_partnership_ineligible')
            other = next(iter(pair - {self.actor}))
            # An offer, co-presence or the hero's own assent cannot stand in
            # for the other participant's completed response to this hero.
            source = resolver.source_raw.semantic_candidate or {}
            if self.interval and resolver.scene_version >= 11 and any(
                    change.get('assertion') == 'established' and change.get('kind') == row['kind']
                    and change.get('status', 'active') == 'active'
                    and {change.get('source_id'), change.get('target_id')} == pair
                    and pair <= set(change.get('perceived_by', []))
                    and isinstance(change.get('evidence'), str) and change['evidence'].strip()
                    for change in source.get('social_relation_changes', [])):
                # Extraction explicitly states that both parties established
                # this relation. A duplicate NPC dialogue step adds no outcome.
                continue
            completed = {identity('scene-step', self.turn, resolver.event_namespace, step['id'])
                         for step in source.get('scene_steps', [])
                         if step['id'] in assessment.assent_steps and step.get('kind') == 'interaction'
                         and step.get('outcome') == 'completed'}
            if not any(e.get('local_id') in completed and e.get('actor_id') == other
                       and self.actor in e.get('target_ids', []) for e in result.history['events']):
                if self.interval:
                    from backend.services.world_delta_errors import StructuralDeltaError
                    raise StructuralDeltaError('Не подтверждён самостоятельный ответ второго участника.',
                                               'lta_npc_assent_missing',section='social_relation_changes')
                raise AgencyBoundary('lta_npc_assent_missing')


EXTRACTION_INSTRUCTION = (
    ' Дополнительное обязательное поле {placement} hero_agency: '
    '{"domains":[],"choice":"external","conflicts_with_limits":false,"assent_steps":[]}. '
    'Оцени всю сцену, включая открытый выбор и поступки в прозе. domains: relocation, career, '
    'relationships, family, appearance, personality, commitments. choice: external (обстоятельства), '
    'routine (быт), significant или irreversible. Отметь нарушение любого явного запрета. '
)

ASSENT_INSTRUCTION = (
    'Для новой добровольной связи укажи в assent_steps ID завершённого interaction второго участника с героем, с его '
    'собственным согласием. Желание героя, присутствие или молчание другого не доказывают согласие.'
)


def hero_changes(raw, state, actor, *, interval=False):
    """Typed minimum significance, even when Extraction understates its assessment."""
    # The existing delegation policy owns voluntary decisions in these domains.
    for row in raw.records.get('promotions', ()):
        creator = ((row.get('character') or {}).get('nature') or {}).get('creator_id')
        if row.get('decision_actor_id') == actor or creator == actor and row.get('involuntary') is not True:
            yield 'commitments', 3, None
    for row in raw.records.get('clock_changes', ()):
        if row.get('actor_id') == actor:
            yield 'commitments', 3, None
    sections = {
        'residence_changes': ('relocation', 2 if interval else 3, 'residences'),
        'role_changes': ('career', 2, 'roles'),
        'social_relation_changes': ('relationships', 2, 'objective_relations'),
        'relationship_changes': ('relationships', 1, None),
        'character_changes': ('personality', 2, None),
        'development_evidence': ('personality', 1, None),
        'personality_deltas': ('personality', 2, None),
        'value_deltas': ('personality', 3, None),
        'appearance_deltas': ('appearance', 2, None),
        'scheduled_event_changes': ('commitments', 2, 'scheduled_events'),
        'reproductive_events': ('family', 3, None),
        'naming_decisions': ('family', 3, None),
        'life_changes': ('personality', 3, None),
        'possession_deltas': ('commitments', 2, 'possessions'),
    }
    for section, (domain, rank, collection) in sections.items():
        for item in raw.records[section]:
            if not isinstance(item, dict):
                continue
            key = item.get('item_id') if section == 'possession_deltas' else item.get('id')
            old = state[collection].get(key, {}) if collection and isinstance(key, str) else {}
            row = {**old, **item}
            character_key = key if section in ('character_changes', 'life_changes') else None
            if actor not in (character_key, row.get('actor_id'), row.get('source_id'), row.get('target_id'),
                             row.get('owner_id'), row.get('holder_id'), row.get('decision_actor_id')) and not any(
                    isinstance(row.get(k), list) and actor in row[k]
                    for k in ('character_ids', 'consent_actor_ids', 'parent_ids', 'decision_actor_ids')):
                continue
            if section == 'character_changes':
                if {'obligations', 'obligations_updates'} & item.keys():
                    yield 'commitments', 2, None
                if {'goals', 'intentions', 'emotion', 'goals_updates', 'intentions_updates'} & item.keys():
                    yield 'personality', 2, None
                continue  # Situation and physical state carry no voluntary decision on their own.
            if section == 'relationship_changes' and row.get('source_id') != actor:
                continue
            if section == 'role_changes' and row.get('status') == 'closed' and row.get('transition') == 'external' and (
                    row.get('decision_actor_id') != actor and row.get('decision_actor_id') in state['characters']):
                yield domain, 0, None
                continue
            if section == 'appearance_deltas' and row.get('transition') == 'involuntary':
                yield domain, 0, None
                continue
            if section == 'life_changes' and 'manifestation' in item:
                yield 'appearance', 0 if item.get('involuntary') is True else 2, None
                if not {'display_name', 'identity_components', 'public_identities', 'nature_transformed'} & item.keys():
                    continue
            if section == 'life_changes' and not {'display_name', 'identity_components','public_identities','manifestation','nature_transformed'} & row.keys():
                # Death, incapacity and maturation remain under their domain/risk policies.
                continue
            if section == 'social_relation_changes' and row.get('kind') in FAMILY:
                rank_family = 2 if interval and row.get('kind') == 'partner' else 3
                yield 'family', rank_family, row.get('kind') if row.get('status') != 'closed' else None
            if section == 'role_changes':
                closes = row.get('status') == 'closed'
                replaces = row.get('replaces')
                ending = closes or replaces
                if interval:
                    ending = (closes and old.get('status') == 'active') or (
                        isinstance(replaces, list) and any(isinstance(rid, str)
                        and state['roles'].get(rid, {}).get('actor_id') == actor
                        and state['roles'][rid]['status'] == 'active' for rid in replaces))
                if row.get('significance') == 'major' or ending and (not interval or row.get('significance') != 'routine'):
                    yield domain, 3, 'leave_role' if closes else row.get('kind')
                    continue
            if section == 'appearance_deltas' and (row.get('kind') in ('tattoo', 'piercing') or row.get('category') == 'intrinsic'):
                yield domain, 3, row.get('kind')
            else:
                detail = row.get('kind') if section == 'role_changes' else domain
                yield domain, rank, detail if detail in OPTIONS else None


def continuation_id(snapshot, report):
    state = snapshot['world_state']
    if not report.get('resumable') or report['delegation']['actor_id'] != state['camera']['controlled_actor_id']:
        return None
    if report.get('resume_turn', report['turn_id']) != state['meta']['turn_id'] or (
            report.get('resume_minute', report['actual_target']) != state['meta']['world_time']):
        return None
    if 'branch_root' not in report['delegation']:
        return report['execution_id']
    if report.get('resume_head') != snapshot.get('history_head'):
        return None
    return identity('advance-resume', report['execution_id'], snapshot.get('history_head'), report['turn_id'])


def bind_committed_branch(state, before, kind, user_text):
    report = state.get('last_long_term_advance') or {}
    if 'branch_root' not in report.get('delegation', {}):
        return
    if kind == 'long_term':
        report['resume_head'] = state.get('history_head')
        return
    previous = before.get('last_long_term_advance') or {}
    world = state['world_state']
    if (kind == 'turn' and user_text.strip() and previous.get('awaiting_decision')
            and previous.get('resume_head') == before.get('history_head')
            and previous['execution_id'] == report['execution_id']
            and previous['delegation']['actor_id'] == world['camera']['controlled_actor_id']
            and previous['actual_target'] <= world['meta']['world_time'] < previous['requested_target']):
        report.update(awaiting_decision=False, resumable=True, resume_head=state.get('history_head'),
                      resume_turn=world['meta']['turn_id'], resume_minute=world['meta']['world_time'])
