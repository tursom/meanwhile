"""Deterministic transforms over one caller-selected, unmanaged local selection.

The caller supplies verified IR, the current scope and all boundary dependencies.
No discovery, authorization, scheduling or publication is performed here.
"""

import base64
from compression import zstd
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
import re

from compiler_v8 import canonical


_POLICY = dict(codec='zstd', digest='sha256', digest_field='unpacked_cid')
_PROFILE = dict(version='v8-test/1', codec='zstd', level=3, checksum=True)
_SCOPE_KEYS = {'scope', 'scope_id', 'scope_gen', 'origin_cid', 'source_scope', 'target_scope'}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _uint(n, minimum=0):
    _require(type(n) is int and minimum <= n <= canonical.MAX_INT, 'invalid integer amount')
    return n


def _keys(row, keys):
    _require(type(row) is dict and row.keys() == set(keys.split()), 'invalid record shape')


def _local(name):
    _require(type(name) is str and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', name),
             'expected local name')
    return name


def _ref(row):
    _keys(row, 'id gen')
    return _local(row['id']), _uint(row['gen'], 1)


def _scalars(values):
    _require(type(values) is dict and all(type(v) in (str, int, bool) for v in values.values()),
             'expected scalar payload')


def _closed(graph, limit):
    # References are confined to edge endpoints in this frozen graph profile.
    _keys(graph, 'scope type_version nodes edges anchors dedup boundary')
    _ref(graph['scope'])
    _uint(graph['type_version'], 1)
    _require(graph['boundary'] == [], 'unresolved boundary dependencies')
    _scalars(graph['anchors'])
    _scalars(graph['dedup'])
    nodes, edges = graph['nodes'], graph['edges']
    _require(type(nodes) is list and 0 < len(nodes) <= limit, 'node limit')
    _require(type(edges) is list, 'invalid edges')
    generations = {}
    for rows, extra in ((nodes, ''), (edges, ' source target')):
        seen = set()
        for row in rows:
            _keys(row, 'id gen type attrs' + extra)
            name = _local(row['id'])
            _require(name not in seen, 'duplicate local identity')
            seen.add(name)
            gen = _uint(row['gen'], 1)
            _local(row['type'])
            _scalars(row['attrs'])
            if not extra:
                generations[name] = gen
            else:
                for endpoint in ('source', 'target'):
                    key, expected = _ref(row[endpoint])
                    _require(generations.get(key) == expected, 'external or stale endpoint')


def _limits(transform, op, mode=None):
    _require(type(transform) is dict and (transform.get('op'), transform.get('mode')) == (op, mode)
             and transform.get('conservation') == [], 'expected unmanaged transform')
    fields = 'max_nodes max_bytes'
    if mode in ('lossless_pack', 'verified_decompress'):
        _require(transform.get('policy') == _POLICY, 'expected lossless encoding policy')
        _local(transform.get('selector'))
        fields += ' max_unpacked_bytes'
    limits = transform.get('limits')
    _keys(limits, fields)
    for limit in limits.values():
        _uint(limit, 1)
    return limits


def _compress(raw):
    param = zstd.CompressionParameter
    return zstd.compress(raw, options={param.compression_level: _PROFILE['level'],
                                       param.checksum_flag: 1})


def pack(transform: dict, subgraph: dict) -> dict:
    """Collapse a closed selection. max_bytes counts the actual single zstd frame."""
    limits = _limits(transform, 'Collapse', 'lossless_pack')
    _closed(subgraph, limits['max_nodes'])
    raw = canonical.canonical_bytes(subgraph)
    _require(len(raw) <= limits['max_unpacked_bytes'], 'unpacked byte limit')
    data = _compress(raw)
    blob = dict(_PROFILE, selector=transform['selector'], scope=subgraph['scope'].copy(),
                type_version=subgraph['type_version'],
                packed_bytes=len(data), unpacked_bytes=len(raw), data=data,
                unpacked_cid='sha256:' + sha256(raw).hexdigest())
    _require(_decode(blob, limits) == raw, 'non-reversible pack')
    return blob


