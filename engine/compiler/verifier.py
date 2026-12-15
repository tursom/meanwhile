"""Independent, fail-closed verifier for the first lowered v8-draft profile."""

from collections.abc import Mapping
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
import math
import re
from typing import NamedTuple, Protocol

from . import canonical, errors as err
from .errors import child, fail


VERSION = 'meanwhile.ir/v8-draft'
FRAME_JOURNAL_VERSION = 'meanwhile.ir/v8-frame-journal-1'
FRAME_BIND_VERSION = 'meanwhile.ir/v8-frame-bind-1'
FRAME_TEXT_VERSION = 'meanwhile.ir/v8-frame-text-1'
TABLES = ('types', 'slots', 'metrics', 'projections', 'arbitrations', 'rules',
          'transforms', 'semantic_tasks')
_NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,63}')
_CID = re.compile(r'sha256:[0-9a-f]{64}')
_MIN = -canonical.MAX_INT - 1


class TrustContext(Protocol):
    """Supplied by the host, never deserialized from the artifact.

    grants maps live, approved handles to the complete artifact digest they bind.
    contracts maps approved slots to execution and artifact_digest, even locally.
    The host must refresh both for each decision, including revocations.
    """

    lockfile: dict
    scopes: list[dict]
    limits: Mapping[str, int]
    grants: Mapping[str, str]
    contracts: Mapping[str, Mapping[str, str]]


def _require(condition, path, message, code=err.E_INVALID_SCHEMA):
    if not condition:
        fail(path, code, message)


def _keys(obj, path, keys):
    _require(type(obj) is dict, path, 'expected object')
    expected = set(keys.split())
    if obj.keys() != expected:
        key = min(obj.keys() ^ expected)
        if key in ('scope', 'scope_id', 'origin_cid', 'source_scope', 'target_scope'):
            fail(child(path, key), err.E_CROSS_SCOPE_DIRECT_REF, 'not a local reference')
        fail(child(path, key), err.E_INVALID_SCHEMA, 'unknown or missing field')


def _quantity(obj, path, keys):
    _keys(obj, path, keys + (' unit' if 'unit' in obj else ''))
    if 'unit' in obj:
        _name(obj['unit'], path + '/unit')


def _unit(obj):
    return ((obj['unit'], 1),) if 'unit' in obj else ()


def _product(left, right, sign=1):
    powers = dict(left or ())
    for unit, power in right or ():
        powers[unit] = powers.get(unit, 0) + sign * power
    return tuple(sorted((k, v) for k, v in powers.items() if v))


class _Scalar(NamedTuple):
    kind: type
    low: int | Fraction = 0
    high: int | Fraction = 0
    # Literals are contextual in addition and comparisons, scalars in products.
    unit: tuple | None = None
    axis: str | None = None
    rational: bool = False


def _operation(op, operands, path):
    logical = op in ('and', 'or', 'not')
    expected = bool if logical or (op == 'eq' and operands[0].kind is bool) else int
    _require(all(x.kind is expected for x in operands), path, 'incompatible operands', err.E_TYPE_MISMATCH)
    if expected is bool:
        return _Scalar(bool)
    a, b = operands[0], operands[-1]
    axes = {x.axis for x in operands if x.axis is not None}
    _require(len(axes) <= 1, path, 'incompatible counter axes', err.E_TYPE_MISMATCH)
    axis = next(iter(axes), None)
    units = {x.unit for x in operands if x.unit is not None}
    if op in ('mul', 'div'):
        unit = _product(a.unit, b.unit, -1 if op == 'div' else 1) if units else None
    else:
        _require(len(units) <= 1, path, 'incompatible units', err.E_TYPE_MISMATCH)
        unit = next(iter(units), None)
    rational = any(x.rational for x in operands)
    if op in ('floor', 'ceil'):
        rounding = math.floor if op == 'floor' else math.ceil
        lo, hi, rational = rounding(a.low), rounding(a.high), False
    elif op == 'clamp':
        lower, upper = operands[1].low, operands[2].high
        lo, hi = (min(upper, max(lower, n)) for n in (a.low, a.high))
    elif op in ('min', 'max'):
        combine = min if op == 'min' else max
        lo, hi = combine(a.low, b.low), combine(a.high, b.high)
    elif op == 'add':
        lo, hi = a.low + b.low, a.high + b.high
    elif op == 'sub':
        lo, hi = a.low - b.high, a.high - b.low
    elif op in ('mul', 'div'):
        if op == 'div':
            _require(b.low > 0, path + '/args/1', 'divisor not proven positive', err.E_TYPE_MISMATCH)
            rational = True
        bounds = [Fraction(x, y) if op == 'div' else x * y
                  for x in (a.low, a.high) for y in (b.low, b.high)]
        lo, hi = min(bounds), max(bounds)
    else:
        return _Scalar(bool)
    _require(_MIN <= lo <= hi <= canonical.MAX_INT, path, 'possible arithmetic overflow', err.E_TYPE_MISMATCH)
    return _Scalar(int, lo, hi, unit, axis, rational)


def _array(value, path):
    _require(type(value) is list, path, 'expected array')
    return value


def _name(value, path):
    _require(type(value) is str and _NAME.fullmatch(value), path, 'expected local identifier')
    return value


def _int(value, path, minimum=0):
    _require(type(value) is int and value >= minimum, path, 'expected bounded integer',
             err.E_TYPE_MISMATCH)
    return value


def _index(rows, path):
    index = {}
    for i, row in enumerate(_array(rows, path)):
        p = child(path, i)
        _require(type(row) is dict, p, 'expected record')
        key = _name(row.get('id'), p + '/id')
        _require(key not in index, p + '/id', 'duplicate id', err.E_AMBIGUOUS_SYMBOL)
        index[key] = row
    return index


def _ref(table, key, path):
    if type(key) is dict or (type(key) is str and any(c in key for c in '/:.')):
        fail(path, err.E_CROSS_SCOPE_DIRECT_REF, 'reference must be local')
    _require(_name(key, path) in table, path, 'unknown local reference', err.E_UNRESOLVED_SYMBOL)
    return table[key]


