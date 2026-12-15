"""Clock-local jobs on a private working runtime. No graph or native ledger writes."""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import re


LIMIT = 2**53 - 1
ALGORITHM = 'jobs.sha256/1'
NAME = r'[a-z][a-z0-9_-]{0,47}'
QUALIFIED = r'[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*'


def _check(ok, why):
    if not ok:
        raise ValueError('jobs: ' + why)


def _int(n, low=0):
    _check(type(n) is int and low <= n <= LIMIT, 'integer out of range')
    return n


def _name(s, pattern=NAME):
    _check(type(s) is str and len(s) <= 81 and re.fullmatch(pattern, s), 'invalid identifier')
    return s


def _fields(obj, required, optional=''):
    keys = set(required.split())
    _check(type(obj) is dict and keys <= obj.keys() <= keys.union(optional.split()),
           f'expected {required} (optional: {optional})')


def _encode(x):
    if type(x) is str:
        tag, data = b's', x.encode('utf8')
    elif type(x) is int:
        tag, data = b'i', str(x).encode('ascii')
    elif x is None:
        tag, data = b'n', b''
    else:
        _check(type(x) in (list, tuple), 'expected an ordered draw key')
        tag, data = b'l', b''.join(map(_encode, x))
    return tag + len(data).to_bytes(8, 'big') + data


def draw(seed, domain, rule, bindings, tick, trigger, site, index, low, high):
    """Addressed inclusive integer draw. Bindings are ordered (role, ref, generation)."""
    _check(type(seed) is int and seed.bit_length() <= 256, 'invalid seed')
    _name(rule, QUALIFIED)
    _check(all(type(x) is str and x for x in (domain, trigger, site)), 'invalid draw address')
    _check(type(bindings) in (list, tuple), 'unordered bindings')
    for b in bindings:
        _check(type(b) in (list, tuple) and len(b) == 3 and all(type(x) is str and x for x in b[:2]),
               'invalid draw binding')
        _int(b[2], 1)
    if tick is not None:
        _int(tick)
    _int(index)
    width = _int(high, -LIMIT) - _int(low, -LIMIT) + 1
    _check(width > 0, 'empty interval')
    key = _encode([ALGORITHM, seed, domain, rule, bindings, tick, trigger, site, index])
    bound = 2**256 - (2**256 % width)
    for retry in range(64):
        n = int.from_bytes(sha256(key + _encode(retry)).digest(), 'big')
        if n < bound:
            return dict(algorithm=ALGORITHM, digest=sha256(key).hexdigest(), result=low + n % width)
    raise ValueError('jobs: rejection sampling budget')


def _scope(rt, obj):
    clock, layer = obj['clock'], _name(obj['layer'], QUALIFIED)
    _check((clock is None and obj.get('op') == 'roll' and not obj.get('automatic')) or
           (type(clock) is str and clock in rt['times']), 'unknown clock')
    if 'layers' in rt:
        _check(layer in rt['layers'] and rt['layers'][layer].get('clock') == clock, 'wrong layer clock')
    _check(any(f['layer'] == layer for f in rt['facets'].values()), 'unknown layer')


def _actor(rt, scope, actor):
    f = rt['facets'].get(_name(actor))
    _check(f and f['layer'] == scope['layer'] and f.get('clock', scope['clock']) == scope['clock'],
           'actor outside action domain')
    return [f['actor'], _int(f.get('generation', 1), 1)]