def _decode(blob, limits):
    data = blob['data']
    size = _uint(blob['unpacked_bytes'], 1)
    _require(type(data) is bytes and len(data) == _uint(blob['packed_bytes'], 1)
             and len(data) <= limits['max_bytes'], 'packed length or limit')
    _require(size <= min(canonical.MAX_BYTES, limits['max_unpacked_bytes']), 'unpacked byte limit')
    # One streaming decoder, bounded window and one extra byte to detect overflow.
    window = max(10, (size - 1).bit_length())
    decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: window})
    try:
        raw = decoder.decompress(data, max_length=size + 1)
    except zstd.ZstdError as exc:
        raise ValueError('corrupt zstd frame') from exc
    _require(decoder.eof and not decoder.unused_data and len(raw) == size, 'invalid frame or length')
    _require('sha256:' + sha256(raw).hexdigest() == blob['unpacked_cid'], 'unpacked CID mismatch')
    return raw


def unpack(transform: dict, blob: dict, *, scope=None, type_version=None) -> dict:
    """Expand without consuming the blob. Optional expected bindings come from the caller."""
    limits = _limits(transform, 'Expand', 'verified_decompress')
    _keys(blob, 'version codec level checksum selector scope type_version '
                'packed_bytes unpacked_bytes unpacked_cid data')
    _require(blob['selector'] == transform['selector'], 'wrong selector')
    _require(all(type(blob[k]) is type(v) and blob[k] == v for k, v in _PROFILE.items()),
             'wrong encoding profile')
    binding = _ref(blob['scope']), _uint(blob['type_version'], 1)
    if scope is not None:
        _require(_ref(scope) == binding[0], 'wrong scope')
    if type_version is not None:
        _require(_uint(type_version, 1) == binding[1], 'wrong type version')
    raw = _decode(blob, limits)
    graph = canonical.loads(raw)
    _require(canonical.canonical_bytes(graph) == raw, 'noncanonical JSON')
    _closed(graph, limits['max_nodes'])
    _require((graph['scope'], graph['type_version']) == (blob['scope'], blob['type_version']),
             'binding mismatch')
    _require(_compress(raw) == blob['data'], 'noncanonical frame')
    return graph


def _check_refs(value, *, allow_local):
    # Strings are opaque text. Only structural references have meaning here.
    if type(value) is dict:
        _require(not value.keys() & _SCOPE_KEYS, 'unexpected scope reference')
        if not allow_local:
            _require(not value.keys() & {'ref', '$ref', 'local_id', 'local_gen'}
                     and not {'id', 'gen'} <= value.keys(), 'reference in edge summary')
        for child in value.values():
            _check_refs(child, allow_local=allow_local)
    elif type(value) is list:
        for child in value:
            _check_refs(child, allow_local=allow_local)


def coexist_conflict(transform: dict, assertions: list[dict]) -> dict:
    """One local exclusive relation: same source, distinct target, closed Counter spans.

    Retain the complete assertions (including evidence); index conflicts by unordered pair.
    """
    limits = _limits(transform, 'Merge')
    policy = transform.get('policy')
    _keys(policy, 'mode edge_type')
    _require(policy['mode'] == 'coexist_conflict', 'expected conflict merge')
    _local(policy['edge_type'])
    _require(type(assertions) is list, 'expected assertions')
    canonical.canonical_bytes(assertions)
    _check_refs(assertions, allow_local=True)
    by_id = {}
    for claim in assertions:
        _require(type(claim) is dict and all(k in claim for k in ('source', 'target', 'evidence')),
                 'missing assertion data')
        key = _local(claim.get('id'))
        span = claim.get('valid_span')
        _keys(span, 'metric start end')
        _local(span['metric'])
        start = _uint(span['start'])
        _require(span['end'] is None or start <= _uint(span['end']), 'inverted span')
        if key in by_id:
            _require(canonical.canonical_bytes(claim) == canonical.canonical_bytes(by_id[key]),
                     'different payload for same assertion')
        by_id[key] = claim
        _require(len(by_id) <= limits['max_nodes'], 'assertion limit')
    claims = [deepcopy(by_id[k]) for k in sorted(by_id)]
    conflicts = []
    result = dict(assertions=claims, conflicts=conflicts)
    # Charge each edge before appending: a dense conflict set can be quadratic.
    remaining = min(limits['max_bytes'], canonical.MAX_BYTES) - len(canonical.canonical_bytes(result))
    _require(remaining >= 0, 'merge byte limit')
    for a, b in combinations(claims, 2):
        if a['source'] != b['source'] or a['target'] == b['target']:
            continue
        x, y = a['valid_span'], b['valid_span']
        _require(x['metric'] == y['metric'], 'incomparable axes')
        start = max(x['start'], y['start'])
        end = min((v for v in (x['end'], y['end']) if v is not None), default=None)
        if end is None or start <= end:
            conflict = dict(type=policy['edge_type'], pair=[a['id'], b['id']],
                            valid_span=dict(metric=x['metric'], start=start, end=end))
            remaining -= len(canonical.canonical_bytes(conflict)) + bool(conflicts)
            _require(remaining >= 0, 'merge byte limit')
            conflicts.append(conflict)
    canonical.canonical_bytes(result)
    return result


