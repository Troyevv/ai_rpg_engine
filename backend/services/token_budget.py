"""Versioned application targets. Context selection and spend accounting stay with their owners."""
import json
from dataclasses import dataclass
from backend.services import model_capabilities as capabilities
from backend.chat import tokenization
from context_builder import estimate
from llm import thinking_options

class BudgetError(ValueError):
    """Request rejected locally, before opening the provider transport."""
    code = "budget_preflight"


VERSION = 1
MARGIN = 256
INPUT_TARGET = 18000


@dataclass(frozen=True)
class Detail:
    visible: int
    headroom: int
    guidance: str


DETAILS = {
    'brief': Detail(450, 450, 'Выбери несколько точных живых деталей, сохрани голос и диалог.'),
    'balanced': Detail(1000, 1000, 'Дай сцене обычный литературный объём, чередуя действие, диалог и наблюдение.'),
    'detailed': Detail(1800, 1300, 'Раскрой восприятие, обстановку и нюансы реплик внутри текущего момента.'),
    'extended': Detail(3000, 1800, 'Разверни значимые ощущения и оттенки взаимодействия без повторов и наполнителя.'),
}


def prose_guidance(detail):
    return ('Подробность повествования. ' + DETAILS[detail].guidance +
            ' Заверши смысловой фрагмент естественно. Можно закончить раньше. '
            'Сохрани темп событий, время, жанр, инициативу NPC и границы канала. '
            'Остановись там, где игроку предстоит решение.')


