"""One read-only, equal-cost choice window. No actions, grants, or mutable winners."""

from compiler import canonical, expressions
from .reducers import reduce_values


def _offers(plan, frames, complete):
    if complete is not True:
        raise ValueError('candidate selection requires complete local inputs')
    plan.validate(frames)
    for frame in frames:
        for rule in plan.rules:
            if expressions.evaluate(rule.when, frame):
                yield rule, frame


def eligible(plan, frames, *, complete, kind):
    """All matching proposals in source order, for existing unranked callers."""
    if not any(r.kind == kind for r in plan.rules):
        raise ValueError('unknown candidate kind')
    return [dict(kind=kind, **{name: frame[name] for name in rule.emit})
            for rule, frame in _offers(plan, frames, complete) if rule.kind == kind]


def select(plan, frames, *, complete, limit):
    """Rank once across kinds. Identical authorized offers have no individual identity."""
    if type(limit) is not int or not 1 <= limit <= 4096:
        raise ValueError('invalid candidate limit')
    offers = []
    for rule, frame in _offers(plan, frames, complete):
        features = [rule.kind, *(frame[name] for name in rule.emit + rule.basis)]
        offers.append(dict(score=expressions.evaluate(rule.score, frame), priority=rule.priority, features=features))
    result = reduce_values('top_k', offers, k=limit, tie_breaker='permitted_features', include_remaining=True)
    rules = {r.kind: r for r in plan.rules}
    rows = []
    for selection in result['selected']:
        kind, *values = selection['features']
        rule = rules[kind]
        split = len(rule.emit)
        rows.append(dict(kind=kind, fields=dict(zip(rule.emit, values[:split], strict=True)),
                         basis=dict(zip(rule.basis, values[split:], strict=True)), count=selection['count']))
    response = dict(rows=rows, complete=True, truncated=result['remaining'] > 0)
    canonical.canonical_bytes(response)
    return response
