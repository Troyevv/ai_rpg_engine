import os
from dataclasses import dataclass, field

import requests
from openai import OpenAI


LM_STUDIO_URL = "http://localhost:1234"
OPENAI_BASE_URL = f"{LM_STUDIO_URL}/v1"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"


@dataclass(frozen=True)
class ProviderSpec:
    base_url: str
    key_env: str = ''
    default_key: str = ''
    extra_body: dict = field(default_factory=dict)
    thinking_models: tuple[str, ...] = ()

# New compatible services can be registered here without changing game logic.
PROVIDERS = {
    'local': ProviderSpec(OPENAI_BASE_URL, default_key='lm-studio'),
    'compatible': ProviderSpec(os.getenv('COMPATIBLE_BASE_URL', ''), 'COMPATIBLE_API_KEY'),
    'deepseek': ProviderSpec(DEEPSEEK_BASE_URL, 'DEEPSEEK_API_KEY', extra_body={'thinking': {'type': 'disabled'}}, thinking_models=('deepseek-flash','deepseek-v4-flash','deepseek-v4-flash-vision-exp','deepseek-v4-pro')),
}


def thinking_options(provider, model, level):
    spec = PROVIDERS.get(provider)
    if not spec or model not in spec.thinking_models:
        return 'off', {}
    level = level if level in ('off','low','high') else 'off'
    return level, {'extra_body': {'thinking': {'type': 'disabled' if level=='off' else 'enabled'}},
                   **({'reasoning_effort':level} if level!='off' else {})}


def deepseek_key(api_key=None):
    key = (api_key or '').strip() or os.getenv('DEEPSEEK_API_KEY', '').strip()
    if not key:
        raise ValueError('Укажи API-ключ DeepSeek в настройках или DEEPSEEK_API_KEY.')
    return key


def get_deepseek_models(api_key=None):
    key = deepseek_key(api_key)
    try:
        with OpenAI(base_url=DEEPSEEK_BASE_URL, api_key=key, timeout=30.0, max_retries=0) as client:
            return sorted(model.id for model in client.models.list().data)
    except Exception as exc:
        raise RuntimeError(deepseek_error(exc)) from None


def deepseek_error(exc):
    status = getattr(exc, 'status_code', None)
    return {401: 'DeepSeek: неверный API-ключ.', 402: 'DeepSeek: недостаточно средств.',
            429: 'DeepSeek: превышен лимит запросов. Повтори позже.',
            400: 'DeepSeek: проверь имя модели и параметры запроса.'}.get(
                status, 'DeepSeek: запрос не выполнен. Проверь соединение и доступность API.')




# =========================================================
# Models
# =========================================================

def get_available_models() -> list[str]:
    response = requests.get(
        f"{LM_STUDIO_URL}/api/v1/models",
        timeout=30,
    )

    response.raise_for_status()

    data = response.json()
    models = data.get("models", [])

    result = []

    for model in models:
        model_key = (
            model.get("key")
            or model.get("model_key")
            or model.get("id")
        )

        if model_key:
            result.append(model_key)

    return result


def get_models_info() -> dict:
    response = requests.get(
        f"{LM_STUDIO_URL}/api/v1/models",
        timeout=30,
    )

    response.raise_for_status()

    return response.json()


def get_loaded_models() -> list[dict]:
    data = get_models_info()

    models = data.get("models", [])

    loaded = []

    for model in models:
        instances = model.get(
            "loaded_instances",
            [],
        )

        for instance in instances:
            loaded.append(
                {
                    "model_key": (
                        model.get("key")
                        or model.get("model_key")
                        or model.get("id")
                    ),
                    "display_name": (
                        model.get("display_name")
                        or model.get("name")
                        or model.get("key")
                        or model.get("id")
                    ),
                    "instance_id": (
                        instance.get("id")
                        or instance.get("instance_id")
                    ),
                    "config": instance.get(
                        "config",
                        {},
                    ),
                    "max_context_length": model.get(
                        "max_context_length"
                    ),
                    "raw_model": model,
                    "raw_instance": instance,
                }
            )

    return loaded


def find_loaded_model(
    model_key: str,
) -> dict | None:

    matches = [m for m in get_loaded_models() if model_key in (m['model_key'],m.get('instance_id'))]
    # A model-key request can be routed to any matching loaded instance.
    return min(matches, key=lambda m: m.get('config',{}).get('context_length') or 0, default=None)


# =========================================================
# Load
# =========================================================

