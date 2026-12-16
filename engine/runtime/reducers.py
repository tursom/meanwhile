"""Pure reducers for complete, authorized, unmanaged local inputs (GC section 5).

Callers bind one unit and fixed-point precision per slot before evaluation. All
stored numbers are signed int64. Wider integer intermediates are exact; their
size is bounded by the canonical input limit and the noisy-or precision cap.
"""

from fractions import Fraction

from compiler import canonical


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _integer(value, low=-canonical.MAX_INT - 1, high=canonical.MAX_INT):
    _require(type(value) is int and low <= value <= high, 'integer outside range')
    return value


def _fields(row, required, optional=''):
    keys = set(required.split())
    _require(type(row) is dict and keys <= row.keys() <= keys.union(optional.split()),
             'invalid record fields')


def _name(value):
    _require(type(value) is str and value, 'expected nonempty local name')
    return value


def _ref(value):
    _fields(value, 'id gen')
    _name(value['id'])
    _integer(value['gen'], 1)
    return value


def _round(value, mode):
    if mode == 'floor':
        return value.numerator // value.denominator
    if mode == 'ceil':
        return -(-value.numerator // value.denominator)
    _require(mode == 'half_even', 'unsupported rounding mode')
    return round(value)


def _noisy_or(values, scale, rounding):
    groups = {}
    for row in values:
        _fields(row, 'group value')
        group = _name(row['group'])
        groups[group] = max(groups.get(group, 0), _integer(row['value'], 0, scale))
    # Bound the unreduced product, independent of input order and cancellation.
    _require(len(groups) * scale.bit_length() <= 65536, 'probability precision limit')
    miss = Fraction(1)
    for value in groups.values():
        miss *= Fraction(scale - value, scale)
    return _round((1 - miss) * scale, rounding)


def _top_k(values, options):
    _fields(options, 'k', 'tie_breaker include_remaining')
    k = _integer(options['k'], 1, 4096)
    _require(options.get('tie_breaker', 'canonical_local_order') in
             ('canonical_local_order', 'permitted_features'), 'unsupported tie breaker')
    remaining = options.get('include_remaining', False)
    _require(type(remaining) is bool, 'invalid remaining-count policy')
    classes = {}
    for row in values:
        _fields(row, 'score', 'priority features')
        score = _integer(row['score'])
        priority = _integer(row.get('priority', 0))
        features = row.get('features', [])
        _require(type(features) is list and all(type(v) in (str, bool, int) for v in features),
                 'expected permitted feature tuple')
        key = (-score, -priority, canonical.canonical_bytes(features))
        if key not in classes:
            classes[key] = dict(score=score, priority=priority, features=features.copy(), count=0)
        classes[key]['count'] += 1
    selected = []
    for key in sorted(classes):
        row = classes[key]
        row['count'] = min(k, row['count'])
        selected.append(row)
        k -= row['count']
        if not k:
            break
    result = dict(selected=selected)
    if remaining:
        result['remaining'] = max(0, len(values) - options['k'])
    canonical.canonical_bytes(result)
    return result


def reduce_values(op: str, values: list, *, complete=True, **options) -> int | dict:
    """Reduce once, rejecting unloaded/partial inputs even for empty collections.

    sum, clamped_sum(min,max), min/max(fallback) consume integers.
    weighted_avg(fallback,rounding) takes {value,weight}; noisy_or(scale,
    rounding='half_even') takes {value,group} with max per evidence group.
    top_k(k,include_remaining=False) takes {score,priority?,features?}; higher
    priority wins ties, then ascending canonical bytes of the permitted tuple.
    """
    _require(complete is True and type(values) is list, 'expected complete local collection')
    canonical.canonical_bytes(values)
    canonical.canonical_bytes(options)
    if op == 'sum':
        _fields(options, '')
        return _integer(sum(map(_integer, values)))
    if op == 'clamped_sum':
        _fields(options, 'min max')
        lo, hi = _integer(options['min']), _integer(options['max'])
        _require(lo <= hi, 'inverted clamp')
        return min(hi, max(lo, sum(map(_integer, values))))
    if op in ('min', 'max'):
        _fields(options, 'fallback')
        return (min if op == 'min' else max)(map(_integer, values), default=_integer(options['fallback']))
    if op == 'weighted_avg':
        _fields(options, 'fallback rounding')
        fallback = _integer(options['fallback'])
        total = weight = 0
        for row in values:
            _fields(row, 'value weight')
            w = _integer(row['weight'], 0)
            total += w * _integer(row['value'])
            weight += w
        return _round(Fraction(total, weight) if weight else Fraction(fallback), options['rounding'])
    if op == 'noisy_or':
        _fields(options, 'scale', 'rounding')
        return _noisy_or(values, _integer(options['scale'], 1), options.get('rounding', 'half_even'))
    if op == 'top_k':
        return _top_k(values, options)
    raise ValueError('unsupported reducer')


def contribution_key(identity: dict) -> str:
    """Full canonical local identity, not a lossy hash or a forwarding path."""
    _fields(identity, 'scope target slot source event rule site')
    _ref(identity['scope'])
    _ref(identity['target'])
    for field in ('slot', 'event', 'site'):
        _name(identity[field])
    rule = identity['rule']
    _fields(rule, 'id version')
    _name(rule['id'])
    _integer(rule['version'], 1)
    source = identity['source']
    if type(source) is dict and 'receipt' in source:
        _fields(source, 'receipt')
        _name(source['receipt'])  # ingress-issued local credential only
    else:
        _ref(source)
    return canonical.canonical_bytes(identity).decode()


class ContributionBatch:
    """Private working set. Apply effects in offer order, publish only after finish."""

    def __init__(self, state, *, max_records, max_bytes):
        _require(type(state) is dict, 'invalid contribution batch')
        self.max_records = _integer(max_records, 1)
        self.max_bytes = _integer(max_bytes, 1, canonical.MAX_BYTES)
        canonical.canonical_bytes(state)
        _require(len(state) <= max_records, 'contribution retention limit')
        for key in state:
            _require(contribution_key(canonical.loads(key)) == key, 'invalid stored contribution key')
        self.state = state.copy()
        self.accepted = {}

    def offer(self, identity, payload):
        key = contribution_key(identity)
        if key in self.state:
            _require(canonical.canonical_bytes(self.state[key]) == canonical.canonical_bytes(payload),
                     'conflicting contribution replay')
            return False
        _require(len(self.state) < self.max_records, 'contribution retention limit')
        self.state[key] = self.accepted[key] = payload
        return True

    def finish(self):
        _require(len(canonical.canonical_bytes(self.state)) <= self.max_bytes, 'contribution byte limit')
        return self.state


def record_contributions(state: dict, contributions: list, *, max_records=4096,
                         max_bytes=canonical.MAX_BYTES) -> dict:
    """Stage {identity,payload} records against an initially empty JSON map.

    Return {state,accepted}, both key -> payload maps, never an execution order.
    Publish the new state together with balances/events derived from accepted
    only. A conflict or retention limit aborts the whole batch; no eviction.
    """
    _require(type(state) is dict and type(contributions) is list, 'invalid contribution batch')
    batch = ContributionBatch(state, max_records=max_records, max_bytes=max_bytes)
    canonical.canonical_bytes(contributions)
    for row in contributions:
        _fields(row, 'identity payload')
        batch.offer(row['identity'], row['payload'])
    # Bound the entire replay envelope and break aliases even within payloads.
    return canonical.loads(canonical.canonical_bytes(dict(state=batch.finish(), accepted=batch.accepted)))
