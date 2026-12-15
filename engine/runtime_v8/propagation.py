"""Bounded, hop-synchronous max-branch propagation in one authorized view.

The caller resolves permissions, validity intervals, scope and generations at
the logical point, and owns the private checkpoint. Never project a checkpoint
or a local ID map. Checkpoint digests detect drift, not malicious replacement.
"""

from collections import defaultdict

from compiler_v8 import canonical
from .reducers import _fields, _integer, _name, _ref, _require, reduce_values


_LIMITS = dict(max_frontier_size=4096, max_edge_scans=100_000, max_labels=8192,
               max_steps=1_000_000, max_bytes=canonical.MAX_BYTES)


class _Truncated(ValueError):
    """Only diagnostic reads may catch a traversal limit as incomplete."""


def _flag(attrs, key, default=False):
    value = attrs.get(key, default)
    _require(type(value) is bool, 'invalid boolean flag')
    return value


def _names(values):
    _require(type(values) is list and len({_name(v) for v in values}) == len(values),
             'expected distinct names')
    return values


def _config(spec):
    _fields(spec, 'transfer frontier', 'id seed_mode edge_filter output')
    _require(spec.get('seed_mode', 'weighted_sources') == 'weighted_sources', 'invalid seed mode')
    edges = spec.get('edge_filter', {})
    _fields(edges, '', 'allowed_types require_propagation_enabled')
    if 'allowed_types' in edges:
        _names(edges['allowed_types'])
    _flag(edges, 'require_propagation_enabled')
    transfer = spec['transfer']
    _fields(transfer, 'scale', 'factors rounding noise_floor cycle_policy revisit_decay')
    scale = _integer(transfer['scale'], 1)
    _integer(transfer.get('noise_floor', 0), 0, scale)
    _require(transfer.get('rounding', 'floor') == 'floor', 'expected floor per hop')
    if 'factors' in transfer:
        _require(transfer['factors'] in (['edge.weight'], ['edge.weight', 'node.conductivity']),
                 'unsupported transfer factors')
    if transfer.get('cycle_policy', 'simple_path') == 'simple_path':
        _require('revisit_decay' not in transfer, 'unexpected revisit decay')
    else:
        _require(transfer['cycle_policy'] == 'damped_visit', 'unsupported cycle policy')
        _integer(transfer.get('revisit_decay'), 0, scale - 1)
    frontier = spec['frontier']
    _fields(frontier, 'max_hops max_visited_nodes', 'dominance_rule ' + ' '.join(_LIMITS))
    _require(frontier.get('dominance_rule', 'pareto_signal_over_hops') == 'pareto_signal_over_hops',
             'unsupported dominance rule')
    limits = _LIMITS | frontier
    for key in (*_LIMITS, 'max_hops', 'max_visited_nodes'):
        _integer(limits[key], 1, _LIMITS.get(key, canonical.MAX_INT))
    output = spec.get('output', {})
    _fields(output, '', 'aggregation top_k tie_breaker features priority_field include_remaining')
    _require(output.get('aggregation', 'max_branch') == 'max_branch', 'expected max_branch')
    _names(output.get('features', []))
    if 'priority_field' in output:
        _name(output['priority_field'])
    if 'top_k' not in output:
        _fields(output, '', 'aggregation')
    else:
        _rank({}, {}, output)  # reject bad ranking policy even on a truncated read
    return limits


def _index(rows, extra=''):
    _require(type(rows) is list, 'expected graph records')
    result = {}
    for row in rows:
        _fields(row, 'id gen type attrs ' + extra)
        key = _name(row['id'])
        _require(key not in result and len(key) <= 64, 'invalid or duplicate local ID')
        _integer(row['gen'], 1)
        _name(row['type'])
        _require(type(row['attrs']) is dict, 'expected local attributes')
        result[key] = row
    return result