def _resource(rt, r):
    _check(type(r) is dict, 'invalid resource')
    policy = r.get('policy')
    _check(policy in ('priority', 'lottery', 'deny_all', 'proportional', 'queue'), 'unknown policy')
    tool = r.get('kind') == 'tool'
    _check(tool or r.get('kind') == 'stock', 'unknown resource kind')
    extra = {'priority': 'scores tie', 'proportional': 'tie', 'queue': 'release timeout cancel'}
    _fields(r, 'kind policy layer clock ' + extra.get(policy, '') + ('' if tool else ' stock'),
            'generation materials' if tool else 'generation')
    _scope(rt, r)
    r['generation'] = _int(r.get('generation', 1), 1)
    if policy == 'queue':
        _check(tool and r['release'] == 'on_free' and r['cancel'] is True, 'incomplete queue policy')
        _int(r['timeout'], 1)
    elif policy == 'priority':
        _check(type(r['scores']) is dict and r['tie'] in ('id', 'lottery', 'deny_all'), 'priority tie')
        for actor, score in r['scores'].items():
            _actor(rt, r, actor)
            _int(score, -LIMIT)
    elif policy == 'proportional':
        _check(not tool and r['tie'] == 'id', 'proportional requires stock and id tie')
    if tool:
        r.update(materials=_int(r.get('materials', 0)), holder=None, queue=[], activities={})
    else:
        _int(r['stock'])
        r['holdings'] = {}


def _definition(rt, j, d):
    _check(type(d) is dict, 'invalid action')
    op = d.get('op')
    _check(op in ('roll', 'claim', 'start', 'pause', 'cancel', 'resume'), 'unknown op')
    if op == 'roll':
        d.setdefault('clock', None)
    args = {'roll': 'layer clock low high', 'claim': 'resource amount',
            'start': 'resource duration cost release_on_pause refund_unused'}
    _fields(d, 'op ' + args.get(op, 'resource'), 'automatic facet' + (' emit' if op in args else ''))
    _check(type(d.get('automatic', False)) is bool, 'automatic must be boolean')
    _check(not d.get('automatic') or ('facet' not in d and op != 'resume'), 'automatic action binding')
    if 'emit' in d:
        _name(d['emit'], QUALIFIED)
    if op == 'roll':
        _scope(rt, d)
        _check(_int(d['low'], -LIMIT) <= _int(d['high'], -LIMIT), 'empty roll interval')
        return
    r = j['resources'].get(_name(d['resource'], QUALIFIED))
    _check(r and (r['kind'] == 'stock') == (op == 'claim'), 'wrong resource for action')
    d.update(clock=r['clock'], layer=r['layer'])
    if op == 'claim':
        _int(d['amount'], 1)
    if op == 'start':
        _int(_int(d['duration'], 1) * _int(d['cost']))
        _check(all(type(d[k]) is bool for k in ('release_on_pause', 'refund_unused')), 'missing cost policy')


def _intent(rt, j, a, actor, automatic):
    d = j['actions'].get(_name(a['type'], QUALIFIED))
    _check(d and (automatic or not d.get('automatic')) and d.get('facet', actor) == actor,
           'unauthorized action type')
    identity = _actor(rt, d, actor)
    params = a.get('params', {})
    control = d['op'] in ('pause', 'cancel', 'resume')
    _fields(params, 'job' if control else '')
    return dict(id=_name(a['id']), type=a['type'], actor=actor, identity=identity,
                generation=j['resources'][d['resource']]['generation'] if 'resource' in d else None,
                job=_name(params['job']) if control else None)


def _key(q):
    return q['actor'] + ':' + q['id']