def prepare(config, operation, *, loaded=None, detail='balanced', api_key=None):
    """Resolve one job's technical working copy; saved manual preferences are never mutated."""
    provider = config.get('provider', 'local')
    mode = config.get('budget_mode')
    if loaded is not None:
        caps = dict(context_length=loaded.get('config', {}).get('context_length'),
                    source='LM Studio: loaded_instances.config.context_length')
    elif provider in ('local','deepseek') or mode:
        caps = capabilities.discover(provider, config['model'], api_key=api_key)
    else:
        caps = {}
    window = caps.get('context_length')
    window = window if type(window) is int and window > 0 else None
    if window is not None and window <= MARGIN + 256:
        raise BudgetError('Окно модели слишком мало для запроса и резерва ответа.')
    if window is None and caps.get('max_input') and caps.get('max_output'):
        # Builder envelope for independent limits. The wire preflight checks each
        # dimension, and the metadata retains the provider's original semantics.
        window = caps['max_input'] + caps['max_output']
    auto = mode == 'auto'
    if auto and not window:
        raise BudgetError('Окно выбранной модели неизвестно. Загрузите локальную модель или укажите проверенные лимиты вручную.')
    if mode == 'manual' and window and config['context_length'] > window:
        raise BudgetError(f'Ручной контекст превышает окно модели ({window}). Уменьшите его или включите автоматический режим.')
    use_window = auto or (mode is None and config.get('auto_context'))
    context = window if use_window and window else min(config['context_length'], window or config['context_length'])
    caps = dict(caps, source=caps.get('source') if window else 'Ручная настройка, не подтверждена провайдером')
    working = dict(config, provider=provider, context_length=context, _budget_caps=caps, _detail=detail)
    recorded = config.get('_recorded_budget') or {}
    detail_policy = DETAILS[detail]
    working['_visible_target'] = recorded.get('visible_target') or detail_policy.visible
    working['_policy_version'] = recorded.get('policy_version', VERSION)
    thinking = thinking_options(provider, config['model'], config.get('thinking'))[0]
    reasoning = {'off':0, 'low':768, 'high':2048}[thinking]
    working['_reasoning_reserve'] = recorded.get('reasoning_reserve', reasoning)
    if auto:
        target = {'idea':6000, 'summary':12000, 'draft_world':32768, 'draft_editor':16000,
                  'draft_field':2048, 'draft_character':6000, 'character_draft':8000, 'npc_card_field':2048}.get(operation)
        output = (target if target is not None else detail_policy.visible + detail_policy.headroom) + reasoning
        working['_output_target'] = output
        working.update(max_tokens=min(output, caps.get('max_output') or output, context - MARGIN),
                       update_tokens=min(6144 + reasoning, caps.get('max_output') or context, context - MARGIN))
    elif mode == 'manual':
        maximum = min(context - MARGIN, caps.get('max_output') or context)
        limits = [config['max_tokens']]
        if operation in ('turn','start','background','pov','long_term','communication'):
            limits.append(config['update_tokens'])
        if max(limits) > maximum:
            raise BudgetError(f'Ручной лимит ответа превышает возможности модели ({maximum}).')
        if operation in ('turn','start','background','pov') or operation == 'long_term' and not config.get('_lta_interval'):
            working['max_tokens'] = min(config['max_tokens'], detail_policy.visible + detail_policy.headroom + reasoning)
    # Preserve the old default aggregate envelope independently of the model window.
    if auto and config.get('_draft_task') in ('world', 'editor'):
        from backend.services.draft_response import MAX_FRAGMENTS
        working.setdefault('_draft_token_budget', 3 * MAX_FRAGMENTS * (32768 + 12000))

    if operation == 'long_term' and config.get('_lta_interval') and auto and thinking != 'off':
        # Use the same structured-output headroom as world generation for the
        # combined interval plan/episodes and for the batch of WorldDeltas.
        working['_interval_reasoning_ratio'] = 2 if thinking == 'low' else 3
    structured_world = operation == 'draft_world' or (operation == 'draft_editor' and config.get('_review_action') in ('fix','recheck'))
    if structured_world and auto and provider == 'deepseek' and thinking != 'off':
        # Structured generation may spend several reasoning tokens per visible
        # token even at low effort. This is an allowance, never a usage forecast.
        working['_world_budget_policy'] = 3
        working['_world_reasoning_ratio'] = 2 if thinking == 'low' else 3
        cap = caps.get('max_output') or working['max_tokens']
        working['max_tokens'] = min(context-MARGIN, cap, 32768*(1+working['_world_reasoning_ratio']))
    pinned = config.get('_budget_snapshot')
    if pinned:
        previous = pinned['_budget_caps']
        smaller = any(caps.get(k) and previous.get(k) and caps[k] < previous[k]
                      for k in ('context_length', 'max_input', 'max_output'))
        if (smaller or previous.get('endpoint_id') != caps.get('endpoint_id')
                or caps.get('max_output') and max(pinned['max_tokens'], pinned['update_tokens']) > caps['max_output']
                or caps.get('max_input') and not previous.get('max_input') and pinned['context_length'] > caps['max_input']):
            raise BudgetError('Возможности модели изменились. Сохранённый план несовместим. Подтвердите новые лимиты для восстановления.')
        if '_interval_reasoning_ratio' not in pinned:
            working.pop('_interval_reasoning_ratio', None)
        if '_world_budget_policy' not in pinned:
            working.pop('_world_budget_policy', None)
            working.pop('_world_reasoning_ratio', None)
        working.update(pinned)
    return working


def snapshot(config):
    keys = ('_budget_caps', '_visible_target', '_policy_version', '_reasoning_reserve',
            '_output_target', '_interval_reasoning_ratio', '_world_budget_policy', '_world_reasoning_ratio', '_detail', 'context_length', 'max_tokens', 'update_tokens')
    return {key: config[key] for key in keys if key in config}


