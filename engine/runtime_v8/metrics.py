"""Scope-local metrics for verified v8 IR. Only the caller dispatches events."""

from fractions import Fraction
from graphlib import TopologicalSorter

from compiler_v8.canonical import MAX_INT
from compiler_v8.expressions import evaluate


_DEFAULT_BUDGET = 10_000


def _integer(value, low=-MAX_INT - 1, high=MAX_INT):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('metric value outside integer range')
    return value


def _triggers(bp):
    seen = set()
    for rule in bp['rules']:
        trigger = rule['trigger']
        if trigger['kind'] not in ('transition', 'hysteresis'):
            continue
        key = tuple(sorted(trigger.items()))
        if key not in seen:
            seen.add(key)
            yield trigger


def _latch_key(t):
    return f"{t['metric']}:{t['start_above']}:{t['stop_below']}"


def initialize(bp) -> dict:
    """Return a fresh JSON state. Initial pressure establishes the latch, not a write."""
    current, remainders = {}, {}
    for m in bp['metrics']:
        key = m['id']
        if m['kind'] == 'IntegratedCounter':
            current[key] = 0
            remainders[key] = [0, 1]
        elif m['kind'] != 'Derived':
            current[key] = m['initial']
    latches = {_latch_key(t): current[t['metric']] > t['start_above']
               for t in _triggers(bp) if t['kind'] == 'hysteresis'}
    return {'current': current, 'remainders': remainders, 'latches': latches}


def _refs(node):
    if type(node) is not dict:
        return
    if 'field' in node or 'metric' in node:
        yield node.get('field', node.get('metric'))
    elif node['op'] == 'delta_since':
        yield node['axis']
        yield node['anchor']
    else:
        for arg in node['args']:
            yield from _refs(arg)


def _derived(bp, current, fields):
    """Filter only absent inputs, including transitive ones, before any evaluation."""
    if type(fields) is not dict:
        raise ValueError('expected local fields')
    formulas = {m['id']: m['expr_ast'] for m in bp['metrics'] if m['kind'] == 'Derived'}
    deps = {key: tuple(_refs(expr)) for key, expr in formulas.items()}
    known = current.keys() | fields.keys()
    if fields.keys() & (current.keys() | formulas.keys()):
        raise ValueError('field shadows a metric')
    ordered = {}
    for key in TopologicalSorter(deps).static_order():
        if key in formulas and known.issuperset(deps[key]):
            ordered[key] = formulas[key]
            known.add(key)
    return ordered


def _snapshot(current, fields, derived):
    local = fields | current
    result = current.copy()
    for key, expr in derived.items():
        value = evaluate(expr, local)
        if isinstance(value, Fraction) and value.denominator == 1:
            value = value.numerator
        local[key] = result[key] = _integer(value)
    return result


def values(bp, state, fields) -> dict[str, int]:
    """Read without settling a remainder, modifying a latch or caching Derived values."""
    current = state['current']
    return _snapshot(current, fields, _derived(bp, current, fields))


def _trend(node, trends, local):
    """Prove a weak direction (-1, 0, +1) for this constant-rate segment, else None."""
    if type(node) is not dict or 'field' in node:
        return 0
    if 'metric' in node:
        return trends[node['metric']]
    op = node['op']
    if op == 'delta_since':
        return trends[node['axis']]
    args = node['args']
    left = _trend(args[0], trends, local)
    if op in ('ceil', 'floor', 'clamp'):
        return left
    right = _trend(args[1], trends, local)
    if left is None or right is None:
        return None
    if op == 'div':
        return left if right == 0 else None  # verified positive divisor
    if op == 'mul':
        if left and right:
            # The factors keep their signs when both move away from zero.
            if all(evaluate(arg, local) * sign >= 0 for arg, sign in zip(args, (left, right))):
                return left * right
            return None
        factor = evaluate(args[1 if left else 0], local)
        return (left or right) * ((factor > 0) - (factor < 0))
    if op == 'sub':
        right = -right
    return None if left * right < 0 else left or right


def _unrounded(node):
    # Integral endpoints alone do not prove that every intermediate tick is integral.
    if type(node) is not dict or node.get('op') in ('floor', 'ceil'):
        return False
    return node.get('op') == 'div' or any(map(_unrounded, node.get('args', ())))


def _subscriptions(bp, derived, gauge=None):
    states = {m['id']: {name: (lo, hi) for lo, hi, name in m['states']}
              for m in bp['metrics'] if m['id'] in derived}
    for t in _triggers(bp):
        key = t['metric']
        if t['kind'] == 'hysteresis':
            if key == gauge:
                yield t, None, None
        elif key in states:
            yield t, states[key][t['from']], states[key][t['to']]