def _refs(table, keys, path):
    for i, key in enumerate(_array(keys, path)):
        _ref(table, key, child(path, i))
    _require(keys == sorted(set(keys)), path, 'expected sorted unique reference set')
    return set(keys)


def _limits(value, path, fields, limits, *, propagation=False):
    if propagation:
        for k in fields.split():
            if type(value) is not dict or type(value.get(k)) is not int or value[k] <= 0:
                fail(child(path, k), err.E_UNBOUNDED_PROPAGATION, 'missing finite propagation limit')
    _keys(value, path, fields)
    for key in fields.split():
        n = _int(value[key], child(path, key), 1)
        limit = limits.get(key) if limits is not None else canonical.MAX_INT
        _require(type(limit) is int and n <= limit <= canonical.MAX_INT, child(path, key), 'host limit exceeded',
                 err.E_BUDGET_EXCEEDED)


def _lock(lock, trust):
    path = '/lockfile'
    if type(lock) is dict and 'assembly_cid' in lock:
        _keys(lock, path, 'packages assembly_cid')
        cid = lock['assembly_cid']
        _require(type(cid) is str and _CID.fullmatch(cid), path + '/assembly_cid', 'expected assembly CID')
    else:
        _keys(lock, path, 'packages')
    packages = _array(lock['packages'], path + '/packages')
    names = []
    for i, package in enumerate(packages):
        p = f'{path}/packages/{i}'
        _keys(package, p, 'id version cid')
        name, version, cid = package['id'], package['version'], package['cid']
        _require(type(name) is str and len(name) <= 192 and
                 re.fullmatch(r'[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*', name), p + '/id', 'package id')
        _require(type(version) is str and re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}', version),
                 p + '/version', 'expected exact version')
        _require(type(cid) is str and _CID.fullmatch(cid), p + '/cid', 'expected sha256 CID')
        names.append(name)
    _require(names == sorted(set(names)), path, 'packages must be sorted and unique')
    _require(lock == trust.lockfile, path, 'lock does not match trusted closure', err.E_INTEGRITY)


def _topology(meta, blueprints, trust, limits):
    path = '/meta_topology'
    _keys(meta, path, 'scopes grants routes')
    scopes = _index(meta['scopes'], path + '/scopes')
    _require(scopes, path + '/scopes', 'missing scope')
    for i, scope in enumerate(scopes.values()):
        p = f'{path}/scopes/{i}'
        _keys(scope, p, 'id gen blueprint')
        _int(scope['gen'], p + '/gen', 1)
        _ref(blueprints, scope['blueprint'], p + '/blueprint')
    _require(trust is None or (meta['scopes'] == trust.scopes and
             all(type(s['gen']) is int for s in trust.scopes)), path + '/scopes', 'unbound scope or generation',
             err.E_CAPABILITY_UNGRANTED)
    _require({s['blueprint'] for s in scopes.values()} == blueprints.keys(), path, 'unused blueprint')

    grants = _index(meta['grants'], path + '/grants')
    for i, grant in enumerate(grants.values()):
        p = f'{path}/grants/{i}'
        _keys(grant, p, 'id action holder revision')
        _name(grant['holder'], p + '/holder')
        _int(grant['revision'], p + '/revision', 1)
    used, connected, graph = set(), set(), {}
    for i, route in enumerate(_array(meta['routes'], path + '/routes')):
        p = f'{path}/routes/{i}'
        _require(type(route) is dict and 'out_grant' in route and 'in_grant' in route,
                 p, 'route needs both grants', err.E_CAPABILITY_UNGRANTED)
        _keys(route, p, 'channel source target projection inlet limits valid_while out_grant in_grant')
        for key in ('channel', 'valid_while'):
            _name(route[key], child(p, key))
        src = _ref(scopes, route['source'], p + '/source')
        dst = _ref(scopes, route['target'], p + '/target')
        _require(src != dst, p, 'expected cross-scope route')
        graph.setdefault(dst['id'], set()).add(src['id'])
        source, landing = blueprints[src['blueprint']], blueprints[dst['blueprint']]
        projection = _ref(source.projections, route['projection'], p + '/projection')
        inlet = _ref(landing.slots, route['inlet'], p + '/inlet')
        endpoint = (dst['id'], inlet['id'])
        _require(endpoint not in connected, p + '/inlet', 'duplicate route writer', err.E_CAPABILITY_UNGRANTED)
        connected.add(endpoint)
        _require(inlet['kind'] == 'Inlet' and inlet['frame'] == projection['output'], p + '/inlet',
                 'incompatible port', err.E_TYPE_MISMATCH)
        if 'projection' in inlet:
            local = _ref(landing.projections, inlet['projection'], p + '/inlet')
            _require(canonical.canonical_bytes(local) == canonical.canonical_bytes(dict(projection, id=local['id'])) and
                     landing.cost_units.get(local['id']) == source.cost_units.get(projection['id']),
                     p + '/inlet', 'incompatible sampling profile', err.E_TYPE_MISMATCH)
            for field in sorted(source.dependencies['projection', projection['id']]):
                _require(field in source.slots and source.slots[field] == landing.slots.get(field)
                         and 'axis' not in source.slots[field], p + '/inlet',
                         'incompatible field domain or nonportable guard', err.E_TYPE_MISMATCH)
        else:
            _require(source is landing, p + '/inlet', 'missing landing projection', err.E_CAPABILITY_UNGRANTED)
        # Legacy unbound ports cannot be used by a window.
        for arb in landing.arbitrations.values() if 'projection' in inlet else ():
            if arb['mode'] == 'proportional_share':
                continue
            capacity = landing.metrics[arb['capacity_metric']]
            _require(source.cost_units.get(projection['id']) == capacity.get('unit'),
                     p + '/projection', 'cost and capacity units differ', err.E_TYPE_MISMATCH)
            _require(landing.scores[arb['id']] <= set(projection['levels'][0]['fields']),
                     p + '/projection', 'score reads unprojected fields', err.E_CAPABILITY_UNGRANTED)
        _limits(route['limits'], p + '/limits', 'max_depth max_nodes max_bytes', limits, propagation=True)
        if projection['id'] in source.text_reservations:
            _require(source.text_reservations[projection['id']] <= route['limits']['max_bytes'],
                     p + '/limits/max_bytes', 'route cannot reserve text frame', err.E_BUDGET_EXCEEDED)
        for key, action in (('out_grant', 'PROJECT_OUT'), ('in_grant', 'INGEST')):
            handle = _name(route[key], child(p, key))
            _require(handle not in used and handle in grants and grants[handle]['action'] == action,
                     child(p, key), 'missing, reused or wrong-direction grant', err.E_CAPABILITY_UNGRANTED)
            used.add(handle)
    _require(used == grants.keys(), path + '/grants', 'unbound grant', err.E_CAPABILITY_UNGRANTED)
    for scope in scopes.values():
        for slot in blueprints[scope['blueprint']].slots.values():
            if slot['kind'] == 'Inlet' and 'projection' in slot:
                _require((scope['id'], slot['id']) in connected, path + '/routes', 'unconnected inlet',
                         err.E_CAPABILITY_UNGRANTED)
    try:
        TopologicalSorter(graph).prepare()
    except CycleError:
        fail(path + '/routes', err.E_UNBOUNDED_PROPAGATION, 'cyclic delivery is unsupported')
    return used


