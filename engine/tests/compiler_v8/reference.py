"""Pure V8-01..03 oracles. Inputs are verified IR records, not author declarations.

The caller supplies one authorized window, local assertions or a complete frozen
selection. These helpers neither discover outside references nor grant access.
"""

from copy import deepcopy

from compiler_v8 import canonical
from compiler_v8.expressions import evaluate
from runtime_v8.transforms import coexist_conflict, pack, unpack


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _uint(n, minimum=0):
    _require(type(n) is int and minimum <= n <= canonical.MAX_INT, 'invalid integer amount')
    return n


def latch(trigger: dict, active: bool, value: int) -> bool:
    """One Gauge write; the caller owns the branch-local latch bit."""
    lo, hi = trigger['stop_below'], trigger['start_above']
    _require(trigger['kind'] == 'hysteresis' and lo < hi and type(active) is bool
             and type(value) is int, 'invalid hysteresis')
    return value >= lo if active else value > hi


def share(capacity: int, weights: list[int], *, minimums=None, demands=None) -> list[int]:
    """Largest remainders. Within an identical feature class read shares as a multiset."""
    free = _uint(capacity)
    n = len(weights)
    shares = [0] * n if minimums is None else list(minimums)
    caps = [capacity] * n if demands is None else demands
    _require(len(shares) == len(caps) == n, 'different vector lengths')
    for w, low, high in zip(weights, shares, caps):
        _uint(w)
        _require(_uint(low) <= _uint(high), 'minimum exceeds demand')
        free -= low
    _require(free >= 0, 'infeasible minimums')
    while free:
        live = [i for i in range(n) if weights[i] and shares[i] < caps[i]]
        total = sum(weights[i] for i in live)
        if not total:
            break
        parts = {i: divmod(free * weights[i], total) for i in live}
        # Settle saturated requests before rounding anyone else's quota.
        full = [i for i in live if parts[i][0] >= caps[i] - shares[i]]
        if full:
            for i in full:
                free -= caps[i] - shares[i]
                shares[i] = caps[i]
            continue
        order = sorted(live, key=lambda i: (-parts[i][1], canonical.canonical_bytes(
            [weights[i], shares[i], caps[i]])))
        for i, (whole, _) in parts.items():
            shares[i] += whole
            free -= whole
        for i in order[:free]:
            shares[i] += 1
        break
    return shares


def _keys(row, keys):
    _require(type(row) is dict and row.keys() == set(keys.split()), 'invalid record shape')


def _level(projection, level_id):
    for level in projection['levels']:
        if level['id'] == level_id:
            return level
    raise ValueError('unknown projection level')


def _visible(projection, level, frame):
    fields = {}
    for key in level['fields']:
        _require(key in frame and type(frame[key]) in (int, bool), 'missing or non-scalar field')
        fields[key] = frame[key]
    _require(len(canonical.canonical_bytes(fields)) <= projection['limits']['max_bytes'],
             'projection byte limit')
    return fields


def _evaluate(ast, fields, metrics):
    # evaluate() accepts a flat snapshot. Bind by reference kind before flattening
    # so a metric cannot silently supply a redacted field (or vice versa).
    values = {}
    todo = [ast]
    while todo:
        node = todo.pop()
        if type(node) is not dict:
            continue
        for key, table in (('field', fields), ('anchor', fields), ('metric', metrics), ('axis', metrics)):
            if key in node:
                name = node[key]
                _require(table is not None and name in table, 'missing or unpermitted scalar')
                values[name] = table[name]
        todo.extend(node.get('args', ()))
    return evaluate(ast, values)


def project(projection: dict, frame: dict, level_id: str, *, metrics=None) -> dict | None:
    """Eligibility sees source slots. Only the authorized level reaches scoring."""
    level = _level(projection, level_id)
    if _evaluate(projection['eligibility_ast'], frame, metrics) is not True:
        return None
    return _visible(projection, level, frame)


def _rank(arb, reports, metrics):
    _require(arb['tie_breaker'] == 'permitted_features', 'unsupported tie breaker')
    candidates = []
    for projection, frame, level_id in reports:
        fields = project(projection, frame, level_id, metrics=metrics)
        if fields is None:
            continue
        score = _evaluate(arb['score_ast'], fields, metrics)
        _require(type(score) is int, 'expected integer priority')
        cost = _uint(_level(projection, level_id)['cost'], 1)
        candidates.append(dict(score=score, fields=fields, level=level_id, cost=cost))
    # Indistinguishable requests yield indistinguishable copies, never handles.
    return sorted(candidates, key=lambda c: (-c['score'], canonical.canonical_bytes(c['fields']),
                                             c['cost'], c['level']))


def single_focus(arb: dict, projection: dict, capacity: int, held: int, frames: list[dict],
                 *, level_id=None, metrics=None) -> dict:
    """One window. level_id caps the permitted precision (default: first level)."""
    _require(arb['mode'] == 'single_focus_preempt', 'expected single focus')
    _require(_uint(held) <= _uint(capacity), 'infeasible holdings')
    levels = projection['levels']
    if level_id is None:
        level_id = levels[0]['id']
    levels = levels[levels.index(_level(projection, level_id)):]
    ranked = _rank(arb, ((projection, f, level_id) for f in frames), metrics)
    policy = arb['policy']
    focus, samples = None, []
    free = capacity - held
    after = min(held, policy['release_to'])
    if (ranked and ranked[0]['score'] >= policy['preempt_threshold']
            and after + policy['request'] <= capacity):
        held = after
        focus = dict(ranked.pop(0), cost=policy['request'])
        free = capacity - held - focus['cost']
    for candidate in ranked:
        for level in levels:
            if level['cost'] <= free:
                fields = _visible(projection, level, candidate['fields'])
                samples.append(dict(candidate, level=level['id'], cost=level['cost'], fields=fields))
                free -= level['cost']
                break
    return dict(held=held, focus=focus, samples=samples, free=free)


def multi_slot(arb: dict, capacity: int, held: list[dict], reports, *, metrics=None) -> dict:
    """reports: (projection, frame, authorized level id) triples; level cost is indivisible.

    held: {score, cost, preemptible} slots. Return survivors and newly accepted reports.
    """
    _require(arb['mode'] == 'multi_slot_preempt', 'expected multi slot')
    free = _uint(capacity)
    for slot in held:
        _keys(slot, 'score cost preemptible')
        _require(type(slot['score']) is int and type(slot['preemptible']) is bool, 'invalid slot')
        free -= _uint(slot['cost'], 1)
    _require(free >= 0, 'infeasible holdings')
    slots = sorted(deepcopy(held), key=lambda s: (s['score'], s['cost'], s['preemptible']))
    accepted = []
    for candidate in _rank(arb, reports, metrics):
        remaining = free - candidate['cost']
        victims = set()
        if remaining < 0 and candidate['score'] >= arb['policy']['preempt_threshold']:
            for i, slot in enumerate(slots):
                if slot['preemptible'] and slot['score'] < candidate['score']:
                    victims.add(i)
                    remaining += slot['cost']
                    if remaining >= 0:
                        break
        if remaining >= 0:
            slots = [s for i, s in enumerate(slots) if i not in victims]
            free = remaining
            accepted.append(candidate)
    return dict(held=slots, accepted=accepted, free=free)