def _crosses(a, b, source, target, *, single):
    # Adjacent edges fire even for a multi-level jump. A non-adjacent rule
    # describes a direct jump, not a sequence of distinct ticks through the gap.
    if source[0] > target[1]:
        a, b, source, target = b, a, target, source
    if single and source[1] + 1 != target[0]:
        return source[0] <= a <= source[1] and target[0] <= b <= target[1]
    return a <= source[1] and b >= target[0]


def _emit(events, budget, t, at, snapshot):
    if len(events) >= budget:
        raise ValueError('metric event budget exceeded')
    events.append({'trigger': t.copy(), 'at': at, 'values': snapshot.copy()})


def _metric(bp, key, kind):
    for m in bp['metrics']:
        if m['id'] == key and m['kind'] == kind:
            return m
    raise ValueError(f'expected a local {kind}')


def advance(bp, state, fields, metric_id, delta, *, budget=_DEFAULT_BUDGET) -> list[dict]:
    """Settle (start, end]. Budget caps reference ticks and emitted events separately."""
    _metric(bp, metric_id, 'Counter')
    _integer(delta, 0)
    _integer(budget, 0)
    current = state['current']
    start = current[metric_id]
    _integer(start + delta, 0)
    derived = _derived(bp, current, fields)
    first = _snapshot(current, fields, derived)
    if not delta:
        return []

    # Every advance settles the entire segment. A Gauge write thus changes only
    # the next rate, never the elapsed duration or the accumulated fraction.
    rates = {}
    remainders = state['remainders'].copy()
    trends = dict.fromkeys(current, 0)
    trends[metric_id] = 1
    for m in bp['metrics']:
        if m['kind'] != 'IntegratedCounter' or m['axis'] != metric_id:
            continue
        key = m['id']
        rate = evaluate(m['weight_ast'], current)
        if rate < 0:
            raise ValueError('negative integration rate')
        num, den = remainders[key]
        rem = Fraction(_integer(num, 0), _integer(den, 1))
        rates[key] = rem, rate
        trends[key] = int(rate > 0)
        tail = (rem + rate * delta) % 1
        remainders[key] = [_integer(tail.numerator), _integer(tail.denominator)]

    def point(offset):
        raw = current.copy()
        raw[metric_id] = start + offset
        for key, (rem, rate) in rates.items():
            raw[key] = _integer(current[key] + (rem + rate * offset) // 1, 0)
        return _snapshot(raw, fields, derived)

    events = []
    subscriptions = list(_subscriptions(bp, derived))
    local = fields | first
    scan = False
    for key, expr in derived.items():
        trends[key] = _trend(expr, trends, local)
        # Even an unsubscribed Derived can overflow between valid endpoints.
        if trends[key] is None or (trends[key] and _unrounded(expr)):
            scan = True
            break

    def visit(lo, before, hi, after, candidates):
        # A monotone span can be discarded only if no subscribed boundary
        # lies inside it. Descending left first preserves tick and rule order.
        single = hi == lo + 1
        pending = []
        for t, source, target in candidates:
            key = t['metric']
            if _crosses(before[key], after[key], source, target, single=single):
                if single:
                    _emit(events, budget, t, start + hi, after)
                else:
                    pending.append((t, source, target))
        if pending:
            mid = (lo + hi) // 2
            middle = point(mid)
            visit(lo, before, mid, middle, pending)
            visit(mid, middle, hi, after, pending)

    if scan:
        if delta > budget:
            raise ValueError('metric reference tick budget exceeded')
        last = first
        for tick in range(1, delta + 1):
            before, last = last, point(tick)
            visit(tick - 1, before, tick, last, subscriptions)
    else:
        last = point(delta)
        visit(0, first, delta, last, subscriptions)
    state.update(current={k: last[k] for k in current}, remainders=remainders)
    return events


def set_gauge(bp, state, fields, metric_id, value, *, budget=_DEFAULT_BUDGET) -> list[dict]:
    """One instantaneous write. A latch fires on entry, never on hold or release."""
    m = _metric(bp, metric_id, 'Gauge')
    _integer(value, m['min'], m['max'])
    _integer(budget, 0)
    current = state['current']
    derived = _derived(bp, current, fields)
    before = _snapshot(current, fields, derived)
    updated = current | {metric_id: value}
    after = _snapshot(updated, fields, derived)
    latches = state['latches'].copy()
    events = []
    for t, source, target in _subscriptions(bp, derived, metric_id):
        key = t['metric']
        if t['kind'] == 'hysteresis':
            latch = _latch_key(t)
            active = latches[latch]
            latches[latch] = value >= t['stop_below'] if active else value > t['start_above']
            fire = not active and latches[latch]
        else:
            fire = _crosses(before[key], after[key], source, target, single=True)
        if fire:
            _emit(events, budget, t, value, after)
    state.update(current=updated, latches=latches)
    return events