def initialize(runtime, spec):
    """Validate and lock a JSON plan once, without retaining caller-owned objects."""
    _check('jobs' not in runtime, 'already initialized')
    _fields(spec, '', 'resources actions schedule')
    _check(type(runtime['seed']) is int and runtime['seed'].bit_length() <= 256, 'invalid seed')
    j = dict(last={c: _int(t) for c, t in runtime['times'].items()}, seen={}, schedule=[],
             resources={}, actions={}, algorithm=ALGORITHM)
    clocks = {}
    for section in ('resources', 'actions'):
        table = spec.get(section, {})
        _check(type(table) is dict and len(table) <= 256, 'invalid ' + section)
        for name, raw in table.items():
            obj = deepcopy(raw)
            _name(name, QUALIFIED)
            if section == 'resources':
                _resource(runtime, obj)
            else:
                _definition(runtime, j, obj)
                if 'facet' in obj:
                    _actor(runtime, obj, obj['facet'])
            _check(clocks.setdefault(obj['layer'], obj['clock']) == obj['clock'], 'multiple clocks for layer')
            j[section][name] = obj
    for name, r in j['resources'].items():
        if r['policy'] == 'queue':
            _check(any(d['op'] == 'cancel' and d['resource'] == name for d in j['actions'].values()),
                   'queue needs a cancellation action')
    schedule = spec.get('schedule', [])
    _check(type(schedule) is list and len(schedule) <= 1024, 'invalid schedule')
    for a in schedule:
        _fields(a, 'at actor id type', 'params')
        q = _intent(runtime, j, a, a['actor'], True)
        d = j['actions'][q['type']]
        _check(d['clock'] is not None and _int(a['at']) > j['last'][d['clock']],
               'schedule must be on a clock and in the future')
        _check(d['op'] != 'resume' and _key(q) not in j['seen'], 'automatic resume or duplicate id')
        j['seen'][_key(q)] = None  # reserved, not callable by a player
        j['schedule'].append(dict(q, at=a['at'], clock=d['clock']))
    j['schedule'].sort(key=lambda q: (q['clock'], q['at'], _key(q)))
    runtime['jobs'] = j


def _event(q, now, status, emit=None, **data):
    return dict(type=emit or 'jobs.' + status.title(), source=q['actor'], at=now, action=q['id'],
                rule=q['type'], status=status, **data)


def _binding(q):
    return ['actor', 'node:' + q['actor'], q['identity'][1]]


def _allocate(rt, name, r, now, requests, available):
    """One contested slot or divisible lot. Requests are in canonical intent order."""
    policy = r['policy']
    total = sum(n for q, n in requests)
    if total <= available:
        return {_key(q): n for q, n in requests}, None
    if not available or policy == 'deny_all':
        return {}, None
    if policy == 'proportional':
        parts = {_key(q): divmod(n * available, total) for q, n in requests}
        extra = available - sum(n for n, rem in parts.values())
        ranked = sorted(parts, key=lambda k: (-parts[k][1], k))
        return {k: parts[k][0] + (i < extra) for i, k in enumerate(ranked)}, None
    pool = [(q, n) for q, n in requests if n <= available]
    if not pool:
        return {}, None
    if policy == 'priority':
        best = max(r['scores'].get(q['actor'], 0) for q, n in pool)
        pool = [(q, n) for q, n in pool if r['scores'].get(q['actor'], 0) == best]
        policy = r['tie']
    receipt = None
    if len(pool) > 1:
        if policy == 'deny_all':
            return {}, None
        if policy == 'lottery':
            bindings = [['resource', name, r['generation']]] + [_binding(q) for q, n in pool]
            trigger = sha256(_encode([[_key(q), q['type'], n] for q, n in pool])).hexdigest()
            receipt = draw(rt['seed'], r['layer'], name, bindings, now, trigger, 'winner', 0, 0, len(pool) - 1)
    q, n = pool[receipt['result'] if receipt else 0]
    return {_key(q): n}, receipt


def _validate(rt, q, r):
    _check(q['identity'] == _actor(rt, r, q['actor']) and q['generation'] == r.get('generation'),
           'stale participant or resource')


def _start(j, r, q, now):
    d = j['actions'][q['type']]
    reserve = d['cost'] * d['duration']
    if reserve > r['materials']:
        return _event(q, now, 'denied', reason='materials')
    _check(r['holder'] is None and _key(q) not in r['activities'], 'duplicate occupation')
    r['holder'] = _key(q)
    r['materials'] -= reserve
    r['activities'][_key(q)] = dict(q, progress=0, paid=0, reserved=reserve, status='running',
                                     revision=1, last=now, due=_int(now + d['duration']))
    return _event(q, now, 'granted', resource=d['resource'])