def _base64_size(n):
    return 4 * ((n + 2) // 3)


def _pack_selection(transform, selection, scope):
    _keys(selection, 'graph')
    graph = selection['graph']
    _require(type(graph) is dict and _ref(graph.get('scope')) == _ref(scope), 'wrong scope')
    blob = pack(transform, graph)
    # Base64 needs no JSON escapes. Compare exact persisted sizes without
    # allocating an oversized candidate just to discard it.
    original_size = blob['unpacked_bytes'] + len(b'{"graph":}')
    metadata_size = len(canonical.canonical_bytes({'blob': dict(blob, data='')}))
    if metadata_size + _base64_size(blob['packed_bytes']) >= original_size:
        return deepcopy(selection)
    blob['data'] = base64.b64encode(blob['data']).decode('ascii')
    return {'blob': blob}


def _unpack_selection(transform, selection, scope):
    _keys(selection, 'blob')
    limits = _limits(transform, 'Expand', 'verified_decompress')
    blob = selection['blob']
    _require(type(blob) is dict and type(blob.get('data')) is str, 'expected Base64 frame')
    size = _uint(blob.get('packed_bytes'), 1)
    encoded = blob['data']
    _require(size <= limits['max_bytes'] and len(encoded) == _base64_size(size) <= canonical.MAX_BYTES,
             'packed length or limit')
    data = base64.b64decode(encoded, validate=True)
    _require(base64.b64encode(data).decode('ascii') == encoded, 'noncanonical Base64')
    return {'graph': unpack(transform, dict(blob, data=data), scope=scope)}


def _reduce(transform, selection):
    mode = transform['mode']
    limits = _limits(transform, 'Collapse', mode)
    _keys(transform['policy'], 'target_type')
    _local(transform['policy']['target_type'])
    _require(selection.keys() in ({'details', 'summary', 'edge'}, {'summary', 'edge'}, {'edge'}),
             'invalid collapse selection')
    _require(len(canonical.canonical_bytes(selection)) <= limits['max_bytes'], 'collapse byte limit')
    if 'summary' in selection:
        _require(type(selection['summary']) is str, 'expected text summary')
    edge = selection['edge']
    _require(type(edge) in (str, dict, list), 'expected edge summary')
    _check_refs(edge, allow_local=False)
    result = {'edge': deepcopy(edge)}
    if mode == 'lossy_summary' and 'summary' in selection:
        result['summary'] = selection['summary']
    return result


def apply(transform: dict, selection: dict, *, scope: dict) -> dict:
    """Return a detached JSON selection. Only graph/blob carry a scope binding.

    Packed data is canonical padded Base64 here, bytes in pack/unpack. A pack
    without a net storage gain returns an unchanged copy of the graph selection.
    """
    _ref(scope)
    _require(type(transform) is dict and type(selection) is dict, 'expected local records')
    op, mode = transform.get('op'), transform.get('mode')
    keys = 'id op selector policy conservation limits'
    _keys(transform, keys if op == 'Merge' else keys + ' mode')
    _local(transform['id'])
    _local(transform['selector'])
    if (op, mode) == ('Collapse', 'lossless_pack'):
        return _pack_selection(transform, selection, scope)
    if (op, mode) == ('Expand', 'verified_decompress'):
        return _unpack_selection(transform, selection, scope)
    if op == 'Collapse' and mode in ('lossy_summary', 'edge_reduction'):
        return _reduce(transform, selection)
    if op == 'Merge':
        _keys(selection, 'assertions')
        return coexist_conflict(transform, selection['assertions'])
    raise ValueError('unsupported deterministic transform')
