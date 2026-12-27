"""Strict persisted models; no historical pointers in the current world."""
import json
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Annotated, Literal
from pydantic import AfterValidator
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator, model_serializer
from backend.services.relation_dimensions import RELATION_DIMENSIONS
from backend.services.world_delta_errors import StructuralDeltaError


def identity(kind, *parts):
    return kind + '_' + sha256('\0'.join(map(str, parts)).encode()).hexdigest()[:20]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Observance(StrictModel):
    id: str
    name: str
    month: int = Field(ge=1, le=24)
    day: int = Field(ge=1, le=99)
    character_ids: list[str] = Field(default_factory=list)


class Season(StrictModel):
    name: str
    month: int = Field(ge=1, le=24)
    day: int = Field(ge=1, le=99)


class HolidayOverride(StrictModel):
    """One concrete occurrence, never an implicit rule for all future years."""
    id: str
    removed: bool = False
    name: str | None = None
    date: str | None = None

    @model_validator(mode='after')
    def valid_date(self):
        if self.date:
            from datetime import date
            date.fromisoformat(self.date)
        return self


class RegionalCalendar(StrictModel):
    country: str
    subdivision: str | None = None
    version: str
    language: str = 'en_US'
    observed: bool = False
    overrides: list[HolidayOverride] = Field(default_factory=list, max_length=512)


class CalendarProfile(StrictModel):
    id: str = 'gregorian'
    system: Literal['gregorian', 'custom'] = 'gregorian'
    month_lengths: list[int] = Field(default_factory=list, max_length=24)
    month_names: list[str] = Field(default_factory=list, max_length=24)
    weekday_names: list[str] = Field(default_factory=list, max_length=14)
    observances: list[Observance] = Field(default_factory=list, max_length=128)
    seasons: list[Season] = Field(default_factory=list, max_length=24)
    seasons_enabled: bool = True
    regional: RegionalCalendar | None = None
    regional_overrides: list[HolidayOverride] = Field(default_factory=list,max_length=512)

    @model_serializer(mode='wrap')
    def serialize_profile(self,handler):
        value=handler(self)
        if self.seasons_enabled:value.pop('seasons_enabled',None)
        if self.regional is None:value.pop('regional',None)
        if not self.regional_overrides:value.pop('regional_overrides',None)
        return value

    @model_validator(mode='after')
    def valid_profile(self):
        from backend.runtime_v3.calendar import date_parts
        if self.system == 'custom' and (not self.month_lengths or any(not 1 <= n <= 99 for n in self.month_lengths)):
            raise ValueError('custom calendar requires month lengths in 1..99')
        if self.system == 'gregorian' and self.month_lengths:
            raise ValueError('Gregorian month lengths are defined by datetime')
        if self.month_names and len(self.month_names) != (len(self.month_lengths) if self.system == 'custom' else 12):
            raise ValueError('month_names must match months')
        if self.system == 'gregorian' and self.weekday_names and len(self.weekday_names) != 7:
            raise ValueError('Gregorian calendar has seven weekdays')
        if len({o.id for o in self.observances}) != len(self.observances):
            raise ValueError('duplicate observance ID')
        for item in [*self.observances, *self.seasons]:
            date_parts(f'2000-{item.month:02d}-{item.day:02d}', self.model_dump())
        return self


class Calendar(StrictModel):
    start_minute: int = Field(ge=0)
    start_weekday: int = Field(ge=0, le=13)
    start_date: str | None = None
    profile: CalendarProfile = Field(default_factory=CalendarProfile)

    @model_validator(mode='after')
    def valid_anchor(self):
        from backend.runtime_v3.calendar import date_parts
        if self.start_weekday >= len(self.profile.weekday_names or range(7)):
            raise ValueError('start_weekday outside profile week')
        if self.start_date:
            date_parts(self.start_date, self.profile.model_dump())
            if self.profile.system == 'gregorian':
                from datetime import date
                self.start_weekday = date.fromisoformat(self.start_date).weekday()
        return self


TEMPORAL_BASES = ('date', 'weekday', 'day_offset', 'minute_offset')


class TemporalValue(StrictModel):
    # A null field in a persisted model_dump is equivalent to an omitted field.
    model_config = ConfigDict(json_schema_extra={
        'oneOf': [{'not': {'properties': {key: {'type': 'null'}}}} for key in TEMPORAL_BASES],
        'if': {'not': {'properties': {'minute_offset': {'type': 'null'}}}},
        'then': {'properties': {'time': {'type': 'null'}, 'day_period': {'type': 'null'}}},
        'else': {'anyOf': [{'properties': {key: {'type': 'null'}}} for key in ('time', 'day_period')]},
    })

    minute_offset: int | None = Field(default=None, ge=0, le=527040)
    date: str | None = None
    weekday: int | None = Field(default=None, ge=0, le=13)
    day_offset: int | None = Field(default=None, ge=-366, le=366)
    time: str | None = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    day_period: Literal['night', 'morning', 'afternoon', 'evening'] | None = None

    @model_validator(mode='after')
    def one_temporal_basis(self):
        if sum(getattr(self, key) is not None for key in TEMPORAL_BASES) != 1:
            raise ValueError('temporal value requires exactly one date, weekday, day_offset or minute_offset')
        if self.minute_offset is not None and (self.time is not None or self.day_period is not None):
            raise ValueError('minute_offset defines an exact instant; omit time and day_period')
        if self.time is not None and self.day_period is not None:
            raise ValueError('time and day_period are mutually exclusive; keep the stated HH:MM in time, or day_period alone for an imprecise period')
        return self


class Motivation(StrictModel):
    id: str
    text: str
    status: Literal['active', 'completed', 'cancelled', 'failed', 'superseded', 'expired', 'blocked'] = 'active'
    source_sequence: int | None = None
    evidence: str = ''
    due_minute: int | None = Field(default=None, ge=0)

    revision: int = Field(default=0, ge=0)
    source_event_id: str | None = None
    # Explicit semantic links, never guessed from the motivation's wording.
    dependencies: dict[str, list[str]] = Field(default_factory=dict)
    review_required: list[str] = Field(default_factory=list)
    reviewed_signature: str = ''


class DurableValue(StrictModel):
    id: str
    text: str = Field(min_length=1, max_length=2000)
    status: Literal['active', 'retired'] = 'active'
    revision: int = Field(default=0, ge=0)
    source_ids: list[str] = Field(default_factory=list)
    witnesses: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)


class ProtagonistPeriod(StrictModel):
    actor_id: str
    since: int = Field(ge=0)
    until: int | None = Field(default=None, ge=0)
    operation_id: str