def load_model(
    model: str,
    context_length: int = 16384,
    eval_batch_size: int = 512,
    flash_attention: bool = True,
    offload_kv_cache_to_gpu: bool = True,
) -> dict:

    response = requests.post(
        f"{LM_STUDIO_URL}/api/v1/models/load",
        json={
            "model": model,
            "context_length": context_length,
            "eval_batch_size": eval_batch_size,
            "flash_attention": flash_attention,
            "offload_kv_cache_to_gpu": (
                offload_kv_cache_to_gpu
            ),
            "echo_load_config": True,
        },
        timeout=600,
    )

    response.raise_for_status()

    if not response.content:
        return {}

    try:
        return response.json()
    except ValueError:
        return {}


# =========================================================
# Unload
# =========================================================

def unload_model(
    instance_id: str,
) -> dict:

    response = requests.post(
        f"{LM_STUDIO_URL}/api/v1/models/unload",
        json={
            "instance_id": instance_id,
        },
        timeout=120,
    )

    response.raise_for_status()

    if not response.content:
        return {}

    try:
        return response.json()
    except ValueError:
        return {}


def unload_all_models() -> int:
    loaded = get_loaded_models()

    count = 0

    for model in loaded:
        instance_id = model.get(
            "instance_id"
        )

        if not instance_id:
            continue

        unload_model(
            instance_id
        )

        count += 1

    return count


# =========================================================
# Inference
# =========================================================

class ProviderGenerationError(RuntimeError):
    """A provider call failed before any game result was published."""


def failure_code(exc):
    """Return a stable diagnosis without copying provider text to a game save."""
    from openai import APIConnectionError, APITimeoutError
    import httpx
    from backend.services.provider_attempt import ResponseStreamError
    if isinstance(exc, OutputLimitReached):
        return 'output_limit'
    if isinstance(exc, (TimeoutError, APITimeoutError, requests.Timeout, httpx.TimeoutException)):
        return 'timeout'
    if isinstance(exc, (ConnectionError, APIConnectionError, requests.ConnectionError, requests.exceptions.ChunkedEncodingError,
                        httpx.NetworkError, httpx.RemoteProtocolError)):
        return 'network'
    if isinstance(exc, ResponseStreamError):
        if exc.code in ('missing_terminal_or_text', 'provider_incomplete'):
            return 'incomplete_response'
        return 'invalid_structure'
    return getattr(exc, 'code', 'provider_error')


class ProviderHTTPError(ProviderGenerationError):
    """Confirmed HTTP rejection, without credentials or response bodies."""
    def __init__(self,message,status_code,diagnostic=None):
        super().__init__(message)
        self.status_code=status_code
        self.diagnostic=diagnostic or {'http_status':status_code}


def provider_rejection(exc, messages, max_tokens, response_format):
    """Classify the actual API rejection without storing its echoed prompt/key.

    Unknown server text is deliberately not retained. A body digest permits
    correlation with a provider support report without publishing that body.
    """
    import hashlib
    import json
    body=getattr(exc,'body',None)
    error=body.get('error',body) if isinstance(body,dict) else {}
    error=error if isinstance(error,dict) else {}
    message=str(error.get('message','')).lower()
    reason='unclassified_rejection'
    if 'json' in message and ('messages' in message or 'prompt' in message) and ('contain' in message or 'include' in message):
        reason='json_instruction_required'
    elif 'context' in message and ('length' in message or 'token' in message):
        reason='context_limit'
    elif 'max_tokens' in message:
        reason='output_limit'
    elif 'model' in message and ('exist' in message or 'invalid' in message):
        reason='model_unavailable'
    elif any(p in message for p in ('thinking','reasoning_effort','response_format','temperature')):
        reason='incompatible_parameters'
    return dict(http_status=getattr(exc,'status_code',None),reason=reason,
        error_type=error.get('type') if error.get('type') in ('invalid_request_error','authentication_error','rate_limit_error','server_error') else None,
        parameter=error.get('param') if error.get('param') in ('messages','response_format','max_tokens','model','thinking','reasoning_effort','temperature') else None,
        body_sha256=hashlib.sha256(json.dumps(body,ensure_ascii=False,default=str).encode()).hexdigest(),
        request=dict(message_count=len(messages),message_bytes=len(json.dumps(messages,ensure_ascii=False).encode()),
            has_json_instruction=any('json' in str(m.get('content','')).lower() for m in messages),
            max_tokens=max_tokens,response_format=response_format))


class OutputLimitReached(ProviderGenerationError):
    """A valid streamed prefix reached the provider output/context limit."""


def request_payload(provider, model, messages, max_tokens, temperature, thinking, response_format=None,
                    structured_schema=None, structured_name='extraction_v6'):
    spec = PROVIDERS[provider]
    effective, options = thinking_options(provider, model, thinking)
    params = dict(model=model, stream=True)
    if effective == 'off':
        params['temperature'] = temperature
    if structured_schema is not None:
        return dict(params, input=[m for m in messages if not m['content'].startswith('JSON Schema\n')],
                    text={'format':{'type':'json_schema','name':structured_name,'schema':structured_schema}},
                    reasoning={'effort':'none' if effective=='off' else effective}, max_output_tokens=max_tokens)
    if response_format:
        params['response_format'] = response_format
    if spec.extra_body:
        params['extra_body'] = spec.extra_body
    if provider != 'local':
        params['stream_options'] = {'include_usage': True}
    return params | options | dict(messages=messages, max_tokens=max_tokens)


