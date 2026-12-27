"""Read one complete JSON object. Recorded contracts reject duplicate keys."""
import json
from itertools import chain


class DuplicateKey(ValueError):
    pass


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKey('Duplicate JSON key')
        result[key] = value
    return result


def _decode(payload, hook):
    normalization = None
    if isinstance(payload, str):
        text = payload.strip()
        lines = text.splitlines()
        if len(lines) >= 3 and lines[0] in ('```', '```json') and lines[-1] == '```':
            text = '\n'.join(lines[1:-1])
            normalization = 'single_json_fence'
        payload = json.loads(text, object_pairs_hook=hook)
    return payload, normalization


def invalid_response_code(exc):
    if getattr(exc, 'code', None) == 'budget_preflight':
        return 'budget_preflight'
    if isinstance(exc, json.JSONDecodeError):
        tail = exc.doc[exc.pos:]
        partial_literal = exc.msg == 'Expecting value' and any(
            word.startswith(tail) for word in ('null', 'true', 'false'))
        if exc.pos >= len(exc.doc.rstrip()) or exc.msg.startswith('Unterminated string') or partial_literal:
            return 'incomplete_response'
    return 'invalid_structure'


def object_payload(payload, *, identical_keys=None, split_scenes=None):
    def collapse_identical(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                # Some interval replies append a second scene containing
                # only remote_interactions. Neither fragment overrides the other.
                if (split_scenes is not None and key == 'scene' and isinstance(result[key], dict)
                        and isinstance(value, dict) and result[key].keys().isdisjoint(value)):
                    result[key].update(value)
                    split_scenes.append(key)
                    continue
                # JSON equality is type-sensitive, including nested booleans
                # and numbers (Python alone would equate True with 1).
                if json.dumps(result[key], sort_keys=True) != json.dumps(value, sort_keys=True):
                    raise DuplicateKey('Duplicate JSON key')
                identical_keys.append(key)
            result[key] = value
        return result
    value, normalization = _decode(payload, _unique if identical_keys is None else collapse_identical)
    if not isinstance(value, dict):
        raise ValueError('Expected one JSON object')
    return value, normalization


def consequence_payload(payload, list_sections):
    try:
        value, normalization = object_payload(payload)
        return value, normalization, []
    except DuplicateKey:
        pass

    class Pairs(list):
        """Distinguish an object with repeated keys from a JSON array."""

    def unpack(value):
        if isinstance(value, Pairs):
            return _unique((k, unpack(v)) for k, v in value)
        if isinstance(value, list):
            return [unpack(item) for item in value]
        return value

    pairs, normalization = _decode(payload, Pairs)
    if not isinstance(pairs, Pairs):
        raise ValueError('Expected one JSON object')
    grouped = {}
    for key, value in pairs:
        grouped.setdefault(key, []).append(value)
    result, warnings = {}, []
    for key, values in grouped.items():
        if key in list_sections and all(type(value) is list for value in values):
            # Arrays are proposals in response order. The normal section limits,
            # canonical ID checks and dependency groups still apply to the union.
            rows = []
            if len(values)>1:
                warnings.append(dict(section=key,code='repeated_section',action='combine_records'))
            for index, item in enumerate(chain.from_iterable(values)):
                try:
                    rows.append(unpack(item))
                except DuplicateKey:
                    warnings.append(dict(section=key, index=index, code='duplicate_record_key', action='skip_record'))
                    # Positional step identities and choice indices must survive
                    # until the compiler assigns IDs and validates each group.
                    if key in ('scene_steps', 'choices'):
                        rows.append(None)
            result[key] = rows
        else:
            try:
                if len(values)!=1:
                    raise DuplicateKey()
                result[key] = unpack(values[0])
            except DuplicateKey:
                warnings.append(dict(section=key,code='duplicate_record_key',action='skip_section'))
    return result, normalization, warnings