from backend.runtime_v3.narrative_policy_models import (NarrativeDetail, NarrativePacingProfile, NarrativeRiskProfile, OutcomePreference, PacingRecord, FavorablePath)


from backend.runtime_v3.remote_models import CommunicationCapabilities, Contact, Conversation, RemoteEvent


class WeatherRegion(StrictModel):
    climate: Literal['temperate', 'tropical', 'arid', 'polar']
    hemisphere: Literal['north', 'south'] | None = None


class WeatherProfile(StrictModel):
    since_minute: int = Field(default=0, ge=0)
    version: Literal[1] = 1
    enabled: bool = True
    seed: str = Field(min_length=1, max_length=100)
    temperature_unit: Literal['C', 'F'] = 'C'
    regions: dict[str, WeatherRegion] = Field(default_factory=dict, max_length=100)


from backend.runtime_v3.genre import GenreConfig


VisualField = Literal['Внешность', 'Пол', 'Возраст']


def valid_rate(value):
    from fractions import Fraction
    import re
    if not re.fullmatch(r'(?:[0-9]+(?:\.[0-9]+)?|[0-9]+/[1-9][0-9]*)', value) or len(value) > 48:
        raise ValueError('Коэффициент времени задаётся неотрицательным числом или дробью.')
    return str(Fraction(value))


ClockRate = Annotated[str, AfterValidator(valid_rate)]


def exact_offset(value):
    from fractions import Fraction
    try:
        return str(Fraction(value))
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError('Некорректная дробная минута.') from exc


ClockOffset = Annotated[str, AfterValidator(exact_offset)]


class ClockOffsets(StrictModel):
    # Exact offsets from world_time, keyed by canonical location/character IDs.
    spaces: dict[str, ClockOffset] = Field(default_factory=dict)
    actors: dict[str, ClockOffset] = Field(default_factory=dict)
    stopped: bool = False


class Meta(StrictModel):
    clocks: ClockOffsets | None = None
    # Author-bound appearance can only be projected when its facts are known.
    visual_field_facts: dict[str, dict[VisualField, list[str]]] = Field(default_factory=dict)
    genre: GenreConfig | None = None
    weather: WeatherProfile | None = None
    npc_expressiveness: Literal["realistic", "expressive", "hyperbolized"] = "realistic"
    communication: CommunicationCapabilities = Field(default_factory=CommunicationCapabilities)
    interaction_focus: Literal["physical", "call"] = "physical"
    narrative_pacing: NarrativePacingProfile = Field(default_factory=NarrativePacingProfile)
    narrative_risk: NarrativeRiskProfile = Field(default_factory=NarrativeRiskProfile)
    narrative_detail: NarrativeDetail = 'balanced'
    outcome_preference: OutcomePreference = "natural"
    pacing_recent: list[PacingRecord] = Field(default_factory=list, max_length=12)
    current_protagonist_id: str | None = None
    protagonist_required: bool = False
    protagonist_periods: list[ProtagonistPeriod] = Field(default_factory=list)
    schema_version: Literal[3] = 3
    calendar: Calendar | None = None
    turn_id: int = Field(default=0, ge=0)
    world_time: int = Field(default=0, ge=0)

    @model_serializer(mode='wrap')
    def sparse_appearance_bindings(self, handler):
        result = handler(self)
        if self.clocks is None:
            result.pop('clocks', None)
        if not self.visual_field_facts:
            result.pop('visual_field_facts', None)
        return result


class RemoteInteraction(StrictModel):
    actor_id: str
    channel: Literal['message', 'phone', 'video', 'radio', 'other']
    last_active_turn: int = Field(ge=0)


class Camera(StrictModel):
    subject_id: str | None = None
    pov_actor_id: str | None = None
    location_id: str | None = None
    present_character_ids: list[str] = Field(default_factory=list)
    observed_character_ids: list[str] = Field(default_factory=list)
    controlled_actor_id: str | None = None
    mode: Literal['actor', 'observer'] = 'actor'
    situation: str = ''
    remote_interactions: list[RemoteInteraction] = Field(default_factory=list)


class Capabilities(StrictModel):
    conscious: bool | None = None
    can_perceive: bool | None = None
    can_act: bool | None = None
    can_speak: bool | None = None
    can_move: bool | None = None


class NameChange(StrictModel):
    previous: str = Field(min_length=1)
    current: str = Field(min_length=1)
    minute: int = Field(ge=0)
    date: str | None = None
    turn_id: int = Field(ge=0)
    evidence: str
    fact_id: str | None = None


class ObjectiveRelation(StrictModel):
    id: str = Field(min_length=1)
    kind: Literal['spouse', 'partner', 'engaged', 'parent', 'adoptive_parent',
                  'guardian', 'foster_parent', 'step_parent', 'sibling', 'contact',
                  'friend', 'close_friend', 'coworker']
    source_id: str
    target_id: str
    status: Literal['active', 'closed'] = 'active'
    since: int | None = Field(default=None, ge=0)
    until: int | None = Field(default=None, ge=0)
    since_date: str | None = None
    until_date: str | None = None
    outcome: Literal['', 'ended', 'divorced', 'widowed', 'superseded', 'revoked'] = ''
    context: str = ''
    evidence: str = ''
    source_turn: int | None = Field(default=None, ge=0)
    fact_id: str | None = None
    closure_fact_id: str | None = None


class Condition(StrictModel):
    id: str = Field(min_length=1)
    actor_id: str
    description: str = Field(min_length=1)
    status: Literal['active', 'resolved', 'cancelled', 'unknown_outcome'] = 'active'
    duration: Literal['temporary', 'persistent', 'unknown'] = 'unknown'
    effects: Capabilities = Field(default_factory=Capabilities)
    since: int | None = Field(default=None, ge=0)
    until: int | None = Field(default=None, ge=0)
    evidence: str = ''
    source_turn: int | None = Field(default=None, ge=0)
    fact_id: str | None = None


class PersonalityItem(StrictModel):
    field: Literal['traits', 'communication', 'habits', 'strengths', 'weaknesses', 'fears', 'preferences', 'temperament']
    text: str = Field(min_length=1)
    revision: int = Field(default=0, ge=0)
    source_ids: list[str] = Field(default_factory=list)
    witnesses: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)