class _Blueprint:
    def __init__(self, obj, path, trust, limits=None):
        self.trust = trust
        self.limits = trust.limits if trust is not None else limits
        self.dependencies = {}
        self.frame_journals = set()
        self.frame_bindings = {}
        self.text_reservations = {}
        self.bounds, self.anchors, self.scores = {}, {}, {}
        _keys(obj, path, 'initial ' + ' '.join(TABLES) +
              (' cost_units' if type(obj) is dict and 'cost_units' in obj else ''))
        for name in TABLES:
            setattr(self, name, _index(obj[name], child(path, name)))
        _require(not self.slots.keys() & self.metrics.keys(), path, 'overlapping slot and metric ids',
                 err.E_AMBIGUOUS_SYMBOL)
        self.resources = self.slots | self.metrics
        self.cost_units = obj.get('cost_units', {})
        _require(type(self.cost_units) is dict, path + '/cost_units', 'expected cost unit map')
        for key, unit in self.cost_units.items():
            p = child(path + '/cost_units', key)
            _ref(self.projections, key, p)
            _name(unit, p)
        for name in ('types', 'slots', 'metrics', 'projections', 'arbitrations', 'transforms',
                     'semantic_tasks', 'rules'):
            check = getattr(self, '_check_' + name)
            items = {key: (item, f'{path}/{name}/{i}')
                     for i, (key, item) in enumerate(getattr(self, name).items())}
            order = items.keys()
            if name == 'metrics':
                graph = {}
                for key, (item, p) in items.items():
                    deps = graph[key] = set()
                    stack = [item.get('expr_ast')]
                    while stack:
                        node = stack.pop()
                        if type(node) is dict:
                            for field in ('metric', 'axis'):
                                dep = node.get(field)
                                if type(dep) is str and dep in items:
                                    deps.add(dep)
                            if type(node.get('args')) is list:
                                stack.extend(node['args'])
                    for field in ('axis', 'source'):
                        dep = item.get(field)
                        if type(dep) is str and dep in items:
                            deps.add(dep)
                try:
                    order = list(TopologicalSorter(graph).static_order())
                except CycleError as exc:
                    fail(items[exc.args[1][0]][1], err.E_CYCLIC_DEPENDENCY, 'cyclic metric dependencies')
            for key in order:
                check(*items[key])
        self._check_transform_links(path + '/transforms')
        for i, task in enumerate(self.semantic_tasks.values()):
            _require(self.frame_journals.isdisjoint(task['writes']), f'{path}/semantic_tasks/{i}/writes',
                     'frame journal cannot also be written by a task', err.E_AMBIGUOUS_SYMBOL)
        self._check_initial(obj['initial'], path + '/initial')
        invoked = {e['task'] for r in self.rules.values() for e in r['effects'] if 'task' in e}
        _require(invoked == self.semantic_tasks.keys(), path + '/semantic_tasks', 'unreachable task',
                 err.E_CAPABILITY_UNGRANTED)

    def _check_types(self, t, path):
        _keys(t, path, 'id kind')
        _require(t['kind'] in ('Node', 'Frame', 'Edge', 'AuditTag'), path, 'unsupported type')

    def _check_slots(self, slot, path):
        kind = slot.get('kind')
        if kind == 'Inlet':
            _keys(slot, path, 'id kind frame projection' if 'projection' in slot else 'id kind frame')
            if 'projection' in slot:
                _ref(self.projections, slot['projection'], path + '/projection')
            _require(_ref(self.types, slot['frame'], path + '/frame')['kind'] == 'Frame', path, 'expected frame')
        elif kind == 'FrameText':
            _keys(slot, path, 'id kind max_utf8_bytes')
            bound = _int(slot['max_utf8_bytes'], path + '/max_utf8_bytes', 1)
            _require(bound <= canonical.MAX_FRAME_TEXT_BYTES, path + '/max_utf8_bytes',
                     'invalid frame text bound', err.E_BUDGET_EXCEEDED)
        elif kind == 'Integer':
            _quantity(slot, path, 'id kind min max' + (' axis' if 'axis' in slot else ''))
            lo = _int(slot['min'], path + '/min', -canonical.MAX_INT - 1)
            _int(slot['max'], path + '/max', lo)
            if 'axis' in slot:
                m = _ref(self.metrics, slot['axis'], path + '/axis')
                _require(m.get('kind') == 'Counter' and lo >= 0 and _unit(slot) == _unit(m),
                         path + '/axis', 'invalid anchor domain', err.E_TYPE_MISMATCH)
                self.anchors[slot['id']] = m['id']
        else:
            _keys(slot, path, 'id kind')
            _require(kind in ('Boolean', 'Text', 'Selector', 'Managed', 'Journal'), path, 'unsupported slot kind')

    def _check_initial(self, values, path):
        for i, item in enumerate(_index(values, path).values()):
            p = child(path, i)
            _keys(item, p, 'id value')
            slot = _ref(self.slots, item['id'], p + '/id')
            value = item['value']
            valid = ((slot['kind'] == 'Integer' and type(value) is int and slot['min'] <= value <= slot['max'])
                     or (slot['kind'] == 'Boolean' and type(value) is bool)
                     or (slot['kind'] == 'Text' and type(value) is str and 1 <= len(value) <= 4096)
                     or (slot['kind'] == 'FrameText' and canonical.frame_text_fits(value, slot['max_utf8_bytes'])))
            _require(valid, p + '/value', 'invalid slot initializer', err.E_TYPE_MISMATCH)
            if slot['id'] in self.anchors:
                _require(value <= self.metrics[self.anchors[slot['id']]]['initial'], p + '/value',
                         'anchor later than initial axis', err.E_TYPE_MISMATCH)

    def _expr(self, node, path, reads):
        """Infer the domain at every intermediate operation, not just at the root."""
        if type(node) is int:
            return _Scalar(int, node, node)
        if type(node) is bool:
            return _Scalar(bool)
        _require(type(node) is dict, path, 'expected expression')
        for key in ('scope', 'scope_id', 'origin_cid', 'source_scope', 'target_scope'):
            if key in node:
                fail(child(path, key), err.E_CROSS_SCOPE_DIRECT_REF, 'not a local expression')
        if 'field' in node:
            _keys(node, path, 'field')
            slot = _ref(self.slots, node['field'], path + '/field')
            reads.add(slot['id'])
            _require(slot['kind'] in ('Integer', 'Boolean'), path, 'expected scalar', err.E_TYPE_MISMATCH)
            if slot['kind'] == 'Boolean':
                return _Scalar(bool)
            return _Scalar(int, slot['min'], slot['max'], _unit(slot), slot.get('axis'))
        if 'metric' in node:
            _keys(node, path, 'metric')
            metric = _ref(self.metrics, node['metric'], path + '/metric')
            reads.add(metric['id'])
            return self.bounds[metric['id']]
        op = node.get('op')
        if op == 'delta_since':
            _keys(node, path, 'op axis anchor')
            axis = _ref(self.metrics, node['axis'], path + '/axis')
            anchor = _ref(self.slots, node['anchor'], path + '/anchor')
            _require(axis.get('kind') == 'Counter' and anchor['kind'] == 'Integer' and anchor['min'] >= 0
                     and _unit(axis) == _unit(anchor)
                     and self.anchors.setdefault(anchor['id'], axis['id']) == axis['id'],
                     path, 'invalid elapsed axis or anchor', err.E_TYPE_MISMATCH)
            reads.update((axis['id'], anchor['id']))
            return _Scalar(int, 0, canonical.MAX_INT - anchor['min'], _unit(axis), axis['id'])
        _keys(node, path, 'op args')
        numeric = ('add', 'sub', 'mul', 'div', 'max', 'min', 'clamp', 'floor', 'ceil')
        logical = ('and', 'or', 'not')
        _require(op in numeric + logical + ('lt', 'lte', 'gt', 'gte', 'eq'), path + '/op', 'unknown operation')
        args = _array(node['args'], path + '/args')
        arity = 3 if op == 'clamp' else 1 if op in ('floor', 'ceil', 'not') else 2
        _require(len(args) == arity, path + '/args', 'wrong arity')
        types = [self._expr(a, f'{path}/args/{i}', reads) for i, a in enumerate(args)]
        if op == 'clamp':
            _require(type(args[1]) is int and type(args[2]) is int and args[1] <= args[2], path,
                     'invalid clamp range', err.E_TYPE_MISMATCH)
        return _operation(op, types, path)

    def _check_metrics(self, metric, path):
        kind = metric.get('kind')
        key = metric['id']
        if kind == 'Counter':
            _quantity(metric, path, 'id kind initial')
            initial = _int(metric['initial'], path + '/initial')
            self.bounds[key] = _Scalar(int, initial, canonical.MAX_INT, _unit(metric), key)
        elif kind == 'Gauge':
            _quantity(metric, path, 'id kind min max initial')
            low = _int(metric['min'], path + '/min', -canonical.MAX_INT - 1)
            initial = _int(metric['initial'], path + '/initial', low)
            high = _int(metric['max'], path + '/max', initial)
            self.bounds[key] = _Scalar(int, low, high, _unit(metric))
        elif kind == 'IntegratedCounter':
            _quantity(metric, path, 'id kind axis source weight_ast')
            for field, need in (('axis', 'Counter'), ('source', 'Gauge')):
                m = _ref(self.metrics, metric[field], child(path, field))
                _require(m.get('kind') == need, child(path, field), 'invalid metric kind', err.E_TYPE_MISMATCH)
            reads = set()
            weight = self._expr(metric['weight_ast'], path + '/weight_ast', reads)
            self.dependencies[key] = {metric['axis'], metric['source']}
            _require(weight.kind is int and weight.low >= 0 and reads <= {metric['source']},
                     path + '/weight_ast', 'expected nonnegative weight of source', err.E_TYPE_MISMATCH)
            unit = _product(self.bounds[metric['axis']].unit, weight.unit)
            _require('unit' not in metric or unit == _unit(metric), path + '/unit',
                     'incorrect integrated unit', err.E_TYPE_MISMATCH)
            self.bounds[key] = _Scalar(int, 0, canonical.MAX_INT, unit, key)
        else:
            _quantity(metric, path, 'id kind target expr_ast states')
            _require(kind == 'Derived', path + '/kind', 'unsupported metric')
            target = _ref(self.types, metric['target'], path + '/target')
            _require(target['kind'] in ('Node', 'Edge'), path + '/target', 'invalid target', err.E_TYPE_MISMATCH)
            reads = set()
            value = self._expr(metric['expr_ast'], path + '/expr_ast', reads)
            _require(value.kind is int and not value.rational, path + '/expr_ast',
                     'expected explicitly rounded integer metric', err.E_TYPE_MISMATCH)
            _require('unit' not in metric or value.unit in (None, _unit(metric)), path + '/unit',
                     'incorrect derived unit', err.E_TYPE_MISMATCH)
            self.bounds[key] = value._replace(unit=value.unit if value.unit is not None else _unit(metric))
            self.dependencies[metric['id']] = reads
            states = _array(metric['states'], path + '/states')
            names, previous = set(), None
            for i, row in enumerate(states):
                p = f'{path}/states/{i}'
                _require(type(row) is list and len(row) == 3, p, 'invalid state interval')
                lo = _int(row[0], p, -canonical.MAX_INT - 1)
                hi = _int(row[1], p, lo)
                name = _name(row[2], p)
                _require(name not in names and (previous is None or hi == previous - 1), p,
                         'duplicate state, gap or overlap', err.E_TYPE_MISMATCH)
                previous = lo
                names.add(name)
            if states:
                _require(states[-1][0] <= value.low and value.high <= states[0][1], path + '/states',
                         'states do not cover result domain', err.E_TYPE_MISMATCH)

    def _check_projections(self, proj, path):
        _keys(proj, path, 'id input output eligibility_ast levels limits')
        for key in ('input', 'output'):
            t = _ref(self.types, proj[key], child(path, key))
            _require(t['kind'] == 'Frame', path, 'expected frame type', err.E_TYPE_MISMATCH)
        reads = set()
        value = self._expr(proj['eligibility_ast'], path + '/eligibility_ast', reads)
        _require(value.kind is bool, path + '/eligibility_ast', 'expected boolean eligibility', err.E_TYPE_MISMATCH)
        _limits(proj['limits'], path + '/limits', 'max_hops max_visited_nodes max_bytes',
                self.limits, propagation=True)
        levels = _index(proj['levels'], path + '/levels')
        _require(levels, path + '/levels', 'projection without levels')
        previous = None
        for i, level in enumerate(levels.values()):
            p = f'{path}/levels/{i}'
            _keys(level, p, 'id cost fields')
            cost = _int(level['cost'], p + '/cost', 1)
            fields = _refs(self.slots, level['fields'], p + '/fields')
            _require(all(self.slots[k]['kind'] in ('Integer', 'Boolean', 'FrameText') for k in fields), p,
                     'non-projectable slot', err.E_CAPABILITY_UNGRANTED)
            if previous:
                _require(cost < previous[0] and fields <= previous[1], p, 'invalid level order or fields')
            previous = cost, fields
        top = proj['levels'][0]['fields']
        if any(self.slots[k]['kind'] == 'FrameText' for k in top):
            size = canonical.frame_reservation(self.slots, top)
            _require(size <= proj['limits']['max_bytes'], path + '/limits/max_bytes',
                     'projection cannot reserve text frame', err.E_BUDGET_EXCEEDED)
            self.text_reservations[proj['id']] = size
        self.dependencies[('projection', proj['id'])] = reads | set(top)

    def _check_arbitrations(self, arb, path):
        _keys(arb, path, 'id capacity_metric mode score_ast policy tie_breaker')
        capacity = _ref(self.metrics, arb['capacity_metric'], path + '/capacity_metric')
        _require(capacity['kind'] == 'Gauge' and capacity['min'] >= 0, path, 'invalid capacity',
                 err.E_TYPE_MISMATCH)
        _require(arb['tie_breaker'] == 'permitted_features', path, 'invalid tie breaker')
        reads = set()
        score = self._expr(arb['score_ast'], path + '/score_ast', reads)
        self.scores[arb['id']] = reads & self.slots.keys()
        _require(score.kind is int and not score.rational, path + '/score_ast',
                 'expected explicitly rounded integer score', err.E_TYPE_MISMATCH)
        policy = arb['policy']
        p = path + '/policy'
        if arb['mode'] == 'single_focus_preempt':
            _keys(policy, p, 'preempt_threshold release_to request')
            _int(policy['preempt_threshold'], p + '/preempt_threshold')
            held = _int(policy['release_to'], p + '/release_to')
            request = _int(policy['request'], p + '/request', 1)
            _require(held + request <= capacity['max'], p, 'infeasible allocation', err.E_TYPE_MISMATCH)
        elif arb['mode'] == 'multi_slot_preempt':
            _keys(policy, p, 'preempt_threshold')
            _int(policy['preempt_threshold'], p + '/preempt_threshold')
        elif arb['mode'] == 'proportional_share':
            _require(score.low >= 0 and score.unit in (None, _unit(capacity)), path + '/score_ast',
                     'negative or incompatible share weight', err.E_TYPE_MISMATCH)
            _keys(policy, p, 'remainder')
            _require(policy['remainder'] == 'largest', p, 'unsupported distribution')
        else:
            fail(path + '/mode', err.E_INVALID_SCHEMA, 'unknown arbitration')

    def _check_transforms(self, x, path):
        _require('conservation' in x, path, 'missing conservation declaration', err.E_CONSERVATION_UNDECLARED)
        keys = 'id op selector policy conservation limits'
        _keys(x, path, keys if x.get('op') == 'Merge' else keys + ' mode')
        slot = _ref(self.slots, x['selector'], path + '/selector')
        _require(slot['kind'] == 'Selector' and x['conservation'] == [], path,
                 'profile only supports unmanaged selectors', err.E_CONSERVATION_UNDECLARED)
        policy, p = x['policy'], path + '/policy'
        pair = (x['op'], x.get('mode'))
        fields = 'max_nodes max_bytes'
        if pair in (('Collapse', 'lossless_pack'), ('Expand', 'verified_decompress')):
            _require(policy == {'codec': 'zstd', 'digest': 'sha256', 'digest_field': 'unpacked_cid'},
                     p, 'missing lossless integrity contract', err.E_INVALID_TRANSFORM_MODE)
            fields = 'max_nodes max_bytes max_unpacked_bytes'
        elif pair in (('Collapse', 'lossy_summary'), ('Collapse', 'edge_reduction')):
            _keys(policy, p, 'target_type')
            target = _ref(self.types, policy['target_type'], p + '/target_type')
            expected = 'Node' if x['mode'] == 'lossy_summary' else 'Edge'
            _require(target['kind'] == expected, p, 'wrong collapse result', err.E_INVALID_TRANSFORM_MODE)
        elif x['op'] == 'Merge':
            _keys(policy, p, 'mode edge_type')
            _require(policy['mode'] in ('history_preserving_supersede', 'coexist_conflict'),
                     p + '/mode', 'unsupported merge policy', err.E_INVALID_TRANSFORM_MODE)
            edge = _ref(self.types, policy['edge_type'], p + '/edge_type')
            _require(edge['kind'] == 'Edge', p + '/edge_type', 'expected merge edge', err.E_INVALID_TRANSFORM_MODE)
        elif pair == ('Expand', 'semantic_reconstruct'):
            _keys(policy, p, 'audit_tag')
            tag = _ref(self.types, policy['audit_tag'], p + '/audit_tag')
            _require(tag['kind'] == 'AuditTag', p + '/audit_tag', 'expected reconstruction audit tag',
                     err.E_INVALID_TRANSFORM_MODE)
        else:
            fail(path + '/mode', err.E_INVALID_TRANSFORM_MODE, 'unsupported transform mode')
        _limits(x['limits'], path + '/limits', fields, self.limits)

    def _check_transform_links(self, path):
        # Both lossless modes already require the same fixed codec and digest contract.
        packed = {x['selector'] for x in self.transforms.values() if x.get('mode') == 'lossless_pack'}
        reducers = {task['reducer'] for task in self.semantic_tasks.values() if type(task['reducer']) is str}
        for i, x in enumerate(self.transforms.values()):
            if x.get('mode') == 'verified_decompress':
                _require(x['selector'] in packed, f'{path}/{i}/selector', 'no matching lossless pack',
                         err.E_INVALID_TRANSFORM_MODE)
                for source in self.transforms.values():
                    if source.get('mode') == 'lossless_pack' and source['selector'] == x['selector']:
                        _require(all(x['limits'][k] >= v for k, v in source['limits'].items()),
                                 f'{path}/{i}/limits', 'restore cannot cover pack bounds', err.E_INVALID_TRANSFORM_MODE)
            elif x.get('mode') == 'semantic_reconstruct':
                _require(x['id'] in reducers, f'{path}/{i}', 'reconstruction requires an isolated task',
                         err.E_INVALID_TRANSFORM_MODE)

    def _access(self, record, path, reads, writes):
        declared = _refs(self.resources, record['reads'], path + '/reads')
        targets = _refs(self.slots, record['writes'], path + '/writes')
        stack = list(reads)
        while stack:
            for key in self.dependencies.get(stack.pop(), ()):
                if key not in reads:
                    reads.add(key)
                    stack.append(key)
        _require(reads == declared, path + '/reads', 'inexact read set', err.E_CAPABILITY_UNGRANTED)
        _require(writes == targets, path + '/writes', 'inexact write set', err.E_CAPABILITY_UNGRANTED)

    def _check_semantic_tasks(self, task, path):
        _require('fallback' not in task, path, 'no runtime fallback', err.E_ILLEGAL_ISOLATION_DOWNGRADE)
        _keys(task, path, 'id execution contract_ref projection reads writes limits reducer audit_tags_allowed')
        contract = _name(task['contract_ref'], path + '/contract_ref')
        level = task['execution']
        approval = self.trust.contracts.get(contract) if self.trust is not None else {'execution': level}
        _require(isinstance(approval, Mapping) and level in ('isolated', 'contextual')
                 and approval.get('execution') == level,
                 path + '/execution', 'unauthorized task level', err.E_ILLEGAL_ISOLATION_DOWNGRADE)
        projection = _ref(self.projections, task['projection'], path + '/projection')
        binding = task['reducer']
        if type(binding) is dict:
            _keys(binding, path + '/reducer', 'append_to')
            target = _ref(self.slots, binding['append_to'], path + '/reducer/append_to')
            _require(target['kind'] == 'Journal', path + '/reducer', 'expected append-only journal',
                     err.E_CAPABILITY_UNGRANTED)
            subject = target['id']
        else:
            reducer = _ref(self.transforms, binding, path + '/reducer')
            subject = reducer['selector']
            self._check_reducer(reducer, task, path)
        tags = _refs(self.types, task['audit_tags_allowed'], path + '/audit_tags_allowed')
        _require(tags and all(self.types[k]['kind'] == 'AuditTag' for k in tags), path, 'expected audit tags')
        _limits(task['limits'], path + '/limits', 'max_bytes max_output_tokens', self.limits)
        self._access(task, path, self.dependencies['projection', projection['id']] | {subject}, {subject})

    @staticmethod
    def _check_reducer(reducer, task, path):
        if reducer.get('mode') == 'semantic_reconstruct':
            level = task['execution']
            _require(level == 'isolated', path + '/execution', 'reconstruction requires isolation',
                     err.E_ILLEGAL_ISOLATION_DOWNGRADE)
            _require(task['audit_tags_allowed'] == [reducer['policy']['audit_tag']],
                     path + '/audit_tags_allowed', 'expected only the reconstruction tag',
                     err.E_INVALID_TRANSFORM_MODE)
        else:
            _require(reducer['op'] == 'Merge' or reducer.get('mode') in ('lossy_summary', 'edge_reduction'),
                     path + '/reducer', 'unsupported semantic reducer', err.E_INVALID_TRANSFORM_MODE)

    def _check_rules(self, rule, path):
        _keys(rule, path, 'id trigger guard_ast reads writes effects limits')
        _limits(rule['limits'], path + '/limits', 'max_steps', self.limits)
        reads, writes = set(), set()
        trigger, p = rule['trigger'], path + '/trigger'
        _require(type(trigger) is dict, p, 'expected trigger')
        if trigger.get('kind') == 'explicit':
            _keys(trigger, p, 'kind')
        elif trigger.get('kind') == 'frame':
            _keys(trigger, p, 'kind projection')
            projection = _ref(self.projections, trigger['projection'], p + '/projection')
            reads.update(self.dependencies['projection', projection['id']])
            capture = set(projection['levels'][-1]['fields'])
            capture.update(k for k in projection['levels'][0]['fields'] if self.slots[k]['kind'] == 'FrameText')
        elif trigger.get('kind') == 'transition':
            _keys(trigger, p, 'kind metric from to')
            metric = _ref(self.metrics, trigger['metric'], p + '/metric')
            reads.add(metric['id'])
            names = [row[2] for row in metric.get('states', [])]
            _require(trigger['from'] in names and trigger['to'] in names and trigger['from'] != trigger['to'],
                     p, 'unknown transition', err.E_UNRESOLVED_SYMBOL)
        elif trigger.get('kind') == 'hysteresis':
            _keys(trigger, p, 'kind metric start_above stop_below')
            metric = _ref(self.metrics, trigger['metric'], p + '/metric')
            reads.add(metric['id'])
            _require(metric['kind'] == 'Gauge', p, 'expected gauge guard')
            lo = _int(trigger['stop_below'], p + '/stop_below', metric['min'] + 1)
            hi = _int(trigger['start_above'], p + '/start_above', lo + 1)
            _require(hi < metric['max'], p, 'unreachable hysteresis threshold', err.E_TYPE_MISMATCH)
        else:
            fail(p + '/kind', err.E_INVALID_SCHEMA, 'unsupported trigger')
        guard_reads = set()
        value = self._expr(rule['guard_ast'], path + '/guard_ast', guard_reads)
        _require(value.kind is bool, path + '/guard_ast', 'non-boolean guard', err.E_TYPE_MISMATCH)
        if trigger['kind'] == 'frame':
            _require(guard_reads & self.slots.keys() <= set(projection['levels'][-1]['fields']),
                     path + '/guard_ast', 'guard reads fields absent from frame', err.E_CAPABILITY_UNGRANTED)
        reads.update(guard_reads)
        effects = _array(rule['effects'], path + '/effects')
        cost = len(effects)
        for i, effect in enumerate(effects):
            p = f'{path}/effects/{i}'
            if type(effect) is dict and 'bind' in effect:
                _keys(effect, p, 'bind from_field')
                _require(trigger['kind'] == 'frame', p, 'scalar binding requires a frame')
                source = _ref(self.slots, effect['from_field'], p + '/from_field')
                target = _ref(self.slots, effect['bind'], p + '/bind')
                _require(source['id'] in capture, p + '/from_field',
                         'binding reads field absent from frame', err.E_CAPABILITY_UNGRANTED)
                _require(source['kind'] == target['kind'] and source['kind'] in ('Integer', 'Boolean', 'FrameText'),
                         p, 'expected matching scalar slots', err.E_TYPE_MISMATCH)
                if source['kind'] == 'FrameText':
                    _require(source['max_utf8_bytes'] <= target['max_utf8_bytes'], p,
                             'narrower frame text binding', err.E_TYPE_MISMATCH)
                if source['kind'] == 'Integer':
                    _require('axis' not in source and 'axis' not in target and _unit(source) == _unit(target)
                             and target['min'] <= source['min'] <= source['max'] <= target['max'],
                             p, 'incompatible frame binding', err.E_TYPE_MISMATCH)
                key = target['id']
                _require(key not in self.frame_bindings and key not in writes, p, 'duplicate scalar writer',
                         err.E_AMBIGUOUS_SYMBOL)
                self.frame_bindings[key] = projection['id']
                reads.add(key)
                writes.add(key)
            elif type(effect) is dict and 'append_to' in effect:
                _keys(effect, p, 'append_to fields max_entries')
                _require(trigger['kind'] == 'frame', p, 'journal append requires a frame')
                journal = _ref(self.slots, effect['append_to'], p + '/append_to')
                _require(journal['kind'] == 'Journal', p + '/append_to', 'expected local journal',
                         err.E_TYPE_MISMATCH)
                key = journal['id']
                _require(key not in self.frame_journals and key not in writes, p, 'duplicate journal writer',
                         err.E_AMBIGUOUS_SYMBOL)
                fields = _refs(self.slots, effect['fields'], p + '/fields')
                _require(fields and fields <= capture, p + '/fields',
                         'journal reads fields absent from frame', err.E_CAPABILITY_UNGRANTED)
                maximum = _int(effect['max_entries'], p + '/max_entries', 1)
                cap = (self.limits or {}).get('max_journal_entries', canonical.MAX_NODES)
                _require(type(cap) is int and maximum <= min(cap, canonical.MAX_NODES), p + '/max_entries',
                         'journal limit exceeded', err.E_BUDGET_EXCEEDED)
                self.frame_journals.add(key)
                reads.add(key)
                writes.add(key)
                cost += len(fields)
            elif type(effect) is dict and 'task' in effect:
                _keys(effect, p, 'task')
                task = _ref(self.semantic_tasks, effect['task'], p + '/task')
                _require(trigger['kind'] != 'frame' or trigger['projection'] == task['projection'],
                         p + '/task', 'task bound to a different frame', err.E_CAPABILITY_UNGRANTED)
                _require(writes.isdisjoint(task['writes']), p, 'duplicate writer', err.E_AMBIGUOUS_SYMBOL)
                reads.update(task['reads'])
                writes.update(task['writes'])
            else:
                _keys(effect, p, 'transform')
                transform = _ref(self.transforms, effect['transform'], p + '/transform')
                _require(transform.get('mode') != 'semantic_reconstruct', p + '/transform',
                         'reconstruction requires an isolated task', err.E_INVALID_TRANSFORM_MODE)
                selector = transform['selector']
                _require(selector not in writes, p, 'duplicate writer', err.E_AMBIGUOUS_SYMBOL)
                reads.add(selector)
                writes.add(selector)
        _require(0 < cost <= rule['limits']['max_steps'], path, 'effect count', err.E_BUDGET_EXCEEDED)
        self._access(rule, path, reads, writes)


