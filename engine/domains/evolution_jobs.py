"""Clock-local jobs on a private working runtime. No graph or native ledger writes."""
from copy import deepcopy
import json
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


def _native(op, seed, **payload):
    from meanwhile_native import evolution_jobs

    # A signed 256-bit seed does not fit a serde_json integer.
    _check(type(seed) is int and seed.bit_length() <= 256, 'invalid seed')
    request = dict(op=op, seed=str(seed), **payload)
    return json.loads(evolution_jobs(json.dumps(request, ensure_ascii=False, separators=(',', ':'))))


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
    _int(high, -LIMIT)
    _int(low, -LIMIT)
    return _native('draw', seed, domain=domain, rule=rule, bindings=bindings, tick=tick,
                   trigger=trigger, site=site, index=index, low=low, high=high)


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


def _scheduled_intent(rt, j, a):
    actor = a['actor']
    d = j['actions'].get(_name(a['type'], QUALIFIED))
    _check(d and d.get('facet', actor) == actor, 'unauthorized action type')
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
        q = _scheduled_intent(runtime, j, a)
        d = j['actions'][q['type']]
        _check(d['clock'] is not None and _int(a['at']) > j['last'][d['clock']],
               'schedule must be on a clock and in the future')
        _check(d['op'] != 'resume' and _key(q) not in j['seen'], 'automatic resume or duplicate id')
        j['seen'][_key(q)] = None  # reserved, not callable by a player
        j['schedule'].append(dict(q, at=a['at'], clock=d['clock']))
    j['schedule'].sort(key=lambda q: (q['clock'], q['at'], _key(q)))
    runtime['jobs'] = j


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


def _settle(runtime, op, clock, now, **payload):
    j = runtime['jobs']
    result = _native(op, runtime['seed'], clock=clock, now=now, facets=runtime['facets'],
                     actions=j['actions'], resources=j['resources'], **payload)
    # The upgrade contract compares declaration order, including nested scores
    # and unconsumed schedule entries. Never replace those with sorted JSON maps.
    for key, updated in result['resources'].items():
        resource = j['resources'][key]
        mutable = ('stock', 'holdings') if resource['kind'] == 'stock' else ('materials', 'holder', 'queue', 'activities')
        resource.update((k, updated[k]) for k in mutable)
    if op == 'advance':
        j['schedule'] = [j['schedule'][i] for i in result['pending']]
        j['last'][clock] = result['last']
    else:
        j['seen'].update(result['seen'])
    return result['events']


def advance(runtime, clock, until):
    """Settle (last, until] on one already advanced clock, skipping empty intervals."""
    j = _clock(runtime, clock, until)
    return _settle(runtime, 'advance', clock, until, last=j['last'][clock], schedule=j['schedule'])


def act(runtime, clock, now, actions):
    """Serial endpoint actions. An exact intent retry is a no-op, not a new event."""
    j = _clock(runtime, clock, now, event=True)
    _check(type(actions) is list and len(actions) <= 32, 'invalid action batch')
    if not actions:
        return []
    actor = runtime['active']
    # Keep the unbounded history on the host; the batch can only address these keys.
    keys = set()
    for a in actions:
        # JSON erases subclasses. Do not let one bypass the exact-type checks
        # or omit its key from the idempotency lookup.
        _check(type(a) is dict, 'expected id type roles (optional: params)')
        if isinstance(a.get('id'), str):
            _check(type(a['id']) is str, 'invalid identifier')
            keys.add(actor + ':' + a['id'])
    seen = {k: j['seen'][k] for k in keys if k in j['seen']}
    return _settle(runtime, 'act', clock, now, active=actor, requests=actions, seen=seen)