class DevelopmentEvidence(StrictModel):
    source_period: str | None = None
    theme: str | None = Field(default=None, max_length=100)
    id: str
    source_event_id: str
    source_turn: int = Field(ge=0)
    minute: int = Field(ge=0)
    meaning: str = Field(min_length=1, max_length=1000)
    kind: Literal['behavior', 'experience', 'turning_point']
    player_owned: bool = False
    evidence: str = Field(min_length=1, max_length=1000)
    witnesses: list[str] = Field(default_factory=list)
    fact_ids: list[str] = Field(default_factory=list)

    @model_serializer(mode='wrap')
    def sparse_period(self, handler):
        result = handler(self)
        if self.source_period is None:
            result.pop('source_period', None)
        return result


class PersonalityProfile(StrictModel):
    items: dict[str, PersonalityItem] = Field(default_factory=dict)
    evidence: dict[str, DevelopmentEvidence] = Field(default_factory=dict)
    applied: list[str] = Field(default_factory=list)
    seen_sources: list[str] = Field(default_factory=list)


class ReproductionPolicy(StrictModel):
    # Narrative game rules, not medical estimates. Persist with the world.
    protected: float = Field(default=0.01, ge=0, le=1)
    unprotected: float = Field(default=0.2, ge=0, le=1)
    unknown: float = Field(default=0, ge=0, le=1)
    child_weights: list[float] = Field(default_factory=lambda: [0.98, 0.019, 0.001], min_length=1, max_length=8)
    gestation_days: int = Field(default=280, ge=1, le=1000)
    adult_age: int = Field(default=18, ge=18)
    shared_family_name: bool = True

    @model_validator(mode='after')
    def valid_weights(self):
        if any(x < 0 for x in self.child_weights) or sum(self.child_weights) <= 0:
            raise ValueError('invalid child count weights')
        return self


class ReproductiveEvent(StrictModel):
    id: str
    participants: list[str]
    gestational_actor_id: str
    impregnating_actor_id: str
    protection: Literal['protected', 'unprotected', 'unknown']
    source_event_id: str
    evidence: str
    turn_id: int
    earliest_minute: int = Field(ge=0)
    latest_minute: int = Field(ge=0)
    exact_minute: int | None = Field(default=None, ge=0)
    conceived: bool
    pregnancy_id: str | None = None
    closed: bool = False
    policy: ReproductionPolicy


class ChildOutcome(StrictModel):
    id: str
    sex: Literal['female', 'male']


class Pregnancy(StrictModel):
    local_due: ClockOffset | None = None

    @model_serializer(mode="wrap")
    def optional_local_deadline(self, handler):
        record = handler(self)
        if self.local_due is None:
            record.pop("local_due", None)
        return record

    id: str
    event_id: str
    gestational_actor_id: str
    parent_ids: list[str]
    status: Literal['active', 'due', 'born'] = 'active'
    earliest_minute: int = Field(ge=0)
    latest_minute: int = Field(ge=0)
    conception_minute: int | None = Field(default=None, ge=0)
    due_minute: int = Field(ge=0)
    children: list[ChildOutcome] = Field(min_length=1, max_length=8)
    birth_event_id: str | None = None
    birth_minute: int | None = None
    fact_id: str
    count_fact_id: str
    sex_fact_ids: dict[str, str]


class NamingDecision(StrictModel):
    id: str
    pregnancy_id: str
    child_id: str
    components: dict[str, str]
    display_name: str | None = None
    status: Literal['proposed', 'agreed', 'cancelled', 'replaced']
    decision_actor_ids: list[str]
    delegated_to: str | None = None
    established: bool = False
    source_event_id: str
    evidence: str
    fact_id: str
    replaces: str | None = None



class AppearanceFeature(StrictModel):
    category: Literal['intrinsic', 'body', 'modification', 'presentation', 'condition']
    kind: Literal['eye_color', 'natural_hair_color', 'skin', 'face', 'build', 'height', 'scar', 'tattoo', 'piercing', 'hairstyle', 'facial_hair', 'cosmetic', 'condition']
    text: str = Field(default='', max_length=600)
    revision: int = Field(default=1, ge=1)
    condition_id: str | None = None
    source_event_id: str | None = None
    fact_id: str | None = None
    evidence: str = ''


    @model_validator(mode='after')
    def valid_visual_feature(self):
        from backend.runtime_v3.appearance import KINDS
        if self.kind not in KINDS[self.category]: raise ValueError('appearance category/kind mismatch')
        if self.category=='condition':
            if not self.condition_id or self.text: raise ValueError('condition visual must reference #38, without a copied description')
        elif self.condition_id or not self.text.strip(): raise ValueError('cosmetic trait must have text, not a condition link')
        return self


class AppearanceProfile(StrictModel):
    items: dict[str, AppearanceFeature] = Field(default_factory=dict, max_length=48)
    # Verbatim unclassified import. Never infer structured traits from old prose.
    legacy_text: str = ''
    applied: list[str] = Field(default_factory=list)


class PortraitCrop(StrictModel):
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    zoom: float = Field(default=1.0, ge=1, le=4)


class ProceduralPortrait(StrictModel):
    """Versioned presentation only; never evidence for Appearance or Knowledge."""
    version: Literal[1] = 1
    seed: str = Field(pattern=r'^[a-f0-9]{32}$')
    form: Literal['neutral', 'human'] = 'neutral'
    stage: Literal['unknown', 'infant', 'child', 'adolescent', 'adult'] = 'unknown'
    face: int = Field(default=0, ge=0, le=6)
    hair: int = Field(default=0, ge=0, le=7)
    skin: int = Field(default=0, ge=0, le=6)
    eyes: int = Field(default=0, ge=0, le=7)
    clothing: int = Field(default=0, ge=0, le=7)
    accessory: int = Field(default=0, ge=0, le=7)
    palette: int = Field(default=0, ge=0, le=6)
    visual_age: Literal['infant','child','adolescent','young_adult','mature_adult','elderly'] | None = None
    # Explicit artistic intent is independent of canonical developmental stage.
    visual_age_mode: Literal['auto','manual'] | None = None
    # Optional material overrides. Absent keys retain the exact original v1 SVG.
    hair_color: int | None = Field(default=None, ge=0, le=6)
    clothing_color: int | None = Field(default=None, ge=0, le=6)

    @model_serializer(mode='wrap')
    def _sparse_colors(self, handler):
        result=handler(self)
        for key in ('hair_color','clothing_color','visual_age','visual_age_mode','face_revision','eye_revision','cheek_revision','nose_revision','body_revision','eye_shape','nose_shape','lip_shape','body_build','accent_color','face_detail','eyewear'):
            if result.get(key) is None: result.pop(key,None)
        return result