def chat_stream(
    model: str,
    messages: list[dict],
    temperature: float = 0.7,
    max_tokens: int = 8000,
    require_complete: bool = False,
    cancel_event=None,
    on_stream=None,
    response_format=None,
    provider='local',
    api_key=None,
    thinking='off',
    on_usage=None,
    on_finish=None,
    structured_schema=None,
    structured_name='extraction_v6',
    extraction_transport=None,
):
    if provider not in PROVIDERS:
        raise ValueError('Неизвестный провайдер модели.')
    remote = provider != 'local'
    spec = PROVIDERS[provider]
    if not spec.base_url:
        raise ValueError('Настрой COMPATIBLE_BASE_URL на сервере для OpenAI-совместимого API.')
    key = spec.default_key if not remote else ((api_key or '').strip() or os.getenv(spec.key_env, '').strip())
    if not key:
        raise ValueError('Укажи API-ключ провайдера.')
    client = OpenAI(base_url=spec.base_url, api_key=key, timeout=60.0, max_retries=0)
    from backend.services.provider_attempt import emit, failed, identifier
    stream = None
    finish_reason = None
    from backend.services.answer_stream import AnswerStream
    answer = AnswerStream()
    payload = request_payload(provider, model, messages, max_tokens, temperature, thinking, response_format, structured_schema, structured_name)
    try:
        if structured_schema is not None:
            from backend.services.structured_extraction import RESPONSES_MODELS, response_events
            if extraction_transport != 'responses_json_schema' or provider != 'deepseek' or model not in RESPONSES_MODELS:
                raise ValueError('Этот провайдер/модель не поддерживает выбранный schema transport.')
            if cancel_event is not None and cancel_event.is_set():raise RuntimeError('Генерация остановлена.')
            emit(phase='responses_create')
            stream=client.responses.create(**payload)
            emit(phase='responses_stream', provider_request_id=identifier((getattr(getattr(stream,'response',None),'headers',{}) or {}).get('x-request-id')))
            if on_stream:on_stream(stream)
            yield from response_events(stream,cancel_event,on_usage,on_finish)
            return
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Генерация остановлена.")
        emit(phase='chat_create')
        stream = client.chat.completions.create(**payload)
        emit(phase='chat_stream')
        if on_stream is not None:
            on_stream(stream)
        for chunk in stream:
            usage = getattr(chunk, 'usage', None)
            if on_usage and usage is not None:
                value = usage if isinstance(usage, dict) else usage.model_dump() if hasattr(usage, 'model_dump') else None
                if value is not None:
                    on_usage(value)
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Генерация остановлена.")
            if not chunk.choices:
                continue

            if chunk.choices[0].finish_reason is not None:
                finish_reason = chunk.choices[0].finish_reason
                emit(terminal_seen=True, provider_status=identifier(finish_reason))
                if on_finish:on_finish(finish_reason)

            delta = chunk.choices[0].delta

            content = getattr(
                delta,
                "content",
                None,
            )

            if content:
                visible = answer.feed(content)
                if visible:
                    yield visible

        tail = answer.feed("", final=True)
        if tail:
            yield tail
        if require_complete and finish_reason == "length":
            raise OutputLimitReached("Достигнут лимит одного ответа модели.")
        if require_complete and finish_reason != "stop":
            from backend.services.provider_attempt import ResponseStreamError
            code = 'missing_terminal_or_text' if finish_reason is None else 'unexpected_output'
            raise ResponseStreamError(code, 'Провайдер не подтвердил завершение текстового ответа.')
    except Exception as exc:
        from backend.services.provider_attempt import RequestJournalError
        if isinstance(exc, RequestJournalError):
            raise
        failed(exc)
        if require_complete and finish_reason == 'length' and failure_code(exc) in ('network', 'timeout'):
            # A lost trailing usage chunk cannot undo an already observed length terminal.
            raise OutputLimitReached('Достигнут лимит одного ответа модели.') from None
        if stream is None and getattr(exc,'status_code',None) is not None:
            raise ProviderHTTPError(deepseek_error(exc),exc.status_code,
                provider_rejection(exc,messages,max_tokens,response_format)) from None
        from openai import APIError
        if (remote and not isinstance(exc, RuntimeError)) or isinstance(exc, APIError):
            error = ProviderGenerationError(deepseek_error(exc))
            error.code = failure_code(exc)
            raise error from None
        raise
    finally:
        # Always close the provider stream, including cancellation and errors.
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass
        client.close()