def _view(graph, spec):
    _require(type(graph) is dict and graph.get('complete', True) is True and
             graph.get('truncated', False) is False, 'incomplete graph')
    if 'scope' in graph:
        _ref(graph['scope'])
    nodes = _index(graph.get('nodes'))
    edges = _index(graph.get('edges'), 'source target')
    policy = spec.get('edge_filter', {})
    allowed = set(policy['allowed_types']) if 'allowed_types' in policy else None
    implicit = not policy.get('require_propagation_enabled', False)
    transfer = spec['transfer']
    scale = transfer['scale']
    factors = transfer.get('factors')
    arcs = defaultdict(list)
    for edge in edges.values():
        for name in ('source', 'target'):
            endpoint = _ref(edge[name])
            node = nodes.get(endpoint['id'])
            _require(node and node['gen'] == endpoint['gen'], 'external or stale endpoint')
        a, b = edge['source']['id'], edge['target']['id']
        attrs = edge['attrs']
        if allowed is not None and edge['type'] not in allowed:
            continue
        _require(not ('enabled' in attrs and 'propagation_enabled' in attrs), 'ambiguous edge flag')
        enabled = 'enabled' if 'enabled' in attrs else 'propagation_enabled'
        if not _flag(attrs, 'valid', True) or not _flag(attrs, enabled, implicit):
            continue
        if not all(_flag(nodes[k]['attrs'], 'valid', True) for k in (a, b)):
            continue
        weight = _integer(attrs.get('weight'), 0, scale)
        _require(_integer(attrs.get('precision', scale), 1) == scale, 'edge precision mismatch')
        directions = [(a, b)]
        if _flag(attrs, 'bidirectional') and a != b:
            directions.append((b, a))
        for start, end in directions:
            if _flag(nodes[start]['attrs'], 'port'):
                continue
            conductivity = scale
            if factors != ['edge.weight']:
                value = nodes[end]['attrs'].get('conductivity', scale if factors is None else None)
                conductivity = _integer(value, 0, scale)
            arcs[start].append((end, weight * conductivity))
    # Object maps make storage permutations immaterial to the input binding.
    root = canonical.digest(dict(graph, nodes=nodes, edges=edges))
    return nodes, arcs, root


def _encode(layer):
    # Canonical JSON keys encode unordered label sets, not traversal priorities.
    return {canonical.canonical_bytes([src, node, dict.fromkeys(path, True)]).decode(): signal
            for (src, node, path), signal in layer.items()}


def _decode(layer, nodes, seeds, scale):
    _require(type(layer) is dict and layer, 'invalid checkpoint layer')
    result = {}
    for key, value in layer.items():
        label = canonical.loads(key)
        _require(type(label) is list and len(label) == 3, 'invalid checkpoint label')
        src, node, path = label
        _require(_name(src) in seeds and _name(node) in nodes and type(path) is dict and
                 src in path and node in path and path.keys() <= nodes.keys(), 'invalid path')
        result[src, node, frozenset(path)] = _integer(value, 0, scale)
    _require(_encode(result) == layer, 'noncanonical checkpoint label')
    return result


def _expand(layer, history, arcs, transfer, limits, counters):
    scale = transfer['scale']
    decay = transfer.get('revisit_decay')
    floor = transfer.get('noise_floor', 0)
    scans = sum(len(arcs.get(node, ())) for _, node, _ in layer)
    counters['edge_scans'] += scans
    if counters['edge_scans'] > limits['max_edge_scans']:
        raise _Truncated('max_edge_scans')
    # Reserve the whole wave before any frontier cutoff. Even a skipped scan
    # pays for its possible subset checks, independent of edge storage order.
    counters['steps'] += scans + sum(
        (len(path) + 1) * (1 + len(history.get((src, target), ())))
        for src, node, path in layer for target, _ in arcs.get(node, ()))
    _require(counters['steps'] <= limits['max_steps'], 'max_steps exceeded')
    following = {}
    for (src, node, path), signal in layer.items():
        for target, factor in arcs.get(node, ()):
            revisit = target in path
            if revisit and decay is None:
                continue
            numerator = signal * factor
            denominator = scale * scale
            if revisit:
                numerator *= decay
                denominator *= scale
            arrival = numerator // denominator
            if arrival < floor:
                continue
            # All history is at strictly smaller depth. A subset can
            # follow every suffix with no additional bans or revisit penalties.
            older = history.get((src, target), ())
            visited = path | {target}
            if any(score >= arrival and seen <= visited for seen, score in older):
                continue
            key = src, target, visited
            following[key] = max(following.get(key, 0), arrival)
            if len(following) > limits['max_frontier_size']:
                raise _Truncated('max_frontier_size')
    return following