FacialHair = Literal['clean_shaven', 'stubble', 'mustache', 'short_beard', 'full_beard']


class ProceduralPortraitV2(ProceduralPortrait):
    version: Literal[2]
    body_frame: Literal['male', 'female', 'neutral']
    facial_hair: FacialHair

    @model_validator(mode='after')
    def valid_facial_hair(self):
        visual = self.visual_age or self.stage
        if self.facial_hair != 'clean_shaven' and (
                self.form != 'human' or visual not in ('adult','young_adult','mature_adult','elderly')):
            raise ValueError('Растительность на лице требует взрослой человеческой иллюстрации.')
        return self


class ProceduralPortraitV3(ProceduralPortraitV2):
    version: Literal[3]
    facial_hair: FacialHair | Literal['goatee', 'sideburns']
    # Keep each unedited layer of a historical plate exactly as it was painted.
    base_version: Literal[1, 2] = 2
    hairstyle: str | None = None
    garment: str | None = None
    visage: str | None = None
    face_revision: Literal[2, 3, 4] | None = None
    eye_revision: Literal[2] | None = None
    cheek_revision: Literal[2] | None = None
    nose_revision: Literal[2] | None = None
    body_revision: Literal[2, 3] | None = None
    hair_color: int | None = Field(default=None, ge=0, le=15)
    clothing_color: int | None = Field(default=None, ge=0, le=19)
    accent_color: int | None = Field(default=None, ge=0, le=19)
    face_detail: Literal['none','freckles','beauty_mark','brow_scar','cheek_scar','dimples'] | None = None
    eyewear: Literal['none','round_wire','rectangular','cat_eye'] | None = None
    body_build: Literal['slender','average','broad','full','athletic','stocky'] | None = None
    eye_shape: Literal['almond','open','hooded','upturned','downturned','deep_set'] | None = None
    nose_shape: Literal['straight','rounded','arched','upturned','broad_base','aquiline'] | None = None
    lip_shape: Literal['defined','full','fine','cupid','wide','lower_full'] | None = None
    skin_swatch: bool = False
    eye_swatch: bool = False

    @model_validator(mode='after')
    def catalogue_layers(self):
        from backend.runtime_v3.portrait_catalog import STYLES
        for key, value in [('hair', self.hairstyle), ('clothing', self.garment), ('face', self.visage)]:
            if value is not None and value not in STYLES[key]:
                raise ValueError('Неизвестный вариант иллюстрации: ' + key)
        return self


class ProceduralPortraitV4(StrictModel):
    version: Literal[4]
    art_revision: Literal[1]
    art_style: Literal['anime', 'semi_realistic']
    seed: str = Field(pattern=r'^[a-f0-9]{32}$')
    palette: int = Field(ge=0, le=6)
    form: Literal['human', 'neutral']
    body_frame: Literal['male', 'female', 'neutral']
    stage: Literal['unknown', 'infant', 'child', 'adolescent', 'adult']
    visual_age: Literal['infant','child','adolescent','young_adult','mature_adult','elderly'] | None = None
    visual_age_mode: Literal['auto','manual'] | None = None
    traits: dict[str, str]
    manual_traits: list[str] = Field(default_factory=list, max_length=18)

    @model_serializer(mode='wrap')
    def sparse_age(self, handler):
        result={key:value for key,value in handler(self).items() if value is not None}
        if not self.manual_traits: result.pop('manual_traits',None)
        return result

    @model_validator(mode='after')
    def supported_art(self):
        from backend.runtime_v3.portrait_catalog import ILLUSTRATION_STYLES
        if not set(self.manual_traits)<=ILLUSTRATION_STYLES.keys() or len(set(self.manual_traits))!=len(self.manual_traits):
            raise ValueError('Неизвестная ручная черта.')
        if self.traits.keys() != ILLUSTRATION_STYLES.keys() or any(
                value not in ILLUSTRATION_STYLES[key] for key, value in self.traits.items()):
            raise ValueError('Неизвестный вариант рисунка.')
        if self.traits['facial_hair'] != 'clean_shaven' and (
                self.form != 'human' or (self.visual_age or self.stage) not in ('adult','young_adult','mature_adult','elderly')):
            raise ValueError('Растительность на лице требует взрослой человеческой иллюстрации.')
        return self


PortraitDescriptor = ProceduralPortrait | ProceduralPortraitV2 | ProceduralPortraitV3 | ProceduralPortraitV4


class PortraitReference(StrictModel):
    form_id: str | None = None
    id: str = Field(pattern=r'^[a-f0-9]{32}$')
    asset_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    width: int = Field(ge=256, le=4096)
    height: int = Field(ge=256, le=4096)
    crop: PortraitCrop = Field(default_factory=PortraitCrop)
    stage: Literal['unknown', 'infant', 'child', 'adolescent', 'adult'] = 'unknown'
    min_age: int | None = Field(default=None, ge=0, le=10000)
    max_age: int | None = Field(default=None, ge=0, le=10000)
    label: str = Field(default='', max_length=120)
    order: int = Field(default=0, ge=0)
    deleted: bool = False

    @model_validator(mode='after')
    def valid_period(self):
        if self.min_age is not None and self.max_age is not None and self.min_age > self.max_age:
            raise ValueError('invalid portrait period')
        return self


    @model_serializer(mode="wrap")
    def optional_form(self, handler):
        record = handler(self)
        if self.form_id is None:
            record.pop("form_id", None)
        return record


class Ability(StrictModel):
    description: str = Field(min_length=1)
    source: str = Field(min_length=1)
    limits: str = ''


class Nature(StrictModel):
    kind: Literal['human', 'nonhuman', 'unknown']
    source: str = Field(min_length=1)
    species: str = ''
    traits: str = ''
    development: Literal['human', 'inapplicable', 'unknown'] = 'unknown'
    reproduction: Literal['applicable', 'inapplicable', 'unknown'] = 'unknown'
    needs: dict[str, str] = Field(default_factory=dict)
    abilities: dict[str, Ability] = Field(default_factory=dict)
    created_date: str | None = None
    creator_id: str | None = None
    # Only for a distinct entity derived from an established person. Continuing
    # as the same person changes their existing form and retains their ID.
    origin_actor_id: str | None = None
    native_space_id: str | None = None
    fact_id: str | None = None
    independent: bool | None = None
    # A clock exception is an explicit rule, independent of appearance/maturity.
    personal_rate: ClockRate | None = None
    acts_in_stopped_time: bool | None = None