def _budget(meta, checked, limits):
    """Static reservations and one dispatch (including all frames in one window).

    A batch or repeated tick can cause multiple dispatches; their cumulative
    charge is enforced by the host at execution time.
    """
    totals = {'max_scopes': len(meta['scopes']), 'max_routes': len(meta['routes'])}

    def reserve(record):
        for key, amount in record['limits'].items():
            total = 'max_total_' + key.removeprefix('max_')
            totals[total] = totals.get(total, 0) + amount

    scopes = {s['id']: checked[s['blueprint']] for s in meta['scopes']}
    windows = {}
    for route in meta['routes']:
        reserve(route)
        target = route['target']
        inlet = scopes[target].slots[route['inlet']]
        if 'projection' in inlet:
            by_projection = windows.setdefault(target, {})
            key = inlet['projection']
            by_projection[key] = by_projection.get(key, 0) + 1
    cascade = 1
    for sid, bp in scopes.items():
        for table in (bp.projections, bp.rules, bp.transforms, bp.semantic_tasks):
            for record in table.values():
                reserve(record)
        groups = {}
        transitions = 0
        for rule in bp.rules.values():
            trigger = rule['trigger']
            key = rule['id'] if trigger['kind'] == 'explicit' else canonical.canonical_bytes(trigger)
            steps = 1 + sum(1 + len(e.get('fields', ())) for e in rule['effects'])
            groups[key] = groups.get(key, 0) + steps
            # One simultaneous scalar update can cross each directed transition at most once.
            if trigger['kind'] == 'transition' and not bp.frame_bindings.keys().isdisjoint(rule['reads']):
                transitions += steps
            cascade = max(cascade, 1 + groups[key])
        bound = set(bp.frame_bindings.values())
        if any(a['mode'] != 'proportional_share' for a in bp.arbitrations.values()):
            for projection, count in windows.get(sid, {}).items():
                key = canonical.canonical_bytes(dict(kind='frame', projection=projection))
                extra = transitions if projection in bound else 0
                cascade = max(cascade, 1 + count * (1 + groups.get(key, 0) + extra))
    totals['max_cascade_steps'] = cascade
    for key, value in totals.items():
        cap = limits.get(key, canonical.MAX_INT)
        if key == 'max_cascade_steps':
            cap = limits.get(key, 4096)
            _require(value <= 65536, '/meta_topology', 'dispatch exceeds runtime ceiling', err.E_BUDGET_EXCEEDED)
        _require(type(cap) is int and value <= cap <= canonical.MAX_INT, '/meta_topology',
                 f'instance budget exceeded: {key}', err.E_BUDGET_EXCEEDED)
    return totals


