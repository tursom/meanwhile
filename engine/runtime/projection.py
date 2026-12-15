"""Pure, one-hop competition over verified v8 records. The caller owns grants and delivery."""

from bisect import bisect_left
from itertools import accumulate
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


def share(capacity: int, weights: list[int]) -> list[int]:
    """Largest remainders, without minimums or demand caps. Equal weights form a multiset."""
    _integer(capacity, 0)
    _require(type(weights) is list, 'expected weights')
    canonical.canonical_bytes(weights)
    total = sum(_integer(w, 0) for w in weights)
    if not total:
        return [0] * len(weights)
    parts = [divmod(capacity * w, total) for w in weights]
    result = [whole for whole, _ in parts]
    def priority(i):
        return -parts[i][1], canonical.canonical_bytes([weights[i], 0, capacity])

    order = sorted(range(len(parts)), key=priority)
    for i in order[:capacity - sum(result)]:
        result[i] += 1
    return result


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


def _project(level, frame, slots):
    fields = {}
    for name in level['fields']:
        slot, value = slots[name], frame[name]
        if slot['kind'] == 'Integer':
            _integer(value, slot['min'], slot['max'])
        elif slot['kind'] == 'FrameText':
            _require(canonical.frame_text_fits(value, slot['max_utf8_bytes']), 'invalid frame text')
        else:
            _require(slot['kind'] == 'Boolean' and type(value) is bool, 'invalid projected scalar')
        fields[name] = value
    return fields


def _rank(candidates, slots, score_ast, values):
    _require(type(candidates) is list and len(candidates) <= canonical.MAX_NODES, 'invalid candidate batch')
    visits = {}
    ranked = []
    text_keys = set()
    for item in candidates:
        _require(type(item) is tuple and len(item) == 3, 'invalid candidate')
        projection, frame, metrics = item
        # Local projection IDs alone need not be unique across source blueprints.
        plan = canonical.canonical_bytes(projection)
        levels = _levels(projection)
        limits = projection['limits']
        visits[plan] = visits.get(plan, 0) + 1
        _require(visits[plan] <= limits['max_visited_nodes'], 'projection visit limit')
        _require(type(frame) is dict and type(metrics) is dict, 'invalid source snapshot')
        canonical.canonical_bytes(frame)
        canonical.canonical_bytes(metrics)
        _require(frame.keys().isdisjoint(metrics), 'ambiguous source IDs')
        _require(all(type(v) in (int, bool, str) for v in frame.values()) and
                 all(type(v) is int for v in metrics.values()), 'invalid source scalar')
        eligible = _evaluate(projection['eligibility_ast'], frame, metrics)
        _require(type(eligible) is bool, 'expected boolean eligibility')
        if not eligible:
            continue

        top = levels[0]
        fields = _project(top, frame, slots)
        # Never score or break a tie using words that a cheaper level may omit.
        features = {k: v for k, v in fields.items() if slots[k]['kind'] != 'FrameText'}
        visible = canonical.canonical_bytes(features)
        has_text = len(features) != len(fields)
        size = canonical.frame_reservation(slots, top['fields']) if has_text else len(visible)
        _require(size <= limits['max_bytes'], 'projection byte limit')
        score = _integer(_evaluate(score_ast, features, values))
        # Two sources may offer the same top report but different affordable
        # downgrades. Only the permitted ladder may distinguish those offers.
        key = (-score, visible, top['cost'], top['id'], canonical.canonical_bytes(levels[1:]),
               tuple(top['fields']) if has_text else ())
        if has_text:
            # No authorized ordering exists for indistinguishable text offers.
            _require(key not in text_keys, 'ambiguous frame text order')
            text_keys.add(key)
        report = dict(score=score, fields=fields, level=top['id'], cost=top['cost'])
        ranked.append((key, report, levels))
    ranked.sort(key=lambda row: row[0])
    return ranked


def _single(policy, capacity, held, ranked):
    _integer(held, 0, capacity)
    after = min(held, policy['release_to'])
    request = policy['request']
    focus = None
    free = capacity - held
    if ranked and ranked[0][1]['score'] >= policy['preempt_threshold'] and after + request <= capacity:
        held = after
        focus = dict(ranked[0][1], cost=request)
        free = capacity - held - request
    samples = []
    for _, report, levels in ranked[1 if focus else 0:]:
        for level in levels:
            if level['cost'] <= free:
                fields = {k: report['fields'][k] for k in level['fields']}
                samples.append(dict(report, fields=fields, level=level['id'], cost=level['cost']))
                free -= level['cost']
                break
    return dict(held=held, focus=focus, samples=samples, free=free)


def _multi(policy, capacity, holdings, ranked):
    _require(type(holdings) is list, 'expected slot list')
    canonical.canonical_bytes(holdings)
    free = capacity
    for slot in holdings:
        _keys(slot, 'score cost preemptible')
        _integer(slot['score'])
        _require(type(slot['preemptible']) is bool, 'invalid preemption flag')
        free -= _integer(slot['cost'], 1)
    _require(free >= 0, 'infeasible holdings')
    slots = sorted(holdings, key=lambda s: (s['score'], s['cost'], s['preemptible']))
    # Successful releases always form a prefix of the weakest preemptible
    # slots. Probe that prefix without mutating it on an unsuccessful claim.
    weak = [s for s in slots if s['preemptible']]
    released = list(accumulate((s['cost'] for s in weak), initial=0))
    used = 0
    accepted = []
    for _, report, _ in ranked:
        deficit = report['cost'] - free
        if deficit > 0:
            if report['score'] < policy['preempt_threshold']:
                continue
            end = bisect_left(released, released[used] + deficit)
            if end > len(weak) or weak[end - 1]['score'] >= report['score']:
                continue
            free += released[end] - released[used]
            used = end
        free -= report['cost']
        accepted.append(report)
    held = []
    for slot in slots:
        if used and slot['preemptible']:
            used -= 1
        else:
            held.append(slot.copy())
    return dict(held=held, accepted=accepted, free=free)


def window(bp: dict, arbitration_id: str, values: dict, holdings: int | list[dict],
           candidates: list[tuple[dict, dict, dict]]) -> dict:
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
            settle = _single
        else:
            _require(arb['mode'] == 'multi_slot_preempt', 'unsupported window mode')
            _keys(policy, 'preempt_threshold')
            settle = _multi
        _integer(policy['preempt_threshold'], 0)
        ranked = _rank(candidates, slots, arb['score_ast'], values)
        result = settle(policy, capacity, holdings, ranked)
        canonical.canonical_bytes(result)
        return result
    except (KeyError, TypeError, IndexError, ValueError):
        # Do not expose a source field name, value or position in a failed batch.
        raise ValueError('invalid or over-budget projection window') from None