class PublicIdentity(StrictModel):
    display_name: str = Field(min_length=1)
    identity_components: dict[str, str] = Field(default_factory=dict)
    context: str = ''
    legend: str = ''
    form_id: str | None = None
    space_id: str | None = None
    fact_id: str | None = None


class CharacterForm(StrictModel):
    name: str = Field(min_length=1)
    appearance: str = ''
    apparent_age: str = ''
    fact_id: str | None = None


class Manifestation(StrictModel):
    form_id: str | None = None
    visibility: Literal['visible', 'partial', 'invisible'] = 'visible'
    visible_part: str = ''

    @model_validator(mode='after')
    def partial_description(self):
        if bool(self.visible_part.strip()) != (self.visibility == 'partial'):
            raise ValueError('Укажите видимую часть только при частичном проявлении.')
        return self


class Character(StrictModel):
    nature: Nature | None = None
    true_name_fact_id: str | None = None
    public_identities: dict[str, PublicIdentity] = Field(default_factory=dict)
    forms: dict[str, CharacterForm] = Field(default_factory=dict)
    manifestation: Manifestation | None = None
    id: str
    location_id: str | None = None
    situation: str = ''
    birth_date: str | None = None
    life_status: Literal['alive', 'dead', 'missing', 'unknown'] = 'unknown'
    death_date: str | None = None
    death_minute: int | None = Field(default=None, ge=0)
    life_fact_id: str | None = None
    display_name: str | None = Field(default=None, min_length=1)
    name_history: list[NameChange] = Field(default_factory=list)
    capabilities: Capabilities = Field(default_factory=Capabilities)
    developmental_stage: Literal['unknown', 'infant', 'child', 'adolescent', 'adult'] = 'unknown'
    parentage_complete_fact_id: str | None = None
    reproductive_capability: Literal['can_become_pregnant', 'can_impregnate', 'neither', 'unknown'] = 'unknown'
    biological_sex: Literal['female', 'male'] | None = None
    identity_components: dict[str, str] = Field(default_factory=dict)
    birth_provenance: dict[str, str | int | None] = Field(default_factory=dict)
    birth_date_provenance: dict[str, str | int | None] = Field(default_factory=dict)
    appearance: AppearanceProfile = Field(default_factory=AppearanceProfile)
    procedural_portrait: PortraitDescriptor | None = None
    portrait_mode: Literal['auto', 'procedural'] = 'auto'
    portraits: list[PortraitReference] = Field(default_factory=list, max_length=128)
    personality: PersonalityProfile | None = None
    values: dict[str, DurableValue] | None = None
    physical_state: str = ''
    emotion: str = ''
    emotion_source_sequence: int | None = None
    goals: list[Motivation] = Field(default_factory=list)
    intentions: list[Motivation] = Field(default_factory=list)
    obligations: list[Motivation] = Field(default_factory=list)

    @model_validator(mode='before')
    @classmethod
    def legacy_motivations(cls, value):
        if not isinstance(value, dict): return value
        value = deepcopy(value)
        for field in ('goals', 'intentions', 'obligations'):
            if not isinstance(value.get(field, []), list):continue  # Let Pydantic report the container's exact field.
            value[field] = [dict(id=identity(field, value.get('id'), i, item), text=item)
                if isinstance(item, str) else item for i, item in enumerate(value.get(field, []))]
        return value

    @model_serializer(mode='wrap')
    def _recorded_death_time(self, handler):
        result = handler(self)
        for key in ('nature','true_name_fact_id','manifestation','death_date','death_minute'):
            if result.get(key) is None:
                result.pop(key,None)
        for key in ('forms', 'public_identities'):
            if not result.get(key): result.pop(key, None)
        return result


class SpaceRules(StrictModel):
    rate: ClockRate = '1'
    travel: str = ''
    communication: list[str] | None = None


class Location(StrictModel):
    space: SpaceRules | None = None
    id: str
    name: str
    description: str = ''
    parent_id: str | None = None
    kind: str = Field(default='unknown', min_length=1)
    aliases: list[str] = Field(default_factory=list)


    @model_serializer(mode='wrap')
    def optional_space(self, handler):
        value = handler(self)
        if self.space is None:
            value.pop('space', None)
        return value


class SocialPhase(StrictModel):
    """One immutable identity/phase; closing never replaces earlier chronology."""
    id: str = Field(min_length=1)
    status: Literal['active', 'closed'] = 'active'
    since: int | None = Field(default=None, ge=0)
    until: int | None = Field(default=None, ge=0)
    since_date: str | None = None
    until_date: str | None = None
    context: str = ''
    evidence: str = ''
    source_turn: int | None = Field(default=None, ge=0)
    fact_id: str | None = None
    closure_fact_id: str | None = None
    outcome: str = ''


class Residence(SocialPhase):
    actor_id: str
    location_id: str


class NarrativeRole(SocialPhase):
    actor_id: str
    kind: str = Field(min_length=1)
    title: str = Field(min_length=1)
    organization_id: str | None = None
    field: str | None = None


class Organization(SocialPhase):
    name: str = Field(min_length=1)
    kind: str = Field(default='unknown', min_length=1)
    status: Literal['active', 'closed', 'unknown'] = 'unknown'
    aliases: list[str] = Field(default_factory=list)
    location_ids: list[str] = Field(default_factory=list)
    name_history: list[NameChange] = Field(default_factory=list)


class Claim(StrictModel):
    """Explicit single-valued slot. Never inferred by comparing prose."""
    subject_id: str = Field(min_length=1, max_length=200)
    predicate: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=500)
    scope: str = Field(default='', max_length=200)


class Fact(StrictModel):
    id: str
    text: str
    visibility: Literal['public', 'secret'] = 'public'
    story_secret: bool = False
    secret_subject_ids: list[str] = Field(default_factory=list)
    # Authored ownership, never a substitute for current Knowledge.
    secret_keeper_ids: list[str] = Field(default_factory=list)
    secret_biography_ids: list[str] = Field(default_factory=list)
    secret_existence: Literal['hidden', 'discoverable'] = 'hidden'
    origin_remote_event_id: str | None = None
    character_ids: list[str] = Field(default_factory=list)
    claim: Claim | None = None


class Knowledge(StrictModel):
    confirmed_once: bool = False
    actor_id: str
    fact_id: str
    status: Literal['known', 'suspected', 'unknown', 'outdated', 'refuted', 'superseded'] = 'known'
    revision: int = Field(default=0, ge=0)
    source_event_id: str | None = None
    evidence: str = ''
    source_turn: int | None = Field(default=None, ge=0)
    replaced_by: str | None = None