def _structure(doc, trust=None, *, limits=None):
    """Untrusted candidate preflight or full verification. Never grants authority."""
    blueprints = doc['scope_blueprints']
    if trust is not None:
        limits = trust.limits
    _require(limits is None or isinstance(limits, Mapping), '/meta_topology', 'invalid host limits')
    meta = doc['meta_topology']
    if type(meta) is dict and type(meta.get('scopes')) is list:
        _require(len(meta['scopes']) <= 256, '/meta_topology/scopes', 'scope limit', err.E_BUDGET_EXCEEDED)
    _require(type(blueprints) is dict, '/scope_blueprints', 'expected blueprint map')
    checked = {}
    for name in sorted(blueprints):
        path = child('/scope_blueprints', name)
        checked[_name(name, path)] = _Blueprint(blueprints[name], path, trust, limits)
    version = FRAME_JOURNAL_VERSION if any(bp.frame_journals for bp in checked.values()) else VERSION
    if any(bp.frame_bindings for bp in checked.values()):
        version = FRAME_BIND_VERSION
    if any(s['kind'] == 'FrameText' for bp in checked.values() for s in bp.slots.values()):
        version = FRAME_TEXT_VERSION
    _require(doc['ir_version'] == version, '/ir_version', 'IR version does not match frame effects')
    handles = _topology(doc['meta_topology'], checked, trust, limits)
    if 'assembly_cid' in doc['lockfile']:
        for name, bp in checked.items():
            for i, slot in enumerate(bp.slots.values()):
                _require(slot['kind'] != 'Inlet' or 'projection' in slot,
                         f'/scope_blueprints/{name}/slots/{i}', 'missing inlet binding', err.E_CAPABILITY_UNGRANTED)
    totals = _budget(doc['meta_topology'], checked, limits if limits is not None else {})
    return checked, handles, totals


