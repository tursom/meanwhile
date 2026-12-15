"""Strict JSON and digests for lowered v8 plans, independent of source schemas."""

import hashlib
import json

from .errors import E_BUDGET_EXCEEDED, E_INVALID_SCHEMA, VerifierError, child, fail


MAX_BYTES = 1 << 20
MAX_DEPTH = 48
MAX_NODES = 65536
MAX_INT = (1 << 63) - 1
MAX_FRAME_TEXT_BYTES = 4096


def frame_text_fits(value, bound):
    return (type(bound) is int and 0 < bound <= MAX_FRAME_TEXT_BYTES and type(value) is str
            and 0 < len(value.encode('utf-8')) <= bound)


def frame_reservation(slots, fields):
    """Largest canonical object, including six-byte JSON escapes for one-byte controls."""
    largest = {}
    extra = 0
    for key in fields:
        slot = slots[key]
        if slot['kind'] == 'FrameText':
            largest[key] = ''
            extra += 6 * slot['max_utf8_bytes']
        elif slot['kind'] == 'Boolean':
            largest[key] = False
        else:
            largest[key] = max((slot['min'], slot['max']), key=lambda n: len(str(n)))
    return len(canonical_bytes(largest)) + extra


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail('', E_INVALID_SCHEMA, 'duplicate JSON object key')
        result[key] = value
    return result


def _bad_number(_):
    fail('', E_INVALID_SCHEMA, 'only signed 64-bit integers without negative zero are allowed')


def _integer(token):
    if token == '-0' or len(token) > 20:
        _bad_number(token)
    return int(token)


def loads(raw: str | bytes):
    """Parse before number coercion or duplicate-key elimination can lose evidence."""
    if type(raw) not in (str, bytes):
        fail('', E_INVALID_SCHEMA, 'expected JSON text or UTF-8 bytes')
    try:
        if len(raw) > MAX_BYTES or (type(raw) is str and len(raw.encode()) > MAX_BYTES):
            fail('', E_BUDGET_EXCEEDED, 'JSON exceeds input limit')
        text = raw.decode('utf-8') if type(raw) is bytes else raw
        value = json.loads(text, object_pairs_hook=_pairs, parse_int=_integer,
                           parse_float=_bad_number, parse_constant=_bad_number)
    except VerifierError:
        raise
    except (UnicodeError, json.JSONDecodeError):
        fail('', E_INVALID_SCHEMA, 'invalid UTF-8 JSON')
    except RecursionError:
        fail('', E_BUDGET_EXCEEDED, 'JSON nesting limit')
    canonical_bytes(value)
    return value


def canonical_bytes(value) -> bytes:
    """Check exact JSON types and bound expansion even for shared Python objects."""
    nodes = chars = 0

    def check(v, path, depth):
        nonlocal nodes, chars
        nodes += 1
        if depth > MAX_DEPTH or nodes > MAX_NODES:
            fail(path, E_BUDGET_EXCEEDED, 'JSON tree limit')
        if type(v) is str:
            chars += len(v)
            if chars > MAX_BYTES:
                fail(path, E_BUDGET_EXCEEDED, 'JSON string limit')
        elif type(v) is int:
            if not -MAX_INT - 1 <= v <= MAX_INT:
                fail(path, E_INVALID_SCHEMA, 'integer outside signed 64-bit range')
        elif type(v) is list:
            for i, entry in enumerate(v):
                check(entry, child(path, i), depth + 1)
        elif type(v) is dict:
            if len(v) > MAX_NODES or any(type(k) is not str for k in v):
                fail(path, E_INVALID_SCHEMA, 'expected JSON object keys')
            for k in sorted(v):
                check(k, path, depth + 1)
                check(v[k], child(path, k), depth + 1)
        elif v is not None and type(v) is not bool:
            fail(path, E_INVALID_SCHEMA, 'unsupported JSON value')

    check(value, '', 0)
    try:
        data = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                          separators=(',', ':')).encode('utf-8')
    except UnicodeError:
        fail('', E_INVALID_SCHEMA, 'unpaired Unicode surrogate')
    if len(data) > MAX_BYTES:
        fail('', E_BUDGET_EXCEEDED, 'canonical JSON exceeds byte limit')
    return data


def digest(value) -> str:
    return 'sha256:' + hashlib.sha256(canonical_bytes(value)).hexdigest()


def ir_digest(ir: dict) -> str:
    """Source symbols are already lowered to stable local slots. Strip only bindings."""
    meta = ir['meta_topology']
    grants = {g['id']: g for g in meta['grants']}
    routes = []
    for route in meta['routes']:
        plan = dict(route)
        for key in ('out_grant', 'in_grant'):
            grant = grants[route[key]]
            plan[key] = {'action': grant['action'], 'holder': grant['holder']}
        routes.append(plan)
    return digest({'ir_version': ir['ir_version'], 'scope_blueprints': ir['scope_blueprints'],
                   'scopes': [{k: v for k, v in s.items() if k != 'gen'} for s in meta['scopes']],
                   'routes': routes})


def artifact_digest(ir: dict) -> str:
    return digest({key: value for key, value in ir.items() if key != 'artifact_digest'})