class Relationship(StrictModel):
    source_id: str
    target_id: str
    dimensions: dict[str, float] = Field(default_factory=dict)
    context: str = ''


class Thread(StrictModel):
    # None preserves authored/legacy visibility; new extracted lines are source-bound.
    discovered_by: list[str] | None = None
    source_event_id: str | None = None
    stakes_for: list[str] = Field(default_factory=list, max_length=8)
    favorable_path: FavorablePath | None = None
    id: str
    description: str
    character_ids: list[str] = Field(default_factory=list)
    status: Literal['active', 'developing', 'dormant', 'resolved', 'paused'] = 'active'
    state: str = ''
    relevance: float = Field(default=0.5, ge=0, le=1)


class CallEvidence(StrictModel):
    source_id: str
    actor_id: str
    quote: str
    assertion: Literal['proposal', 'assent', 'cancellation', 'outcome']


class ScheduledEvent(StrictModel):
    id: str
    time_semantics: Literal['legacy', 'explicit'] = 'legacy'
    description: str
    character_ids: list[str] = Field(default_factory=list)
    due_minute: int | None = Field(default=None, ge=0)
    status: Literal['pending', 'resolved', 'cancelled'] = 'pending'
    condition: str = ''
    type: str = 'event'
    location_id: str | None = None
    interrupts: bool = False
    last_attempt_minute: int | None = Field(default=None, ge=0)
    temporal: TemporalValue | None = None
    time_reference_minute: int | None = Field(default=None, ge=0)
    commitment: bool = False  # Legacy scheduled events keep their original semantics.
    end_temporal: TemporalValue | None = None
    depends_on: list[str] = Field(default_factory=list, max_length=16)
    started_minute: int | None = Field(default=None, ge=0)
    outcome: Literal['', 'fulfilled', 'blocked', 'missed', 'cancelled', 'dependency_cancelled'] = ''
    evidence: str = ''
    source_turn: int | None = Field(default=None, ge=0)
    remote_source_ids: list[str] = Field(default_factory=list, max_length=8)
    remote_call_id: str | None = None
    call_evidence: list[CallEvidence] = Field(default_factory=list, max_length=8)
    call_time_source_id: str | None = None


class SignificantPossession(StrictModel):
    """Continuity identity, never equipment or a general inventory entry."""
    id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=160)
    kind: str = Field(min_length=1, max_length=80)
    owner_id: str | None = None
    holder_id: str | None = None
    location_id: str | None = None
    status: Literal['unknown', 'available', 'lost', 'destroyed'] = 'unknown'
    revision: int = Field(default=0, ge=0)
    fact_id: str | None = None
    field_facts: dict[Literal['owner_id', 'holder_id', 'location_id', 'status'], str] = Field(default_factory=dict)
    source_event_id: str | None = None
    source_turn: int | None = None
    applied: dict[str, str] = Field(default_factory=dict)


from backend.runtime_v3.smartphone_models import CATALOG_FIELDS, SmartphoneState


class WorldStateV3(StrictModel):
    smartphone: SmartphoneState = Field(default_factory=SmartphoneState)
    contacts: dict[str, Contact] = Field(default_factory=dict)
    conversations: dict[str, Conversation] = Field(default_factory=dict)
    remote_events: dict[str, RemoteEvent] = Field(default_factory=dict)
    meta: Meta = Field(default_factory=Meta)
    camera: Camera
    characters: dict[str, Character]
    locations: dict[str, Location] = Field(default_factory=dict)
    facts: dict[str, Fact] = Field(default_factory=dict)
    knowledge: dict[str, Knowledge] = Field(default_factory=dict)
    relationships: dict[str, Relationship] = Field(default_factory=dict)
    threads: dict[str, Thread] = Field(default_factory=dict)
    scheduled_events: dict[str, ScheduledEvent] = Field(default_factory=dict)
    objective_relations: dict[str, ObjectiveRelation] = Field(default_factory=dict)
    conditions: dict[str, Condition] = Field(default_factory=dict)
    residences: dict[str, Residence] = Field(default_factory=dict)
    roles: dict[str, NarrativeRole] = Field(default_factory=dict)
    organizations: dict[str, Organization] = Field(default_factory=dict)
    reproduction_policy: ReproductionPolicy = Field(default_factory=ReproductionPolicy)
    reproductive_events: dict[str, ReproductiveEvent] = Field(default_factory=dict)
    pregnancies: dict[str, Pregnancy] = Field(default_factory=dict)
    naming_decisions: dict[str, NamingDecision] = Field(default_factory=dict)
    possessions: dict[str, SignificantPossession] = Field(default_factory=dict)


def fatal(message, code='current_state_invalid', repairable=False, **path):
    raise StructuralDeltaError('Runtime v3: ' + message, code=code, repairable=repairable, **path)


