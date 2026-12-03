"""Read-only export of one job. Select transport data explicitly, never raw job settings or HTTP headers."""
import json
import re


def attempt_requests(db, save_id, job_id):
    rows = db.execute("""SELECT id, stage, provider, model, thinking, status, created_at, duration,
            finish_reason, response_text, input_tokens, output_tokens, cached_input_tokens, cost_usd,
            json_extract(config_json,'$.max_tokens') AS max_tokens,
            json_extract(config_json,'$.temperature') AS temperature,
            json_extract(config_json,'$.extraction_transport') AS extraction_transport,
            json_extract(config_json,'$.extraction_schema') AS extraction_schema,
            json_extract(config_json,'$.response_format') AS response_format,
            context_json AS messages, diagnostics_json AS diagnostics, usage_json AS usage, pricing_json AS pricing
        FROM llm_requests WHERE save_id=? AND job_id=? ORDER BY rowid""", (save_id, job_id))
    result = []
    for row in rows:
        request = dict(row)
        for field in ('messages', 'diagnostics', 'usage', 'pricing', 'extraction_schema', 'response_format'):
            request[field] = json.loads(request[field]) if request[field] else None
        result.append(request)
    return result


# Extra protection for credentials quoted in imported messages or old provider metadata.
_SECRET_KEYS = frozenset(('authorization','proxyauthorization','apikey','xapikey','accesstoken',
                          'refreshtoken','clientsecret','password','cookie','setcookie','token',
                          'headers','credentials','privatekey','idtoken','authtoken'))
_AUTH = re.compile(r'\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+', re.I)
_NAMED = re.compile(r"""(?i)(\b(?:x-api-key|api[_-]?key|access_token|refresh_token|id_token|auth_token|token|client_secret|password)\b["']?\s*[:=]\s*["']?)[^\s"',;&}]+""")
_QUOTED_HEADER = re.compile(r'''(?i)(["'](?:proxy-authorization|authorization|cookie|set-cookie)["']\s*:\s*)(["'])(.*?)\2''')
_HEADER = re.compile(r'(?im)^([ \t]*(?:proxy-authorization|authorization|cookie|set-cookie)[ \t]*:)[^\r\n]*')
_KEY = re.compile(r'\bsk-[A-Za-z0-9_-]{12,}')
_USERINFO = re.compile(r'(https?://)[^/\s@"<>]+@', re.I)


def redact_credentials(value):
    if isinstance(value, dict):
        return {k: ('[REDACTED]' if re.sub('[^a-z0-9]', '', k.lower()) in _SECRET_KEYS else redact_credentials(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_credentials(v) for v in value]
    if isinstance(value, str):
        value = _QUOTED_HEADER.sub(r'\1\2[REDACTED]\2', value)
        value = _HEADER.sub(r'\1 [REDACTED]', value)
        value = _USERINFO.sub(r'\1[REDACTED]@', value)
        value = _AUTH.sub(r'\1 [REDACTED]', value)
        return _KEY.sub('[REDACTED]', _NAMED.sub(r'\1[REDACTED]', value))
    return value