def _rank(values, nodes, output):
    candidates = []
    for key, score in values.items():
        attrs = nodes[key]['attrs']
        fields = output.get('features', [])
        _require(all(name in attrs for name in fields), 'missing ranking feature')
        features = [attrs[name] for name in fields]
        priority = attrs.get(output['priority_field']) if 'priority_field' in output else 0
        candidates.append(dict(score=score, priority=priority, features=features))
    return reduce_values('top_k', candidates, k=output['top_k'],
                         tie_breaker=output.get('tie_breaker', 'canonical_local_order'),
                         include_remaining=output.get('include_remaining', False))


def _run(nodes, arcs, seeds, spec, limits, binding, state, batch_hops):
    transfer = spec['transfer']
    scale = transfer['scale']
    initial = {}
    for src, signal in seeds.items():
        _require(src in nodes and _flag(nodes[src]['attrs'], 'valid', True), 'invalid seed')
        if _integer(signal, 0, scale) >= transfer.get('noise_floor', 0):
            initial[src, src, frozenset([src])] = signal
    layers = [initial]
    counters = dict(edge_scans=0, steps=len(initial))
    if state is not None:
        _fields(state, 'binding layers counters digest')
        saved = {key: state[key] for key in ('binding', 'layers', 'counters')}
        _require(state['binding'] == binding and canonical.digest(saved) == state['digest'],
                 'stale or corrupt checkpoint')
        _require(type(saved['layers']) is list and 1 < len(saved['layers']) <= limits['max_hops'],
                 'invalid checkpoint depth')
        layers = [_decode(layer, nodes, seeds, scale) for layer in saved['layers']]
        _require(layers[0] == initial, 'invalid checkpoint seeds')
        _fields(saved['counters'], 'edge_scans steps')
        counters = saved['counters'].copy()
        _integer(counters['edge_scans'], 0, limits['max_edge_scans'])
        _integer(counters['steps'], counters['edge_scans'], limits['max_steps'])

    history = defaultdict(list)
    values = {}
    count = 0

    def remember(layer):
        nonlocal count
        count += len(layer)
        if count > limits['max_labels']:
            raise _Truncated('max_labels')
        if len(layer) > limits['max_frontier_size']:
            raise _Truncated('max_frontier_size')
        for (src, node, path), signal in layer.items():
            history[src, node].append((path, signal))
            values[node] = max(values.get(node, 0), signal)
        if len(values) > limits['max_visited_nodes']:
            raise _Truncated('max_visited_nodes')

    _require(counters['steps'] <= limits['max_steps'], 'max_steps exceeded')
    for layer in layers:
        remember(layer)
    start = len(layers) - 1
    while len(layers) - 1 < limits['max_hops'] and any(node in arcs for _, node, _ in layers[-1]):
        if batch_hops is not None and len(layers) - 1 - start == batch_hops:
            saved = dict(binding=binding, layers=list(map(_encode, layers)), counters=counters)
            return dict(complete=False, truncated=False, state=dict(saved, digest=canonical.digest(saved)))
        following = _expand(layers[-1], history, arcs, transfer, limits, counters)
        if not following:
            break
        remember(following)
        layers.append(following)
    output = spec.get('output', {})
    result = dict(complete=True, truncated=False)
    if 'top_k' in output:
        result['top_k'] = _rank(values, nodes, output)
    else:
        result['values'] = values
    return result


def propagate(graph: dict, seeds: dict, spec: dict, *, batch_hops=None, state=None,
              revision=None, diagnostic=False) -> dict:
    """Evaluate GC section 3. Seeds map local node IDs to fixed-point signals.

    Pass a JSON revision binding logical point, dependencies and grants. Supply
    batch_hops to suspend privately between complete waves. Only complete=True
    has values (or anonymous top_k); only a non-truncated suspension has state.
    Resume with the identical view, seeds, spec, revision and returned state.
    """
    _require(type(diagnostic) is bool and type(seeds) is dict, 'invalid propagation request')
    if batch_hops is not None:
        _integer(batch_hops, 1)
    for item in (graph, seeds, spec, revision, state):
        canonical.canonical_bytes(item)
    limits = _config(spec)
    nodes, arcs, root = _view(graph, spec)
    binding = canonical.digest(['propagation/1', root, seeds, spec, revision])
    try:
        result = _run(nodes, arcs, seeds, spec, limits, binding, state, batch_hops)
    except _Truncated:
        if not diagnostic:
            raise
        return dict(complete=False, truncated=True)
    _require(len(canonical.canonical_bytes(result)) <= limits['max_bytes'], 'result byte limit')
    return result