def assert_world_state_v3_invariants(state, before=None):
    from backend.runtime_v3.birth_identity import compatible_state
    state = compatible_state(state)
    from backend.runtime_v3.knowledge import salvage, slot
    state = salvage(state)
    state = salvage_calendar_data(state)
    from backend.runtime_v3.values import salvage_values
    from backend.runtime_v3.lifecycle import salvage_metadata
    salvage_values(state)
    from backend.runtime_v3.appearance import salvage_profiles as salvage_appearance
    salvage_appearance(state)
    from backend.runtime_v3.possessions import salvage_possessions
    salvage_possessions(state)
    salvage_metadata(state)
    from backend.runtime_v3.life import salvage_life_data
    state = salvage_life_data(state)
    try:
        value = WorldStateV3.model_validate(state).model_dump()
    except ValidationError as exc:
        # A nested error may contain a sealed letter (or another private fact).
        # Keep actionable structural paths/types, never serialize input values.
        details = [{'loc': list(e['loc']), 'type': e['type']} for e in exc.errors(include_input=False, include_context=False)]
        fatal('Некорректная схема WorldState: ' + json.dumps(details, ensure_ascii=False), 'current_state_schema_invalid')
    actors, locations = value['characters'], value['locations']
    meta = value['meta']
    if clocks := meta.get('clocks'):
        from fractions import Fraction
        for key, records in [('spaces', {lid for lid, place in locations.items() if place.get('space') is not None}), ('actors', actors.keys())]:
            if any(cid not in records or Fraction(offset) + meta['world_time'] < 0 for cid, offset in clocks[key].items()):
                fatal('Недопустимая ссылка или отрицательная минута локальных часов.', 'clock_reference_invalid')
    if 'narrative_detail' not in state.get('meta', {}):
        # Legacy immutable snapshots retain their shape. Readers resolve balanced.
        meta.pop('narrative_detail', None)
    if meta['current_protagonist_id'] is not None and meta['current_protagonist_id'] not in actors:
        fatal('неизвестный главный герой')
    from backend.runtime_v3.smartphone import validate_links
    try:
        validate_links(value)
    except ValueError as exc:
        fatal(str(exc),'smartphone_reference_invalid')
    open_periods = []
    for period in meta['protagonist_periods']:
        if period['actor_id'] not in actors or period['since'] > meta['world_time'] or period['until'] is not None and not period['since'] <= period['until'] <= meta['world_time']:
            fatal('некорректный период управления')
        if period['until'] is None: open_periods.append(period)
    if len(open_periods)>1 or open_periods and open_periods[0]['actor_id']!=meta['current_protagonist_id']:
        fatal('несогласованные периоды главного героя')
    for field in ('subject_id','pov_actor_id'):
        if value['camera'][field] is not None and value['camera'][field] not in actors:
            fatal('неизвестный персонаж камеры/POV')
    for section in ('characters', 'locations', 'facts', 'threads', 'scheduled_events'):
        for key, record in value[section].items():
            if not key or record['id'] != key:
                fatal('конфликт canonical ID', section=section, entity=key)
    for cid,actor in actors.items():
        for field in ('goals','intentions','obligations'):
            ids=[r['id'] for r in actor[field]]
            if len(ids)!=len(set(ids)):
                fatal('повторный motivation ID', section=field, entity=cid)
    camera = value['camera']
    if camera['location_id'] is not None and camera['location_id'] not in locations:
        fatal('неизвестное место камеры')
    present = camera['present_character_ids']
    if len(set(present)) != len(present) or set(present) - actors.keys():
        fatal('неизвестные или повторные участники камеры')
    if camera['controlled_actor_id'] is not None and camera['controlled_actor_id'] not in actors:
        fatal('неизвестный controlled actor')
    if camera['mode'] == 'actor' and camera['controlled_actor_id'] not in present and actors.get(camera['controlled_actor_id'], {}).get('life_status') != 'dead':
        fatal('controlled actor отсутствует в камере')
    observed = camera['observed_character_ids']
    if len(set(observed)) != len(observed) or set(observed) & set(present) or set(observed) - actors.keys():
        fatal('некорректные наблюдаемые участники камеры')
    remote = camera['remote_interactions']
    if len({r['actor_id'] for r in remote}) != len(remote):
        fatal('повторный участник удалённого взаимодействия')
    for interaction in remote:
        if interaction['actor_id'] not in actors or interaction['actor_id'] in present + observed or interaction['last_active_turn'] > value['meta']['turn_id']:
            fatal('некорректный участник удалённого взаимодействия')
    for cid, actor in actors.items():
        if actor['location_id'] is not None and actor['location_id'] not in locations:
            fatal('неизвестное место персонажа', entity=cid)
        if cid in present and actor['location_id'] != camera['location_id']:
            fatal('позиция участника не совпадает с камерой', entity=cid)
    claim_values = {}
    for key, item in value['knowledge'].items():
        if item['actor_id'] not in actors or item['fact_id'] not in value['facts'] or key != item['actor_id'] + ':' + item['fact_id']:
            fatal('повреждена ссылка текущего Knowledge', entity=key)
        if item['replaced_by'] is not None and item['replaced_by'] not in value['facts']:
            fatal('повреждена ссылка исправления Knowledge', entity=key)
        claim_slot = slot(value['facts'][item['fact_id']])
        if item['status'] == 'known' and claim_slot:
            slot_key = (item['actor_id'], claim_slot)
            claim_value = value['facts'][item['fact_id']]['claim']['value']
            if slot_key in claim_values and claim_values[slot_key] != claim_value:
                fatal('противоречащие текущие Knowledge одного слота', entity=key)
            claim_values[slot_key] = claim_value
    for key, item in value['relationships'].items():
        if item['source_id'] not in actors or item['target_id'] not in actors or key != item['source_id'] + ':' + item['target_id']:
            fatal('повреждена ссылка отношения', entity=key)
        if set(item['dimensions']) - set(RELATION_DIMENSIONS) or any(not -100 <= n <= 100 for n in item['dimensions'].values()):
            fatal('повреждено измерение отношений', entity=key)
    for section in ('facts', 'threads', 'scheduled_events'):
        for key, item in value[section].items():
            if set(item['character_ids']) - actors.keys():
                fatal('неизвестный связанный персонаж', section=section, entity=key)
    for item in value['facts'].values():
        if set(item['secret_subject_ids']) - actors.keys() or (not item['story_secret'] and item['secret_subject_ids']):
            fatal('Некорректные субъекты сюжетной тайны', section='facts', entity=item['id'])
        if (set(item['secret_keeper_ids']) - actors.keys() or
                (item['secret_keeper_ids'] and not item['story_secret']) or
                len(set(item['secret_keeper_ids'])) != len(item['secret_keeper_ids'])):
            fatal('Некорректные хранители собственной тайны', section='facts', entity=item['id'])
        if (set(item['secret_biography_ids']) - actors.keys() or
                (item['secret_biography_ids'] and not item['story_secret']) or
                len(set(item['secret_biography_ids'])) != len(item['secret_biography_ids'])):
            fatal('Некорректные субъекты биографической тайны', section='facts', entity=item['id'])
    from backend.runtime_v3.secrets import validate_disclosures
    validate_disclosures(value)
    for item in value['threads'].values():
        if (set(item['stakes_for']) | set(item.get('discovered_by') or [])) - actors.keys():
            fatal('неизвестный участник последствий линии', section='threads', entity=item['id'])
    for item in value['scheduled_events'].values():
        if item['location_id'] is not None and item['location_id'] not in locations:
            fatal('неизвестное место scheduled event', section='scheduled_events', entity=item['id'])
    from backend.runtime_v3.life import validate_life_state
    try: validate_life_state(value)
    except ValueError as exc: fatal(str(exc), 'life_state_invalid')
    from backend.runtime_v3.residence import validate_residence_state
    try: validate_residence_state(value)
    except ValueError as exc: fatal(str(exc), 'residence_state_invalid')
    from backend.runtime_v3.reproduction import validate_reproduction
    try: validate_reproduction(value)
    except ValueError as exc: fatal(str(exc), 'reproduction_state_invalid')
    from backend.runtime_v3.remote import validate_state as validate_remote
    validate_remote(value)
    if before and (value['meta']['world_time'] < before['meta']['world_time'] or value['meta']['turn_id'] < before['meta']['turn_id']):
        fatal('время или номер хода движется назад')
    return value