def verify(ir: dict | str | bytes, trust_context: TrustContext) -> dict:
    """Return a checked private JSON snapshot, or raise VerifierError. No runtime imports."""
    if type(ir) is dict:
        ir = canonical.canonical_bytes(ir)
    doc = canonical.loads(ir)
    _keys(doc, '', 'ir_version lockfile meta_topology scope_blueprints ir_digest artifact_digest')
    _require(doc['ir_version'] in (VERSION, FRAME_JOURNAL_VERSION, FRAME_BIND_VERSION, FRAME_TEXT_VERSION),
             '/ir_version', 'unsupported IR version')
    _require(all(isinstance(getattr(trust_context, k, None), Mapping)
                 for k in ('lockfile', 'limits', 'grants', 'contracts'))
             and type(getattr(trust_context, 'scopes', None)) is list,
             '', 'missing or incomplete trust context', err.E_CAPABILITY_UNGRANTED)
    _lock(doc['lockfile'], trust_context)
    checked, handles, _ = _structure(doc, trust_context)
    _require(doc['ir_digest'] == canonical.ir_digest(doc), '/ir_digest', 'plan digest mismatch', err.E_INTEGRITY)
    artifact = canonical.artifact_digest(doc)
    _require(doc['artifact_digest'] == artifact, '/artifact_digest', 'artifact digest mismatch', err.E_INTEGRITY)
    for handle in sorted(handles):
        _require(trust_context.grants.get(handle) == artifact, '/meta_topology/grants',
                 'no current approval for artifact', err.E_CAPABILITY_UNGRANTED)
    for name, bp in checked.items():
        for i, task in enumerate(bp.semantic_tasks.values()):
            approval = trust_context.contracts[task['contract_ref']]
            _require(approval.get('artifact_digest') == artifact,
                     f'/scope_blueprints/{name}/semantic_tasks/{i}/contract_ref',
                     'task not approved for this artifact', err.E_CAPABILITY_UNGRANTED)
    return doc
