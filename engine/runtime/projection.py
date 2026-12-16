"""Pure, one-hop competition over verified v8 records. The caller owns grants and delivery."""

import json
import re

from compiler import canonical
from compiler.expressions import evaluate


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _integer(value, low=-canonical.MAX_INT - 1, high=canonical.MAX_INT):
    _require(type(value) is int and low <= value <= high, 'invalid integer')
    return value


def _keys(row, keys):
    _require(type(row) is dict and row.keys() == set(keys.split()), 'invalid record')


def _name(key):
    _require(type(key) is str and re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', key), 'invalid local ID')
    return key


def _index(rows):
    _require(type(rows) is list, 'expected record list')
    result = {}
    for row in rows:
        _require(type(row) is dict, 'expected record')
        key = _name(row.get('id'))
        _require(key not in result, 'duplicate local ID')
        result[key] = row
    return result


def _native(op, **data):
    from meanwhile_native import cognition
    return json.loads(cognition(json.dumps(dict(op=op, **data), ensure_ascii=False,
                                           allow_nan=False, separators=(',', ':'))))


def share(capacity: int, weights: list[int]) -> list[int]:
    """Largest remainders, without minimums or demand caps. Equal weights form a multiset."""
    _integer(capacity, 0)
    _require(type(weights) is list, 'expected weights')
    canonical.canonical_bytes(weights)
    return _native('share', capacity=capacity, weights=weights)


def _evaluate(ast, fields, metrics):
    # The evaluator uses flat IDs. Bind each reference in its own namespace first,
    # including the implicit field and metric of delta_since.
    bound = {}
    stack = [ast]
    while stack:
        node = stack.pop()
        if type(node) in (int, bool):
            continue
        _require(type(node) is dict, 'invalid expression')
        if 'field' in node or 'metric' in node:
            _keys(node, 'field' if 'field' in node else 'metric')
        elif node.get('op') == 'delta_since':
            _keys(node, 'op axis anchor')
        else:
            _keys(node, 'op args')
            op, args = node['op'], node['args']
            arity = 3 if op == 'clamp' else 1 if op in ('floor', 'ceil', 'not') else 2
            _require(type(args) is list and len(args) == arity, 'invalid operands')
            stack.extend(args)
            continue
        for ref, table in (('field', fields), ('anchor', fields), ('metric', metrics), ('axis', metrics)):
            if ref in node:
                key = _name(node[ref])
                _require(key in table, 'missing or unpermitted scalar')
                bound[key] = table[key]
    return evaluate(ast, bound)


def _levels(projection):
    _keys(projection, 'id input output eligibility_ast levels limits')
    for key in ('id', 'input', 'output'):
        _name(projection[key])
    limits = projection['limits']
    _keys(limits, 'max_hops max_visited_nodes max_bytes')
    for value in limits.values():
        _integer(value, 1)
    levels = projection['levels']
    _require(_index(levels), 'missing projection levels')
    previous = None
    for level in levels:
        _keys(level, 'id cost fields')
        cost, names = _integer(level['cost'], 1), level['fields']
        _require(type(names) is list and names == sorted({_name(k) for k in names}), 'invalid whitelist')
        if previous:
            _require(cost < previous['cost'] and set(names) <= set(previous['fields']), 'invalid downgrade')
        previous = level
    return levels


def _batch(candidates, slots, score_ast, values):
    # Preserve exact Python types and per-record budgets before JSON coercion.
    # Intern by complete plan, including effective route limits, not local ID.
    _require(type(candidates) is list and len(candidates) <= canonical.MAX_NODES, 'invalid candidate batch')
    indices, plans, frames = {}, [], []
    for item in candidates:
        _require(type(item) is tuple and len(item) == 3, 'invalid candidate')
        projection, frame, metrics = item
        plan = canonical.canonical_bytes(projection)
        if plan not in indices:
            _levels(projection)
            indices[plan] = len(plans)
            plans.append(projection)
        _require(type(frame) is dict and type(metrics) is dict, 'invalid source snapshot')
        canonical.canonical_bytes(frame)
        canonical.canonical_bytes(metrics)
        frames.append((indices[plan], frame, metrics))
    return dict(plans=plans, candidates=frames, slots=slots, score_ast=score_ast, values=values)


def _native_rank(candidates, slots, score_ast, values):
    """Return comparable, hashable keys for independent rank slices."""
    rows = _native('rank', **_batch(candidates, slots, score_ast, values))
    return [((-score, visible.encode(), cost, name, lower.encode(), tuple(names)), report, levels)
            for (score, visible, cost, name, lower, names), report, levels in rows]


_rank = _native_rank


def window(bp: dict, arbitration_id: str, values: dict, holdings: int | list[dict],
           candidates: list[tuple[dict, dict, dict]], *, ingress=None) -> dict:
    """Compete at the first authorized level; only single-focus samples can downgrade."""
    try:
        _require(type(bp) is dict and type(values) is dict, 'invalid receiver snapshot')
        arb = _index(bp['arbitrations'])[_name(arbitration_id)]
        canonical.canonical_bytes(arb)
        _keys(arb, 'id capacity_metric mode score_ast policy tie_breaker')
        _require(arb['tie_breaker'] == 'permitted_features', 'unsupported tie breaker')
        slots, metrics = _index(bp['slots']), _index(bp['metrics'])
        _require(not slots.keys() & metrics.keys(), 'ambiguous receiver IDs')
        for name, value in values.items():
            metric = metrics[_name(name)]
            if metric['kind'] == 'Gauge':
                _integer(value, metric['min'], metric['max'])
            else:
                _require(metric['kind'] in ('Counter', 'IntegratedCounter', 'Derived'), 'invalid metric')
                _integer(value, 0 if metric['kind'] != 'Derived' else -canonical.MAX_INT - 1)
        key = arb['capacity_metric']
        gauge = metrics[key]
        _require(gauge['kind'] == 'Gauge' and gauge['min'] >= 0, 'invalid capacity metric')
        capacity = _integer(values[key], 0)
        policy = arb['policy']
        if arb['mode'] == 'single_focus_preempt':
            _keys(policy, 'preempt_threshold release_to request')
            _require(_integer(policy['release_to'], 0) + _integer(policy['request'], 1) <= gauge['max'],
                     'infeasible focus policy')
            _integer(holdings, 0, capacity)
        else:
            _require(arb['mode'] == 'multi_slot_preempt', 'unsupported window mode')
            _keys(policy, 'preempt_threshold')
            _require(type(holdings) is list, 'expected slot list')
            canonical.canonical_bytes(holdings)
        _integer(policy['preempt_threshold'], 0)
        args = candidates, slots, arb['score_ast'], values
        settlement = dict(mode=arb['mode'], policy=policy, capacity=capacity, held=holdings)
        if ingress is not None:
            result = _native('receipt_window', **_batch(*args), ingress=ingress, **settlement)
        elif _rank is _native_rank:
            # Fuse ordinary windows: losing offers never cross back into Python.
            result = _native('window', **_batch(*args), **settlement)
        else:
            ranked = [(report, levels) for _, report, levels in _rank(*args)]
            result = _native('settle', ranked=ranked, **settlement)
        canonical.canonical_bytes(result)
        return result
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        if ingress is not None and str(exc) == 'conflicting contribution replay':
            raise ValueError('conflicting contribution replay') from None
        # Do not expose a source field name, value or position in a failed batch.
        raise ValueError('invalid or over-budget projection window') from None