def world_output(config, messages):
    from backend.services.world_creation_settings import CreationSettings
    targets = CreationSettings.model_validate(config.get('_creation_settings', {})).cast_targets([])
    source = estimate([m for m in messages if m['role'] == 'user'])
    visible = 2500 + 650 * targets['core'] + 320 * targets['secondary'] + min(source, 12000)
    if config.get('_world_budget_policy') == 3:
        # Even a tiny cast requires the full draft schema, calendar and links.
        # estimate() is conservative; bound this allowance independently of user text.
        instructions = [m for m in messages if m['role'] == 'system']
        if instructions:
            visible += min(12000, estimate(instructions) // 2)
    return structured_output(config,visible)


def structured_output(config, visible):
    ratio = config.get('_world_reasoning_ratio')
    return visible + (visible * ratio if ratio else config.get('_reasoning_reserve',0))


def extraction_output(config, scene_size):
    if config.get('budget_mode') != 'auto':
        return config.get('update_tokens',4096)
    target = 4096 + min(scene_size, 12000) + config['_reasoning_reserve']
    return min(target, config['_budget_caps'].get('max_output') or target, config['context_length'] - MARGIN)


def interval_total(config, visible):
    ratio = config.get('_interval_reasoning_ratio', 0)
    target = visible * (1 + ratio) if ratio else visible + config['_reasoning_reserve']
    return min(target, config['_budget_caps'].get('max_output') or target, config['context_length'] - MARGIN)


def interval_visible(config, total):
    ratio = config.get('_interval_reasoning_ratio', 0)
    return total // (1 + ratio) if ratio else max(0, total - config.get('_reasoning_reserve', 0))


def interval_output(config, minutes, threads, wishes):
    """Budget JSON plan/targets separately from dated prose. Weights allocate space, never events."""
    if config.get('budget_mode') != 'auto':
        return config.get('max_tokens', 2000)
    from math import ceil, log2
    days = max(1, ceil(minutes / 1440))
    plan = 512 + 192 * min(threads, 16) + 256 * min(wishes, 12)
    prose = 1024 + 512 * ceil(log2(days + 1))
    return interval_total(config, plan + prose)


def interval_extraction_output(config, source_size, episode_count):
    if config.get('budget_mode') != 'auto':
        return config.get('update_tokens', 4096)
    # Each independent WorldDelta carries an episode reference, agency and evidence.
    return interval_total(config, 4096 + min(source_size, 12000) + 256 * episode_count)


def extraction_reserve(config, requested):
    """Keep the structured baseline and reasoning; longer scenes need more room."""
    if config.get('budget_mode') != 'auto':
        return requested
    if ratio := config.get('_interval_reasoning_ratio'):
        visible = interval_visible(config, requested)
        growth = max(0, visible - 4096 - 2048) // 2
        return min(requested, (4096 + growth) * (1 + ratio))
    baseline = 4096 + config['_reasoning_reserve']
    growth = max(0, requested - baseline - 2048) // 2
    return max(1024, min(requested, baseline + growth))


def plan_request(config, stage, messages, requested, *, response_format=None, structured_schema=None,
                 structured_name='extraction_v6', expected_text=0, temperature=None):
    """Count the effective provider envelope after late blocks and transport selection."""
    from llm import request_payload
    payload = request_payload(config.get('provider','local'), config['model'], messages, requested,
                              temperature, config.get('thinking','off'), response_format, structured_schema, structured_name)
    counted, method = tokenization.count(payload, dict(config, provider=config.get('provider','local')))
    if method == 'Консервативная оценка UTF-8':
        wire_bytes = counted
        # Existing multilingual projection uses two bytes/token plus per-message
        # framing. Count the serialized transport too, including external schemas.
        # The provider decodes JSON string escaping before tokenizing message
        # content. Large JSON continuations can otherwise count quotes twice.
        wire_messages = payload.get('messages', payload.get('input', []))
        escaping = sum(len(json.dumps(m['content'], ensure_ascii=False).encode()) - 2
                       - len(m['content'].encode()) for m in wire_messages)
        counted = (counted - escaping + 1)//2 + 32*len(wire_messages)
        method = 'Оценка UTF-8 / 2 с резервом протокола'
    else:
        # A cost reservation can use the tokenizer count plus protocol margin.
        wire_bytes = counted
    consumed = counted + expected_text
    caps = config.get('_budget_caps', {})
    if caps.get('max_input') and consumed + MARGIN > caps['max_input']:
        raise BudgetError(f"Полный вход запроса {stage} с резервом превышает предел модели ({caps['max_input']}). "
                          "Сократите исходный ввод или выберите модель с большим окном.")
    window = config['context_length']
    ceiling = requested
    if config.get('budget_mode') == 'manual':
        structured = stage in ('extraction','extraction_repair','world_simulation_delta','world_simulation_repair','long_term_extraction','long_term_repair','communication') or stage.startswith('remote_')
        if stage == 'social_activity' and config.get('_lta_interval'):
            structured = True
        ceiling = config['update_tokens' if structured else 'max_tokens']
    output = min(requested, ceiling, caps.get('max_output') or requested, window - consumed - MARGIN)
    minimum = min(requested, 256)
    if stage in ('extraction', 'extraction_repair', 'world_simulation_delta', 'world_simulation_repair', 'long_term_extraction', 'long_term_repair'):
        minimum = extraction_reserve(config, requested) if config.get('budget_mode') == 'auto' else min(requested, 1024)
    elif stage == 'long_term_narrative' and config.get('_lta_interval') and config.get('budget_mode') == 'auto':
        minimum = min(requested, interval_total(config, 1024))
    elif stage in ('narrative', 'world_simulation', 'long_term_narrative','long_term_arrival') and config.get('budget_mode') in ('auto', 'manual'):
        minimum = config['_visible_target'] + config['_reasoning_reserve']
        if output < minimum:
            raise BudgetError(f'Выбранная подробность требует места для {minimum} токенов ответа с учётом Thinking. '
                              f'Доступно {output}. Уменьшите подробность или выберите подходящую модель.')
    if output < minimum:
        raise BudgetError(f'Контекст {window} не вмещает запрос {stage}: вход ≈{consumed}, ответ {requested}, резерв {MARGIN}, окно {window}. '
                         'Выберите подходящую модель, увеличьте ручное окно или уменьшите подробность.')
    detail = config.get('_detail','balanced') if stage in ('narrative','world_simulation','long_term_narrative','long_term_arrival') else None
    reasons = []
    if ceiling < requested: reasons.append('manual_output_limit')
    if output == window-consumed-MARGIN: reasons.append('context_window')
    if caps.get('max_output') == output: reasons.append('provider_output_limit')
    if detail and config.get('_output_target',0) > requested: reasons.append('stage_limit')
    visible_target=config.get('_visible_target', DETAILS[detail].visible) if detail else None
    reserve=min(output, config.get('_reasoning_reserve',0)) if config.get('thinking') in ('low','high') else 0
    if stage == 'long_term_narrative' and config.get('_lta_interval') and config.get('budget_mode') == 'auto':
        detail = None
        visible_target = max(0, output - config['_reasoning_reserve'])
        reasons.append('interval_plan_and_episodes')
    if config.get('_interval_reasoning_ratio') and stage in ('long_term_narrative','long_term_extraction','long_term_repair'):
        visible_target = interval_visible(config, output)
        reserve = output - visible_target
        reasons.append('interval_reasoning')
    if config.get('_world_budget_policy') in (2, 3):
        visible_target=output//(1+config['_world_reasoning_ratio'])
        reserve=output-visible_target
    return dict(policy_version=config.get('_policy_version', VERSION), stage=stage, budget_mode=config.get('budget_mode') or 'manual',
                capabilities=caps, context_window=window, estimated_input=consumed, estimate_method=method,
                reservation_input=wire_bytes + expected_text + MARGIN,
                input_target=min(INPUT_TARGET,window-output-MARGIN), requested_output=requested, output_allowance=output,
                safety_margin=MARGIN, requested_detail=detail, effective_detail=detail,
                visible_target=visible_target,reasoning_reserve=reserve,
                reasons=reasons or ['stage_target'])


def preflight_downstream(config, build_projection, stage='extraction', *, expected_visible=None):
    """Check the ordinary Extraction projection with room for expected visible prose."""
    if not config.get('budget_mode'):
        return
    visible = expected_visible if expected_visible is not None else min(config['_visible_target'], config['max_tokens'])
    reserve = (interval_extraction_output(config, visible, 0) if stage == 'long_term_extraction'
               else extraction_output(config, visible))
    # Let the existing selector trim optional material before accounting for
    # the future prose. Required scene facts and the completed text remain whole.
    messages = build_projection(extraction_reserve(config, reserve) + visible)
    from backend.services.structured_extraction import request_schema
    version = config.get('_extraction_contract', 1)
    structured = version >= 6 and config.get('_extraction_transport') == 'responses_json_schema'
    plan_request(config, stage, messages, reserve, expected_text=visible, temperature=.1,
                 structured_schema=request_schema(messages) if structured else None,
                 structured_name=f'extraction_v{version}' if version >= 9 else 'extraction_v6',
                 response_format={'type':'json_object'})