def _compete(rt, name, r, now, group, out):
    j = rt['jobs']
    tool = r['kind'] == 'tool'
    available = int(r['holder'] is None) if tool else r['stock']
    requests = []
    for q in sorted(group, key=_key):
        _validate(rt, q, r)
        d = j['actions'][q['type']]
        if tool and d['cost'] * d['duration'] > r['materials']:
            out.append(_event(q, now, 'denied', reason='materials'))
        else:
            requests.append((q, d.get('amount', 1)))
    grants, receipt = _allocate(rt, name, r, now, requests, available)
    for q, amount in requests:
        n = grants.get(_key(q), 0)
        if not n and r['policy'] == 'queue':
            expires = _int(now + r['timeout'])
            _check(len(r['queue']) < 1024, 'queue budget')
            r['queue'].append(dict(q, registered=now, expires=expires))
            event = _event(q, now, 'queued', expires=expires)
        elif not n:
            event = _event(q, now, 'denied', reason='unavailable')
        elif tool:
            event = _start(j, r, q, now)
        else:
            r['stock'] -= n
            actor = q['actor']
            r['holdings'][actor] = r['holdings'].get(actor, 0) + n
            d = j['actions'][q['type']]
            status = 'granted' if n == amount else 'partial'
            event = _event(q, now, status, d.get('emit') if n == amount else None, amount=n)
        event['resource'] = name
        if receipt and n:
            event['draw'] = receipt
        out.append(event)


def _finish(j, r, a, now, out):
    d = j['actions'][a['type']]
    _check(r['holder'] == _key(a) and a['progress'] == d['duration'] and not a['reserved'],
           'invalid completion')
    r['holder'] = None
    del r['activities'][_key(a)]
    out.append(_event(a, now, 'completed', d.get('emit'), paid=a['paid'], resource=d['resource']))


def _control(rt, r, q, now, out, automatic):
    j = rt['jobs']
    op = j['actions'][q['type']]['op']
    key = q['actor'] + ':' + q['job']
    a = r['activities'].get(key)
    if not a:
        if op == 'cancel':
            for i, waiting in enumerate(r['queue']):
                if _key(waiting) == key:
                    _validate(rt, waiting, r)
                    r['queue'].pop(i)
                    out.append(_event(q, now, 'cancelled', job=q['job'], refunded=0))
                    return
        _check(automatic, 'unknown or foreign activity')
        return  # stale scheduled interrupt, including pause superseded by cancel
    _validate(rt, a, r)
    d = j['actions'][a['type']]
    if op == 'resume':
        _check(a['status'] == 'paused', 'not paused')
        if r['holder'] not in (None, key):
            out.append(_event(q, now, 'denied', job=q['job'], reason='occupied'))
            return
        r['holder'] = key
        a.update(status='running', last=now, due=_int(now + d['duration'] - a['progress']))
        status = 'resumed'
    elif op == 'pause':
        if automatic and a['status'] == 'paused':
            return
        _check(a['status'] == 'running' and r['holder'] == key, 'not running')
        a.update(status='paused', due=None)
        if d['release_on_pause']:
            r['holder'] = None
        status = 'paused'
    else:
        if r['holder'] == key:
            r['holder'] = None
        del r['activities'][key]
        status = 'cancelled'
    a['revision'] += 1
    refund = a['reserved'] if status == 'cancelled' and d['refund_unused'] else 0
    r['materials'] = _int(r['materials'] + refund)
    out.append(_event(q, now, status, job=q['job'], progress=a['progress'], paid=a['paid'], refunded=refund))


def _settle(rt, r, now, out):
    """Completion is provisional until all scheduled interrupts have run."""
    j = rt['jobs']
    a = r['activities'].get(r['holder'])
    if a and a['due'] == now:
        _validate(rt, a, r)
        _finish(j, r, a, now, out)
    queue = r['queue']
    while queue and queue[0]['expires'] <= now:
        q = queue.pop(0)
        _validate(rt, q, r)
        out.append(_event(q, now, 'denied', reason='timeout'))
    while queue and r['holder'] is None:
        q = queue.pop(0)
        _validate(rt, q, r)
        out.append(_start(j, r, q, now))


