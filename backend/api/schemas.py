from typing import Literal
from backend.repositories.presentation import ThemeId
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

class DTO(BaseModel):
    model_config = ConfigDict(extra='forbid')

class ModelConfig(DTO):
    budget_mode: Literal['auto', 'manual'] | None = None

    @model_validator(mode='before')
    @classmethod
    def budget_default(cls, values):
        if isinstance(values, dict) and values.get('budget_mode') == 'manual' and 'context_length' not in values:
            raise ValueError('Укажите проверенное окно контекста для ручного режима.')
        # Preserve the validation boundary of previously accepted payloads.
        if isinstance(values, dict) and values.get('budget_mode') is None and isinstance(values.get('context_length'), int) and values['context_length'] < 8192:
            raise ValueError('Для старой конфигурации контекст должен быть не меньше 8192. Для меньшего окна выберите ручной режим.')
        # Old clients supplied numbers. Opt in only for genuinely new configs.
        if isinstance(values, dict) and not values.keys() & {'budget_mode', 'context_length', 'max_tokens', 'update_tokens', 'auto_context'}:
            return dict(values, budget_mode='auto')
        return values

    provider: Literal['local', 'deepseek', 'compatible'] = 'local'
    model: str = Field(min_length=1, max_length=300)
    context_length: int = Field(default=32768, ge=2048)
    temperature: float = Field(default=0.8, ge=0, le=1.5)
    max_tokens: int = Field(default=2000, ge=256, le=1048576)
    thinking: Literal['off','low','high'] = 'off'
    auto_context: bool = False
    recent_turns: int = Field(default=6, ge=2, le=20)
    memory_batch: int = Field(default=4, ge=2, le=20, exclude=True)  # Accept old client preferences.
    update_tokens: int = Field(default=4096, ge=1024, le=1048576)

class Credential(DTO):
    api_key: SecretStr | None = None
    def key(self):
        return self.api_key.get_secret_value() if self.api_key else None

class Generation(Credential):
    kind: Literal['idea', 'summary']
    text: str = Field(default='', max_length=100000)
    revision: int = Field(ge=0)
    config: ModelConfig

class TimeSkip(DTO):
    duration: int = Field(ge=1, le=10080)
    reason: str = Field(default='', max_length=1000)

class Turn(Credential):
    interaction_channel: Literal["physical", "call"] | None = None
    observer_direction: bool = False
    time_skip: TimeSkip | None = None
    recovery_source_job_id: str | None = None
    target_turn_id: int | None = None
    rollback_following: bool = False
    kind: Literal['start', 'turn', 'regenerate','background'] = 'turn'
    text: str = Field(default='', max_length=100000)
    revision: int = Field(ge=0)
    config: ModelConfig

class Retry(Credential):
    config: ModelConfig
    correct_prose: bool = False
    correct_chronology: bool = False
    revision: int | None = Field(default=None, ge=0)
    attempt_epoch: int | None = Field(default=None, ge=0)

class Named(DTO):
    name: str = Field(min_length=1, max_length=120, pattern=r'\S')

class World(Named):
    markdown: str = Field(min_length=1, max_length=2000000)

class Revision(DTO):
    revision: int = Field(ge=0)

class AbandonJob(Revision):
    attempt_epoch: int = Field(ge=0)

class CanonPosition(DTO):
    actor_id: str = Field(min_length=1, max_length=200)
    location: str = Field(min_length=1, max_length=200)


class CanonKnowledge(DTO):
    fact_id: str | None = Field(default=None, min_length=1, max_length=200)
    text: str = Field(default='', max_length=2000)
    actor_ids: list[str] = Field(min_length=1, max_length=100)
    status: Literal['known','suspected','refuted'] = 'known'


class CanonSocial(DTO):
    action: Literal['partner','engaged','spouse','divorce','parent','move','hire','leave_job','death_notice']
    actor_id: str = Field(min_length=1)
    other_id: str | None = None
    phase_id: str | None = None
    location_id: str | None = None
    title: str = Field(default='',max_length=200)
    description: str = Field(min_length=1,max_length=1000)
    known_by: list[str] = Field(max_length=100)


class Scene(DTO):
    social: CanonSocial | None = None
    position: CanonPosition | None = None
    knowledge: CanonKnowledge | None = None
    time: str = Field(max_length=120)
    location: str = Field(max_length=200)
    present_ids: list[str] = Field(max_length=100)
    revision: int = Field(ge=0)

class ModelIdentity(DTO):
    provider: Literal['local', 'deepseek', 'compatible']
    model: str = Field(min_length=1, max_length=300)

class Models(Credential):
    provider: Literal['local', 'deepseek', 'compatible']

class Load(DTO):
    model: str = Field(min_length=1, max_length=300)
    context_length: int = Field(default=16384, ge=8192)
    eval_batch_size: Literal[256, 512, 1024, 2048] = 512
    flash_attention: bool = True
    offload_kv_cache_to_gpu: bool = True

class Preferences(DTO):
    idea: ModelConfig
    summary: ModelConfig
    game: ModelConfig
    local: Load
    font_size: int = Field(default=17, ge=14, le=24)
    line_height: float = Field(default=1.8, ge=1.3, le=2.2)
    reading_width: int = Field(default=820, ge=600, le=1100)
    link_names: bool = True

class Markdown(DTO):
    text: str = Field(max_length=2000000)
    save_id: int | None = None
    world_id: int | None = None
    link_names: bool = True

class VariantSelection(Revision):
    variant_id: str
    rollback_following: bool = False

class Actor(Revision, Credential):
    actor_id: str
    source_turn_id: int | None = None
    config: ModelConfig

class DocumentChange(DTO):
    content: str = Field(default='',max_length=2000000)
    expected_head: int | None = None
    source_id: int | None = None

class Camera(Revision, Credential):
    direction: str = Field(default='',max_length=12000)
    actor_id: str | None = None
    scene_id: str | None = None
    config: ModelConfig

class Motivation(Revision):
    goals: list[str] = Field(max_length=20)
    intentions: list[str] = Field(max_length=20)

class RelationshipEdit(Revision):
    target_id: str
    context: str = Field(default='',max_length=12000)
    dimensions: dict[str,float] = Field(default_factory=dict,max_length=20)
    delete: bool = False


class Presentation(DTO):
    theme_id: ThemeId | Literal["auto"]
