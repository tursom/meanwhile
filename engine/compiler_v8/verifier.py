"""Independent, fail-closed verifier for the first lowered v8-draft profile."""

from collections.abc import Mapping
from graphlib import CycleError, TopologicalSorter
import re
from typing import Protocol

from . import canonical, errors as err
from .errors import child, fail


VERSION = 'meanwhile.ir/v8-draft'
TABLES = ('types', 'slots', 'metrics', 'projections', 'arbitrations', 'rules',
          'transforms', 'semantic_tasks')
_NAME = re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,63}')
_CID = re.compile(r'sha256:[0-9a-f]{64}')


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


def _limits(value, path, fields, trust, *, propagation=False):
    if propagation and (type(value) is not dict or any(
            type(value.get(k)) is not int or value[k] <= 0 for k in fields.split())):
        fail(path, err.E_UNBOUNDED_PROPAGATION, 'missing finite propagation limits')
    _keys(value, path, fields)
    for key in fields.split():
        n = _int(value[key], child(path, key), 1)
        limit = trust.limits.get(key)
        _require(type(limit) is int and n <= limit, child(path, key), 'host limit exceeded',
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


def _topology(meta, blueprints, trust):
    path = '/meta_topology'
    _keys(meta, path, 'scopes grants routes')
    scopes = _index(meta['scopes'], path + '/scopes')
    _require(scopes, path + '/scopes', 'missing scope')
    for i, scope in enumerate(scopes.values()):
        p = f'{path}/scopes/{i}'
        _keys(scope, p, 'id gen blueprint')
        _int(scope['gen'], p + '/gen', 1)
        _ref(blueprints, scope['blueprint'], p + '/blueprint')
    _require(meta['scopes'] == trust.scopes, path + '/scopes', 'unbound scope or generation',
             err.E_CAPABILITY_UNGRANTED)
    _require({s['blueprint'] for s in scopes.values()} == blueprints.keys(), path, 'unused blueprint')

    grants = _index(meta['grants'], path + '/grants')
    for i, grant in enumerate(grants.values()):
        p = f'{path}/grants/{i}'
        _keys(grant, p, 'id action holder revision')
        _name(grant['holder'], p + '/holder')
        _int(grant['revision'], p + '/revision', 1)
    used = set()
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
        projection = _ref(blueprints[src['blueprint']].projections, route['projection'], p + '/projection')
        inlet = _ref(blueprints[dst['blueprint']].slots, route['inlet'], p + '/inlet')
        _require(inlet['kind'] == 'Inlet' and inlet['frame'] == projection['output'], p + '/inlet',
                 'incompatible port', err.E_TYPE_MISMATCH)
        if 'projection' in inlet:
            landing = blueprints[dst['blueprint']]
            local = _ref(landing.projections, inlet['projection'], p + '/inlet')
            _require(local['levels'] == projection['levels'] and local['limits'] == projection['limits'],
                     p + '/inlet', 'incompatible sampling profile', err.E_TYPE_MISMATCH)
            for field in projection['levels'][0]['fields']:
                _require(blueprints[src['blueprint']].slots[field] == landing.slots[field],
                         p + '/inlet', 'incompatible field domain', err.E_TYPE_MISMATCH)
        _limits(route['limits'], p + '/limits', 'max_depth max_nodes max_bytes', trust, propagation=True)
        for key, action in (('out_grant', 'PROJECT_OUT'), ('in_grant', 'INGEST')):
            handle = _name(route[key], child(p, key))
            _require(handle not in used and handle in grants and grants[handle]['action'] == action,
                     child(p, key), 'missing, reused or wrong-direction grant', err.E_CAPABILITY_UNGRANTED)
            used.add(handle)
    _require(used == grants.keys(), path + '/grants', 'unbound grant', err.E_CAPABILITY_UNGRANTED)
    return used


class _Blueprint:
    def __init__(self, obj, path, trust):
        self.trust = trust
        self.dependencies = {}
        _keys(obj, path, 'initial ' + ' '.join(TABLES))
        for name in TABLES:
            setattr(self, name, _index(obj[name], child(path, name)))
        _require(not self.slots.keys() & self.metrics.keys(), path, 'overlapping slot and metric ids',
                 err.E_AMBIGUOUS_SYMBOL)
        self.resources = self.slots | self.metrics
        for name in ('types', 'slots', 'metrics', 'projections', 'arbitrations', 'transforms',
                     'semantic_tasks', 'rules'):
            check = getattr(self, '_check_' + name)
            for i, item in enumerate(getattr(self, name).values()):
                check(item, f'{path}/{name}/{i}')
            if name == 'metrics':
                try:
                    TopologicalSorter(self.dependencies).prepare()
                except CycleError:
                    fail(path + '/metrics', err.E_CYCLIC_DEPENDENCY, 'cyclic metric dependencies')
        self._check_transform_links(path + '/transforms')
        self._check_initial(obj['initial'], path + '/initial')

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
        elif kind == 'Integer':
            _keys(slot, path, 'id kind min max')
            lo = _int(slot['min'], path + '/min', -canonical.MAX_INT - 1)
            _int(slot['max'], path + '/max', lo)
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
                     or (slot['kind'] == 'Text' and type(value) is str and 1 <= len(value) <= 4096))
            _require(valid, p + '/value', 'invalid slot initializer', err.E_TYPE_MISMATCH)

    def _expr(self, node, path, reads):
        """Return scalar type and a conservative integer lower bound for divisors and weights."""
        if type(node) is int:
            return int, node
        if type(node) is bool:
            return bool, None
        _require(type(node) is dict, path, 'expected expression')
        if 'field' in node:
            _keys(node, path, 'field')
            slot = _ref(self.slots, node['field'], path + '/field')
            reads.add(slot['id'])
            _require(slot['kind'] in ('Integer', 'Boolean'), path, 'expected scalar', err.E_TYPE_MISMATCH)
            return (int, slot['min']) if slot['kind'] == 'Integer' else (bool, None)
        if 'metric' in node:
            _keys(node, path, 'metric')
            metric = _ref(self.metrics, node['metric'], path + '/metric')
            reads.add(metric['id'])
            # A forward reference may still be awaiting its own schema check.
            if metric.get('kind') == 'Gauge' and type(metric.get('min')) is int:
                return int, metric['min']
            if metric.get('kind') in ('Counter', 'IntegratedCounter'):
                return int, 0
            return int, None
        op = node.get('op')
        if op == 'delta_since':
            _keys(node, path, 'op axis anchor')
            axis = _ref(self.metrics, node['axis'], path + '/axis')
            anchor = _ref(self.slots, node['anchor'], path + '/anchor')
            _require(axis.get('kind') == 'Counter' and anchor['kind'] == 'Integer' and anchor['min'] >= 0,
                     path, 'invalid elapsed axis or anchor', err.E_TYPE_MISMATCH)
            reads.update((axis['id'], anchor['id']))
            return int, 0
        _keys(node, path, 'op args')
        numeric = ('add', 'sub', 'mul', 'div', 'max', 'min', 'clamp', 'floor', 'ceil')
        logical = ('and', 'or', 'not')
        _require(op in numeric + logical + ('lt', 'lte', 'gt', 'gte', 'eq'), path + '/op', 'unknown operation')
        args = _array(node['args'], path + '/args')
        arity = 3 if op == 'clamp' else 1 if op in ('floor', 'ceil', 'not') else 2
        _require(len(args) == arity, path + '/args', 'wrong arity')
        types = [self._expr(a, f'{path}/args/{i}', reads) for i, a in enumerate(args)]
        expected = bool if op in logical else int
        _require(all(t is expected for t, _ in types), path, 'incompatible operands', err.E_TYPE_MISMATCH)
        if op not in numeric:
            return bool, None
        if op == 'clamp':
            _require(type(args[1]) is int and type(args[2]) is int and args[1] <= args[2], path,
                     'invalid clamp range', err.E_TYPE_MISMATCH)
            return int, args[1]
        if op in ('floor', 'ceil'):
            return int, types[0][1]
        left, right = types[0][1], types[1][1]
        if op == 'div':
            _require(right is not None and right > 0, path, 'divisor not proven positive', err.E_TYPE_MISMATCH)
            return int, 0 if left is not None and left >= 0 else None
        if op == 'max':
            return int, max((v for v in (left, right) if v is not None), default=None)
        if left is not None and right is not None:
            if op == 'min':
                return int, min(left, right)
            if op == 'add':
                return int, left + right
            if op == 'sub' and type(args[1]) is int:
                return int, left - right
            if op == 'mul' and min(left, right) >= 0:
                return int, left * right
        return int, None

    def _check_metrics(self, metric, path):
        kind = metric.get('kind')
        if kind == 'Counter':
            _keys(metric, path, 'id kind initial')
            _int(metric['initial'], path + '/initial')
        elif kind == 'Gauge':
            _keys(metric, path, 'id kind min max initial')
            low = _int(metric['min'], path + '/min', -canonical.MAX_INT - 1)
            initial = _int(metric['initial'], path + '/initial', low)
            _int(metric['max'], path + '/max', initial)
        elif kind == 'IntegratedCounter':
            _keys(metric, path, 'id kind axis source weight_ast')
            for key, need in (('axis', 'Counter'), ('source', 'Gauge')):
                m = _ref(self.metrics, metric[key], child(path, key))
                _require(m.get('kind') == need, child(path, key), 'invalid metric kind', err.E_TYPE_MISMATCH)
            reads = set()
            t, low = self._expr(metric['weight_ast'], path + '/weight_ast', reads)
            self.dependencies[metric['id']] = {metric['axis'], metric['source']}
            _require(t is int and low is not None and low >= 0 and reads <= {metric['source']},
                     path, 'expected nonnegative weight of source', err.E_TYPE_MISMATCH)
        else:
            _keys(metric, path, 'id kind target expr_ast states')
            _require(kind == 'Derived', path + '/kind', 'unsupported metric')
            _ref(self.types, metric['target'], path + '/target')
            reads = set()
            t, _ = self._expr(metric['expr_ast'], path + '/expr_ast', reads)
            _require(t is int, path, 'expected numeric metric', err.E_TYPE_MISMATCH)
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

    def _check_projections(self, proj, path):
        _keys(proj, path, 'id input output eligibility_ast levels limits')
        for key in ('input', 'output'):
            t = _ref(self.types, proj[key], child(path, key))
            _require(t['kind'] == 'Frame', path, 'expected frame type', err.E_TYPE_MISMATCH)
        reads = set()
        kind, _ = self._expr(proj['eligibility_ast'], path + '/eligibility_ast', reads)
        _require(kind is bool, path, 'expected boolean eligibility', err.E_TYPE_MISMATCH)
        _limits(proj['limits'], path + '/limits', 'max_hops max_visited_nodes max_bytes',
                self.trust, propagation=True)
        levels = _index(proj['levels'], path + '/levels')
        _require(levels, path + '/levels', 'projection without levels')
        previous = None
        for i, level in enumerate(levels.values()):
            p = f'{path}/levels/{i}'
            _keys(level, p, 'id cost fields')
            cost = _int(level['cost'], p + '/cost', 1)
            fields = _refs(self.slots, level['fields'], p + '/fields')
            _require(all(self.slots[k]['kind'] in ('Integer', 'Boolean') for k in fields), p,
                     'non-projectable slot', err.E_CAPABILITY_UNGRANTED)
            if previous:
                _require(cost < previous[0] and fields <= previous[1], p, 'invalid level order or fields')
            previous = cost, fields
        self.dependencies[('projection', proj['id'])] = reads | set(proj['levels'][0]['fields'])

    def _check_arbitrations(self, arb, path):
        _keys(arb, path, 'id capacity_metric mode score_ast policy tie_breaker')
        capacity = _ref(self.metrics, arb['capacity_metric'], path + '/capacity_metric')
        _require(capacity['kind'] == 'Gauge' and capacity['min'] >= 0, path, 'invalid capacity',
                 err.E_TYPE_MISMATCH)
        _require(arb['tie_breaker'] == 'permitted_features', path, 'invalid tie breaker')
        t, _ = self._expr(arb['score_ast'], path + '/score_ast', set())
        _require(t is int, path, 'non-numeric score', err.E_TYPE_MISMATCH)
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
        _limits(x['limits'], path + '/limits', fields, self.trust)

    def _check_transform_links(self, path):
        # Both lossless modes already require the same fixed codec and digest contract.
        packed = {x['selector'] for x in self.transforms.values() if x.get('mode') == 'lossless_pack'}
        reducers = {task['reducer'] for task in self.semantic_tasks.values() if type(task['reducer']) is str}
        for i, x in enumerate(self.transforms.values()):
            if x.get('mode') == 'verified_decompress':
                _require(x['selector'] in packed, f'{path}/{i}/selector', 'no matching lossless pack',
                         err.E_INVALID_TRANSFORM_MODE)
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
        _require(reads <= declared and writes == targets, path, 'incomplete reads or unauthorized writes',
                 err.E_CAPABILITY_UNGRANTED)

    def _check_semantic_tasks(self, task, path):
        _require('fallback' not in task, path, 'no runtime fallback', err.E_ILLEGAL_ISOLATION_DOWNGRADE)
        _keys(task, path, 'id execution contract_ref projection reads writes limits reducer audit_tags_allowed')
        contract = _name(task['contract_ref'], path + '/contract_ref')
        level = task['execution']
        approval = self.trust.contracts.get(contract)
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
        _limits(task['limits'], path + '/limits', 'max_bytes max_output_tokens', self.trust)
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
        _limits(rule['limits'], path + '/limits', 'max_steps', self.trust)
        reads, writes = set(), set()
        trigger, p = rule['trigger'], path + '/trigger'
        _require(type(trigger) is dict, p, 'expected trigger')
        if trigger.get('kind') == 'explicit':
            _keys(trigger, p, 'kind')
        elif trigger.get('kind') == 'frame':
            _keys(trigger, p, 'kind projection')
            projection = _ref(self.projections, trigger['projection'], p + '/projection')
            reads.update(self.dependencies['projection', projection['id']])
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
        kind, _ = self._expr(rule['guard_ast'], path + '/guard_ast', reads)
        _require(kind is bool, path, 'non-boolean guard', err.E_TYPE_MISMATCH)
        effects = _array(rule['effects'], path + '/effects')
        _require(0 < len(effects) <= rule['limits']['max_steps'], path, 'effect count', err.E_BUDGET_EXCEEDED)
        for i, effect in enumerate(effects):
            p = f'{path}/effects/{i}'
            if type(effect) is dict and 'task' in effect:
                _keys(effect, p, 'task')
                task = _ref(self.semantic_tasks, effect['task'], p + '/task')
                reads.update(task['reads'])
                writes.update(task['writes'])
            else:
                _keys(effect, p, 'transform')
                transform = _ref(self.transforms, effect['transform'], p + '/transform')
                _require(transform.get('mode') != 'semantic_reconstruct', p + '/transform',
                         'reconstruction requires an isolated task', err.E_INVALID_TRANSFORM_MODE)
                selector = transform['selector']
                reads.add(selector)
                writes.add(selector)
        self._access(rule, path, reads, writes)


def verify(ir: dict | str | bytes, trust_context: TrustContext) -> dict:
    """Return a checked private JSON snapshot, or raise VerifierError. No runtime imports."""
    if type(ir) is dict:
        ir = canonical.canonical_bytes(ir)
    doc = canonical.loads(ir)
    _keys(doc, '', 'ir_version lockfile meta_topology scope_blueprints ir_digest artifact_digest')
    _require(doc['ir_version'] == VERSION, '/ir_version', 'unsupported IR version')
    _require(all(isinstance(getattr(trust_context, k, None), Mapping)
                 for k in ('lockfile', 'limits', 'grants', 'contracts'))
             and type(getattr(trust_context, 'scopes', None)) is list,
             '', 'missing or incomplete trust context', err.E_CAPABILITY_UNGRANTED)
    _lock(doc['lockfile'], trust_context)
    blueprints = doc['scope_blueprints']
    _require(type(blueprints) is dict, '/scope_blueprints', 'expected blueprint map')
    checked = {}
    for name in sorted(blueprints):
        path = child('/scope_blueprints', name)
        checked[_name(name, path)] = _Blueprint(blueprints[name], path, trust_context)
    handles = _topology(doc['meta_topology'], checked, trust_context)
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