def _batch(rt, now, intents, tools, out, automatic):
    j = rt['jobs']
    groups = defaultdict(list)
    for q in sorted(intents, key=lambda q: (j['actions'][q['type']]['op'], _key(q))):
        d = j['actions'][q['type']]
        op = d['op']
        if op == 'roll':
            _validate(rt, q, d)
            tick = now if d['clock'] is not None else None
            receipt = draw(rt['seed'], d['layer'], q['type'], [_binding(q)], tick, _key(q), 'roll', 0,
                           d['low'], d['high'])
            out.append(_event(q, now, 'rolled', d.get('emit'), draw=receipt))
        elif op in ('claim', 'start'):
            groups[d['resource']].append(q)
        else:  # cancel before pause, irrespective of definition order
            r = j['resources'][d['resource']]
            _validate(rt, q, r)
            _control(rt, r, q, now, out, automatic)
    for r in tools:
        _settle(rt, r, now, out)
    for name in sorted(groups):
        _compete(rt, name, j['resources'][name], now, groups[name], out)


def _clock(runtime, clock, now, *, event=False):
    j = runtime['jobs']
    _check(j['algorithm'] == ALGORITHM, 'unsupported draw algorithm')
    _int(now)
    if event and clock is None:
        _check(now == 0, 'clockless action timestamp')
    else:
        _check(type(clock) is str and clock in j['last'] and runtime['times'].get(clock) == now,
               'clock mismatch')
        _check(not event or now == j['last'][clock], 'unsettled clock')
    return j


def advance(runtime, clock, until):
    """Settle (last, until] on one already advanced clock, skipping empty intervals."""
    j = _clock(runtime, clock, until)
    last = j['last'][clock]
    _check(last <= until, 'backward advance')
    tools = [r for name, r in sorted(j['resources'].items()) if r['clock'] == clock and r['kind'] == 'tool']
    due = defaultdict(list)
    for q in j['schedule']:
        if q['clock'] == clock and q['at'] <= until:
            _check(q['at'] > last, 'missed schedule')
            due[q['at']].append(q)
    j['schedule'] = [q for q in j['schedule'] if q['clock'] != clock or q['at'] > until]
    out = []
    while last < until:
        now = min(due, default=until)
        running = []
        for r in tools:
            if r['queue']:
                now = min(now, r['queue'][0]['expires'])
            a = r['activities'].get(r['holder'])
            if a and a['status'] == 'running':
                now = min(now, a['due'])
                running.append((r, a))
        _check(last < now, 'stale deadline')
        for r, a in running:
            _validate(runtime, a, r)
            _check(a['last'] == last, 'inconsistent progress baseline')
            elapsed = now - last
            cost = elapsed * j['actions'][a['type']]['cost']
            a.update(last=now, progress=a['progress'] + elapsed, paid=a['paid'] + cost,
                     reserved=_int(a['reserved'] - cost))
        _batch(runtime, now, due.pop(now, []), tools, out, True)
        _check(len(out) <= 4096, 'event budget')
        last = j['last'][clock] = now
    return out


def act(runtime, clock, now, actions):
    """Serial endpoint actions. An exact intent retry is a no-op, not a new event."""
    j = _clock(runtime, clock, now, event=True)
    _check(type(actions) is list and len(actions) <= 32, 'invalid action batch')
    out = []
    for a in actions:
        _fields(a, 'id type roles', 'params')
        actor = runtime['active']
        _check(a['roles'] == {'actor': 'node:' + actor}, 'only the active facet may act')
        q = _intent(runtime, j, a, actor, False)
        d = j['actions'][q['type']]
        _check(clock == d['clock'], 'wrong action clock')
        if _key(q) in j['seen']:
            _check(j['seen'][_key(q)] == q, 'conflicting intent id')
            continue
        j['seen'][_key(q)] = q
        tools = [j['resources'][d['resource']]] if q['job'] else []
        _batch(runtime, now, [q], tools, out, False)
        _check(len(out) <= 4096, 'event budget')
    return out