@dataclass
class WorldHistoryV3:
    """A single append-only batch. Records may be incomplete legacy payloads."""
    turns: list = field(default_factory=list)
    events: list = field(default_factory=list)
    movements: list = field(default_factory=list)
    knowledge_acquisitions: list = field(default_factory=list)
    relationship_changes: list = field(default_factory=list)
    state_changes: list = field(default_factory=list)
    legacy: list = field(default_factory=list)

    def to_dict(self):
        return deepcopy(vars(self))


@dataclass(frozen=True)
class StatePatch:
    """Internal mutation plan; never exposed as the extraction schema."""
    before_hash: str
    meta: dict
    camera: dict
    upserts: dict

    def apply(self, before):
        import json
        before = assert_world_state_v3_invariants(before)
        def matches(snapshot):
            encoded = json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()
            return sha256(encoded).hexdigest() == self.before_hash

        if not matches(before):
            # Recorded patches used either the #276 shape or the initial #277
            # normalizer, which filled every absent catalog field before hashing.
            phone = before["smartphone"]
            expanded = {key: {} for key in CATALOG_FIELDS}
            expanded.update(activity_index=0)
            expanded.update(phone)
            sparse = {key: value for key, value in phone.items() if key not in CATALOG_FIELDS or value}
            if not any(matches(dict(before, smartphone=variant)) for variant in (expanded, sparse)):
                fatal('patch создан для другого состояния', 'stale_patch')
        result = deepcopy(before)
        for section, records in self.upserts.items():
            if section == 'smartphone':
                for key,value in records.items():
                    if key in ('sequence','last_considered','activity_index'):
                        result[section][key] = value
                    elif key in ('publications','reactions','articles','questions','listings','vacancies','invitations','attendance_plans'):
                        result[section].setdefault(key, {}).update(deepcopy(value))
                    else:
                        fatal('неизвестное изменение приложения')
                continue
            if section not in ('characters', 'locations', 'facts', 'knowledge', 'relationships', 'threads', 'scheduled_events', 'objective_relations', 'conditions', 'residences', 'roles', 'organizations', 'reproductive_events', 'pregnancies', 'naming_decisions', 'possessions', 'contacts', 'conversations', 'remote_events'):
                fatal('неизвестная секция patch')
            result.setdefault(section, {}).update(deepcopy(records))
        result['meta'], result['camera'] = deepcopy(self.meta), deepcopy(self.camera)
        return assert_world_state_v3_invariants(result, before)


def salvage_calendar_data(state):
    """Read boundary only: preserve old snapshots, degrade optional additions locally.

    New imports are validated strictly before confirmation. Malformed old optional
    data is logged and ignored in the read projection; stored history is untouched.
    """
    import logging
    from backend.runtime_v3.calendar import date_parts
    state = deepcopy(state)
    if not isinstance(state, dict): return state
    meta = state.get('meta', {})
    cal = meta.get('calendar') if isinstance(meta,dict) else None
    profile = {}
    if isinstance(cal,dict):
        profile = cal.get('profile') or {}
        try:
            # Salvage individual optional observances/seasons, keeping the rest.
            base = {k:v for k,v in profile.items() if k not in ('observances','seasons')}
            valid_profile = CalendarProfile.model_validate(base).model_dump()
            for field, model in (('observances',Observance),('seasons',Season)):
                items = profile.get(field,[])
                if not isinstance(items,list): items=[]
                seen = set()
                for item in items[:128 if field=='observances' else 24]:
                    try:
                        item = model.model_validate(item).model_dump()
                        date_parts(f"2000-{item['month']:02d}-{item['day']:02d}",valid_profile)
                        key = item.get('id', (item['month'],item['day']))
                        if key in seen: raise ValueError('duplicate calendar entry')
                        seen.add(key)
                        valid_profile[field].append(item)
                    except (ValueError,TypeError,KeyError):
                        logging.getLogger(__name__).warning('Ignoring malformed optional calendar %s entry',field)
            profile = valid_profile
        except (ValueError,TypeError,AttributeError):
            logging.getLogger(__name__).warning('Ignoring invalid calendar profile; retaining relative time')
            profile = CalendarProfile().model_dump()
            cal['start_date'] = None
            if type(cal.get('start_weekday')) is int: cal['start_weekday'] %= 7
        cal['profile'] = profile
        if cal.get('start_date') is not None:
            try: date_parts(cal['start_date'],profile)
            except (ValueError,TypeError):
                logging.getLogger(__name__).warning('Ignoring invalid optional calendar start_date')
                cal['start_date']=None
    characters = state.get('characters',{})
    if isinstance(characters,dict):
        for character in characters.values():
            if not isinstance(character,dict): continue
            if character.get('birth_date') is not None:
                try: date_parts(character['birth_date'],profile)
                except (ValueError,TypeError):
                    logging.getLogger(__name__).warning('Ignoring invalid optional birth_date for %s',character.get('id'))
                    character['birth_date']=None
    scheduled = state.get('scheduled_events',{})
    if isinstance(scheduled,dict):
        for event in scheduled.values():
            if not isinstance(event,dict): continue
            for key in ('temporal', 'end_temporal'):
                if event.get(key) is not None:
                    try: event[key] = TemporalValue.model_validate(event[key]).model_dump()
                    except (ValueError,TypeError):
                        logging.getLogger(__name__).warning('Ignoring invalid optional scheduled %s for %s',key,event.get('id'))
                        event[key]=None
            for key in ('commitment', 'depends_on', 'started_minute', 'outcome', 'evidence', 'source_turn'):
                if key not in event: continue
                try:
                    ScheduledEvent.model_validate(dict(id='check', description='', **{key:event[key]}))
                except (ValueError, TypeError):
                    logging.getLogger(__name__).warning('Ignoring invalid optional commitment %s for %s',key,event.get('id'))
                    event.pop(key)

            reference = event.get('time_reference_minute')
            if reference is not None and (type(reference) is not int or reference < 0):
                logging.getLogger(__name__).warning('Ignoring invalid temporal reference for %s',event.get('id'))
                event['time_reference_minute']=None
    if isinstance(scheduled, dict) and all(isinstance(e, dict) for e in scheduled.values()):
        from backend.runtime_v3.commitments import invalid_dependencies
        for eid in sorted(invalid_dependencies(scheduled)):
            logging.getLogger(__name__).warning('Ignoring invalid optional commitment dependencies for %s',eid)
            scheduled[eid]['depends_on']=[]
    return state
