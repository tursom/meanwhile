"""Atomic rewrites of one authorized, closed v8 content selection.

The host supplies the graph, the current scope binding, and *trusted* limits.
Never merge command parameters into limits. A seed is a full graph, not a
command: rewrite(seed, [], ...) checks it before installation. All selectors
are resolved lists of {id, gen}; no search, object handles or implicit reads
outside this selection. Attributes are opaque scalars, not references.

Required limits: max_nodes, max_bytes. Optional: max_edges, max_operations,
max_steps, max_unpacked_bytes, type_version, allowed_ops, node_types, edge_types,
counters (local Counter slot -> current tick), conservation (nonnegative tick
fields), results (host-accepted reconstructions). A supplied type table is
closed. Keep these bindings fixed for a type_version. Returning a graph is not
publication: authority, selection closure and revision CAS belong to the host.
"""

from collections import Counter, defaultdict, deque
from fractions import Fraction
from itertools import combinations

from compiler_v8 import canonical
from . import transforms
from .transforms import _local, _ref, _require, _scalars, _uint


def _record(row, required='', optional=''):
    keys = set(required.split())
    _require(type(row) is dict and keys <= row.keys() <= keys.union(optional.split()),
             'invalid record shape')


def _list(values, *, empty=False):
    _require(type(values) is list and (empty or values), 'invalid selection')
    return values


def _names(values):
    names = {_local(v) for v in _list(values, empty=True)}
    _require(len(names) == len(values), 'duplicate field')
    return names


def _attrs(values):
    _scalars(values)
    for key in values:
        _local(key)
    _require(not {'id', 'gen'} <= values.keys() and not values.keys() & (
        transforms._SCOPE_KEYS | {'ref', 'local_id', 'local_gen', 'audit', 'origin', 'frame',
                                  'reconstructed'}), 'reserved field')


def _binding(row):
    return dict(id=row['id'], gen=row['gen'])


def _intersection(a, b):
    _require(a['metric'] == b['metric'], 'incomparable counters')
    start = max(a['start'], b['start'])
    end = min((n for n in (a['end'], b['end']) if n is not None), default=None)
    if end is None or start <= end:
        return dict(metric=a['metric'], start=start, end=end)


def _resolve(rows, ref):
    key, gen = _ref(ref)
    _require(key in rows and rows[key]['gen'] == gen, 'unavailable local reference')
    return rows[key]


def _select(rows, refs):
    selected = [_resolve(rows, ref) for ref in _list(refs)]
    _require(len({r['id'] for r in selected}) == len(selected), 'duplicate selection')
    return selected


def _json_copy(value, limit):
    # JSON round-trip also breaks Python aliases between rows and operation inputs.
    data = canonical.canonical_bytes(value)
    _require(len(data) <= limit, 'byte limit')
    return canonical.loads(data)


def _check_policy(limits):
    _record(limits, 'max_nodes max_bytes', 'max_edges max_operations max_steps max_unpacked_bytes '
            'type_version allowed_ops node_types edge_types counters conservation results')
    for name in ('max_nodes', 'max_bytes', 'max_edges', 'max_operations', 'max_steps',
                 'max_unpacked_bytes', 'type_version'):
        if name in limits:
            _uint(limits[name], 1)
    for name in ('node_types', 'edge_types', 'counters', 'results'):
        table = limits.get(name, {})
        _require(type(table) is dict, 'invalid binding table')
        for key in table:
            _local(key)
    for tick in limits.get('counters', {}).values():
        _uint(tick)
    for spec in limits.get('node_types', {}).values():
        _record(spec, optional='minimum')
        _names(spec.get('minimum', []))
    for spec in limits.get('edge_types', {}).values():
        _record(spec, optional='source target min_out max_out min_in max_in allow_self history '
                'referential_integrity lifecycle_protection propagation copy_meta on_overlap')
        for side, direction in (('source', 'out'), ('target', 'in')):
            if side in spec:
                name = _local(spec[side])
                _require('node_types' not in limits or name in limits['node_types'], 'unknown endpoint type')
            _require(_uint(spec.get('min_' + direction, 0)) <=
                     _uint(spec.get('max_' + direction, canonical.MAX_INT)), 'invalid cardinality')
        for key in ('allow_self', 'history'):
            _require(type(spec.get(key, False)) is bool, 'expected flag')
        _names(spec.get('copy_meta', []))
        _require(spec.get('referential_integrity', 'strict') in ('strict', 'detach', 'tombstone'),
                 'invalid integrity policy')
        protection = spec.get('lifecycle_protection', 'none')
        _require(protection in ('none', 'keep_alive', 'keep_dormant'), 'invalid protection')
        if protection == 'keep_dormant':
            target = limits.get('node_types', {}).get(spec.get('target'), {})
            _require('minimum' in target, 'missing minimum representation')
        if 'on_overlap' in spec:
            _require(spec['on_overlap'] in ('reject', 'emit_conflict'), 'invalid exclusivity policy')
        if 'propagation' in spec:
            p = spec['propagation']
            _record(p, 'enabled weight precision bidirectional')
            _require(type(p['enabled']) is type(p['bidirectional']) is bool and
                     _uint(p['weight']) <= _uint(p['precision'], 1), 'invalid fixed-point propagation')


class _Graph:
    def __init__(self, graph, scope, limits):
        canonical.canonical_bytes(limits)
        _check_policy(limits)
        self.limits = limits
        self.remaining = min(limits.get('max_steps', 65536), 1 << 20)
        self.allowed = _names(limits.get('allowed_ops', list(_OPS)))
        _require(self.allowed <= _OPS.keys(), 'unknown operation grant')
        self.managed = _names(limits.get('conservation', []))
        self.counters = limits.get('counters', {})
        self.rules = limits.get('edge_types', {})
        self.g = g = _json_copy(graph, limits['max_bytes'])
        _record(g, 'scope type_version nodes edges anchors dedup boundary', 'generations conflicts')
        _require(_ref(scope) == _ref(g['scope']) and g['boundary'] == [], 'unavailable selection')
        _require(_uint(g['type_version'], 1) == limits.get('type_version', g['type_version']),
                 'wrong type version')
        _attrs(g['anchors'])
        _attrs(g['dedup'])
        # A live row is its own high-water mark. Only retired IDs need extra space.
        self.retired = g.get('generations', dict(nodes={}, edges={}))
        _record(self.retired, 'nodes edges')
        self.nodes = self._index('nodes')
        self.edges = self._index('edges')
        self.frozen = {}
        self.reserved = dict(nodes=set(), edges=set())
        self.unpack_left = min(limits.get('max_unpacked_bytes', 0), canonical.MAX_BYTES)
        for node in self.nodes.values():
            if 'packed' in node:
                self._restore_index(node)
        claimed = g.get('conflicts', [])
        self.validate()
        _require('conflicts' not in graph or canonical.canonical_bytes(claimed) ==
                 canonical.canonical_bytes(g.get('conflicts', [])), 'invalid conflict index')
        self.baseline = self._balances()

    def charge(self, steps=1):
        self.remaining -= steps
        _require(self.remaining >= 0, 'rewrite step limit')

    def _index(self, kind):
        rows = _list(self.g[kind], empty=True)
        past = self.retired[kind]
        _require(type(past) is dict, 'invalid generation map')
        for key, gen in past.items():
            _local(key)
            _uint(gen, 1)
        index = {}
        for row in rows:
            _require(type(row) is dict, 'invalid row')
            key = _local(row.get('id'))
            _require(key not in index and key not in past, 'duplicate identity')
            index[key] = row
        return index

    def _balances(self):
        totals = Counter()
        for kind in ('nodes', 'edges'):
            for row in self.g[kind]:
                for field in row['attrs'].keys() & self.managed:
                    key = kind, field
                    totals[key] = _uint(totals[key] + _uint(row['attrs'][field]))
        return totals

    def _check_row(self, row, kind, *, new=False):
        if kind == 'nodes':
            _record(row, 'id gen type attrs', '' if new else 'dormant superseded_at packed positions reconstructed')
            _require(('packed' in row) == ('positions' in row), 'incomplete packed shell')
        else:
            _record(row, 'id gen type attrs source target', 'valid_span' if new else
                    'valid_span tombstone reconstructed')
        _ref(_binding(row))
        name = _local(row['type'])
        table = kind[:-1] + '_types'
        _require(table not in self.limits or name in self.limits[table], 'unavailable type')
        _attrs(row['attrs'])
        for flag in ('dormant', 'tombstone', 'reconstructed'):
            _require(row.get(flag, True) is True, 'invalid flag')

    def _span(self, span):
        _record(span, 'metric start end')
        _require(_local(span['metric']) in self.counters, 'unbound Counter')
        start = _uint(span['start'])
        _require(span['end'] is None or start <= _uint(span['end']), 'inverted span')
        return self.counters[span['metric']]

    def active(self, edge):
        if edge.get('tombstone'):
            return False
        span = edge.get('valid_span')
        if span is None:
            return True
        now = self.counters[span['metric']]
        return span['start'] <= now and (span['end'] is None or now <= span['end'])

    def _validate_edge(self, edge):
        self._check_row(edge, 'edges')
        spec = self.rules.get(edge['type'], {})
        if 'valid_span' in edge:
            self._span(edge['valid_span'])
        _require('on_overlap' not in spec or 'valid_span' in edge, 'missing assertion interval')
        for side in ('source', 'target'):
            if side == 'target' and edge.get('tombstone'):
                key, gen = _ref(edge[side])
                live = self.nodes.get(key)
                last = live['gen'] - 1 if live else self.retired['nodes'].get(key, 0)
                _require(spec.get('referential_integrity') == 'tombstone' and gen <= last and
                         not any(edge['attrs'][k] for k in edge['attrs'].keys() & self.managed),
                         'invalid tombstone')
                continue
            node = _resolve(self.nodes, edge[side])
            _require(side not in spec or node['type'] == spec[side], 'wrong endpoint type')
            if side == 'target' and spec.get('lifecycle_protection') == 'keep_dormant':
                self._minimum(node)
        _require(spec.get('allow_self', True) or edge['source'] != edge['target'], 'self edge')

    def validate(self):
        self.charge(1 + len(self.nodes) + len(self.edges))
        _require(len(self.nodes) + len(self.reserved['nodes']) - len(self.frozen) <= self.limits['max_nodes']
                 and len(self.edges) + len(self.reserved['edges']) <=
                 self.limits.get('max_edges', canonical.MAX_NODES), 'graph limit')
        for row in self.nodes.values():
            self._check_row(row, 'nodes')
            if 'superseded_at' in row:
                self._span(row['superseded_at'])
            if row.get('dormant'):
                minimum = self._minimum(row)
                _require(row['attrs'].keys() == minimum, 'invalid dormant state')
        counts = Counter()
        groups = defaultdict(list)
        for edge in self.edges.values():
            self._validate_edge(edge)
            _require(not any(edge[s]['id'] in self.frozen for s in ('source', 'target')),
                     'external dependency on packed detail')
            name = edge['type']
            if self.active(edge):
                counts[name, 'out', edge['source']['id']] += 1
                counts[name, 'in', edge['target']['id']] += 1
            if not edge.get('tombstone') and 'on_overlap' in self.rules.get(name, {}):
                groups[name, edge['source']['id']].append(edge)
        for name, spec in self.rules.items():
            for direction, side in (('out', 'source'), ('in', 'target')):
                low, high = spec.get('min_' + direction, 0), spec.get('max_' + direction, canonical.MAX_INT)
                if not low and high == canonical.MAX_INT:
                    continue
                self.charge(len(self.nodes))
                for key, row in self.nodes.items():
                    if side not in spec or spec[side] == row['type']:
                        _require(low <= counts[name, direction, key] <= high, 'cardinality violation')
        self._conflicts(groups)
        self.g.update(nodes=list(self.nodes.values()), edges=list(self.edges.values()))
        if any(self.retired.values()):
            self.g['generations'] = self.retired
        _attrs(self.g['dedup'])
        _require(len(canonical.canonical_bytes(self.g)) <= self.limits['max_bytes'], 'graph byte limit')

    def _conflicts(self, groups):
        result = []
        remaining = min(self.limits['max_bytes'], canonical.MAX_BYTES)
        for key in sorted(groups):
            for a, b in combinations(sorted(groups[key], key=lambda e: e['id']), 2):
                self.charge()
                if a['target'] == b['target']:
                    continue
                span = _intersection(a['valid_span'], b['valid_span'])
                if span:
                    _require(self.rules[key[0]]['on_overlap'] == 'emit_conflict', 'exclusive overlap')
                    item = dict(pair=[_binding(a), _binding(b)], valid_span=span)
                    remaining -= len(canonical.canonical_bytes(item))
                    _require(remaining >= 0, 'conflict byte limit')
                    result.append(item)
        if result or 'conflicts' in self.g:
            self.g['conflicts'] = result

    def add(self, kind, row):
        self._check_row(row, kind, new=True)
        rows = self.nodes if kind == 'nodes' else self.edges
        key = row['id']
        _require(key not in rows and key not in self.reserved[kind] and
                 row['gen'] == self.retired[kind].get(key, 0) + 1,
                 'unavailable new generation')
        self.retired[kind].pop(key, None)
        rows[key] = row
        return row

    def remove(self, kind, key):
        _require(key not in self.reserved[kind], 'reserved identity')
        rows = self.nodes if kind == 'nodes' else self.edges
        self.retired[kind][key] = rows.pop(key)['gen']

    def assertion(self, op):
        transition = op['op'] == 'transition'
        _record(op, 'op edge previous' if transition else 'op edge')
        edge = op['edge']
        self._check_row(edge, 'edges', new=True)
        self._validate_edge(edge)
        span = edge.get('valid_span')
        now = self._span(span)
        if transition:
            old = _resolve(self.edges, op['previous'])
            before = old.get('valid_span')
            _require(before and before['end'] is None and self.active(old) and
                     old['type'] == edge['type'] and old['source'] == edge['source'] and
                     before['metric'] == span['metric'] and before['start'] < span['start'] <= now,
                     'invalid transition')
            before['end'] = span['start'] - 1
            for other in self.edges.values():
                if (other is not old and not other.get('tombstone') and other['type'] == edge['type']
                        and other['source'] == edge['source']):
                    _require('valid_span' in other and not _intersection(other['valid_span'], span),
                             'concurrent assertion')
        elif edge['id'] in self.edges:
            _require(canonical.canonical_bytes(self.edges[edge['id']]) == canonical.canonical_bytes(edge),
                     'conflicting replay')
            return
        self.add('edges', edge)

    def _minimum(self, node):
        spec = self.limits.get('node_types', {}).get(node['type'], {})
        _require('minimum' in spec, 'missing minimum state')
        fields = set(spec['minimum'])
        _require(fields <= node['attrs'].keys(), 'incomplete minimum state')
        return fields

    def _protection(self, candidates, *, balances=True):
        # Candidates are not roots. A surviving edge carries its own protection,
        # never the signal direction or weight, even on a bidirectional link.
        paths = defaultdict(list)
        live = {key: 2 for key in self.nodes.keys() - candidates}
        for edge in self.edges.values():
            if balances and any(edge['attrs'][k] for k in edge['attrs'].keys() & self.managed):
                live.update((edge[s]['id'], 2) for s in ('source', 'target'))
            if not self.active(edge):
                continue
            spec = self.rules.get(edge['type'], {})
            source, target = edge['source']['id'], edge['target']['id']
            level = spec.get('lifecycle_protection', 'none')
            if level != 'none' or spec.get('min_out'):
                paths[source].append((target, 2 if level != 'keep_dormant' else 1))
            if spec.get('min_in'):
                paths[target].append((source, 2))
        for key in candidates:
            attrs = self.nodes[key]['attrs']
            if balances and any(attrs[k] for k in attrs.keys() & self.managed):
                live[key] = 2
        todo = deque(live)
        while todo:
            for key, level in paths[todo.popleft()]:
                if level > live.get(key, 0):
                    if key not in live:
                        todo.append(key)
                    live[key] = level
        return live

    def destroy(self, op):
        _record(op, 'op nodes')
        dead = {r['id'] for r in _select(self.nodes, op['nodes'])}
        _require(not dead.intersection(self.frozen), 'encoded input')
        if op['op'] == 'GC':
            live = self._protection(dead)
            for key in dead.intersection(live):
                if live[key] == 1:
                    node = self.nodes[key]
                    node.update(dormant=True, attrs={k: node['attrs'][k] for k in self._minimum(node)})
            dead.difference_update(live)
        for edge in list(self.edges.values()):
            if edge['source']['id'] in dead:
                self.remove('edges', edge['id'])
            elif not edge.get('tombstone') and edge['target']['id'] in dead:
                spec = self.rules.get(edge['type'], {})
                if spec.get('referential_integrity') == 'tombstone':
                    edge['tombstone'] = True
                else:
                    self.remove('edges', edge['id'])
        for key in dead:
            self.remove('nodes', key)

    def _move(self, edge, changes):
        spec = self.rules.get(edge['type'], {})
        _require(changes and not spec.get('history') and 'valid_span' not in edge and
                 not edge.get('tombstone'), 'cannot migrate historical or inactive relationship')
        edge.update(changes, gen=_uint(edge['gen'] + 1))

    def redirect(self, op):
        _record(op, 'op edges endpoint old_endpoint new_endpoint copy_meta')
        side = op['endpoint']
        _require(side in ('source', 'target'), 'invalid endpoint')
        old = _resolve(self.nodes, op['old_endpoint'])
        new = _resolve(self.nodes, op['new_endpoint'])
        _require(old is not new, 'unchanged endpoint')
        fields = _names(op['copy_meta'])
        for edge in _select(self.edges, op['edges']):
            spec = self.rules.get(edge['type'], {})
            _require(edge[side] == op['old_endpoint'] and fields <= edge['attrs'].keys() and
                     fields <= set(spec.get('copy_meta', [])), 'wrong endpoint or forbidden metadata')
            self._move(edge, {side: _binding(new)})
            edge['attrs'] = {k: edge['attrs'][k] for k in fields}

    def split(self, op):
        """Parts contain already matched field names and edge refs, not executable predicates."""
        _record(op, 'op node parts history_mode unmatched multiple')
        parent = _resolve(self.nodes, op['node'])
        keep = op['history_mode'] == 'retain'
        _require((keep or op['history_mode'] == 'replace') and op['multiple'] == 'reject' and
                 (op['unmatched'] == 'reject' or keep and op['unmatched'] == 'retain'),
                 'invalid partition policy')
        _require('packed' not in parent and len(_list(op['parts'])) >= 2, 'invalid split')
        attrs = parent['attrs']
        amounts = attrs.keys() & self.managed
        remaining = {e['id'] for e in self.edges.values() if op['node'] in (e['source'], e['target'])}
        fields = attrs.keys() - amounts
        for part in op['parts']:
            _record(part, 'id gen type fields edges', 'amounts')
            matched = _names(part['fields'])
            allocation = part.get('amounts', {})
            _require(matched <= fields and type(allocation) is dict and allocation.keys() == amounts,
                     'ambiguous partition or missing allocation')
            fields -= matched
            values = {k: attrs[k] for k in matched} | allocation
            node = self.add('nodes', dict(_binding(part), type=part['type'], attrs=values))
            for ref in _list(part['edges'], empty=True):
                edge = _resolve(self.edges, ref)
                _require(edge['id'] in remaining, 'ambiguous edge partition')
                remaining.remove(edge['id'])
                self._move(edge, {s: _binding(node) for s in ('source', 'target') if edge[s] == op['node']})
        _require(op['unmatched'] == 'retain' or not (fields or remaining), 'unmatched partition')
        if keep:
            attrs.update(dict.fromkeys(amounts, 0))
        else:
            self.remove('nodes', parent['id'])

    def _migrate(self, removed, target, collision, *, collapse=False):
        _require(collision in ('reject', 'parallel'), 'invalid collision policy')
        seen = set()
        changed = set()
        for edge in list(self.edges.values()):
            if edge.get('tombstone'):
                _require(edge['source']['id'] not in removed, 'cannot migrate tombstone')
                continue
            sides = [s for s in ('source', 'target') if edge[s]['id'] in removed]
            if collapse and len(sides) == 2:
                self.remove('edges', edge['id'])
                continue
            if sides:
                _require(target is not None, 'unresolved external relation')
                self._move(edge, {s: _binding(target) for s in sides})
            key = edge['type'], edge['source']['id'], edge['target']['id']
            if collision == 'reject':
                _require(key not in changed and not (sides and key in seen), 'edge collision')
            seen.add(key)
            if sides:
                changed.add(key)
        for key in removed:
            self.remove('nodes', key)

    def merge(self, op):
        _record(op, 'op nodes policy', 'target links')
        rows = _select(self.nodes, op['nodes'])
        policy = op['policy']
        _record(policy, 'mode', 'fields collision edge_type')
        mode = policy['mode']
        _require(mode in ('destructive_coalesce', 'history_preserving_supersede',
                          'alias_equivalence', 'coexist_conflict'), 'unknown merge policy')
        keys = {n['id'] for n in rows}
        _require(not any('packed' in r for r in rows), 'encoded input')
        target = None
        if mode != 'coexist_conflict':
            ref = op.get('target')
            _require(type(ref) is dict, 'missing merge target')
            if 'type' in ref:
                _require(mode != 'alias_equivalence', 'alias requires existing target')
                target = self.add('nodes', ref)
                if mode == 'destructive_coalesce':
                    _require(not target['attrs'], 'expected empty reduction target')
            else:
                target = _resolve(self.nodes, ref)
                _require(target['id'] in keys, 'unselected merge target')
            keys.discard(target['id'])
        else:
            _require('target' not in op, 'conflict cannot unify')
        if mode == 'destructive_coalesce':
            _record(policy, 'mode fields collision')
            _require('links' not in op, 'unexpected merge links')
            target['attrs'] = _reduce_fields(rows, policy['fields'], self.managed, self.charge)
            self._migrate(keys, target, policy['collision'])
            return
        _record(policy, 'mode edge_type')
        edge_type = _local(policy['edge_type'])
        existing = {frozenset((e['source']['id'], e['target']['id'])) for e in self.edges.values()
                    if e['type'] == edge_type and self.active(e)}
        for edge in _list(op.get('links')):
            self._check_row(edge, 'edges', new=True)
            self._validate_edge(edge)
            a, b = edge['source']['id'], edge['target']['id']
            pair = frozenset((a, b))
            _require(a in keys and a != b and edge['type'] == edge_type and pair not in existing,
                     'invalid or duplicate link')
            existing.add(pair)
            if mode == 'coexist_conflict':
                _require(b in keys, 'unselected conflict endpoint')
            else:
                _require(b == target['id'], 'wrong merge endpoint')
                keys.remove(a)
            if mode == 'history_preserving_supersede':
                span = edge.get('valid_span')
                _require(span and span['start'] == self._span(span) and span['end'] is None and
                         'superseded_at' not in self.nodes[a], 'invalid supersession time')
                self.nodes[a]['superseded_at'] = span.copy()
            self.add('edges', edge)
        _require(mode == 'coexist_conflict' or not keys, 'incomplete links')

    def collapse(self, op):
        _record(op, 'op mode nodes', 'summary gc_policy key stub')
        selected = _select(self.nodes, op['nodes'])
        keys = {n['id'] for n in selected}
        _require(not keys.intersection(self.frozen), 'encoded input')
        if op['mode'] == 'lossless_pack':
            _record(op, 'op mode nodes stub')
            self._pack(keys, _resolve(self.nodes, op['stub']))
            return
        _record(op, 'op mode nodes summary gc_policy key')
        _require(op['mode'] in ('lossy_summary', 'edge_reduction') and
                 op['gc_policy'] in ('reject', 'redirect'), 'unknown reduction')
        key = _local(op['key'])
        _require(key not in self.g['dedup'], 'duplicate contribution')
        summary = op['summary']
        as_edge = op['mode'] == 'edge_reduction'
        self.add('edges' if as_edge else 'nodes', summary)
        if as_edge:
            _require(op['gc_policy'] == 'reject', 'cannot redirect to an edge')
            self._validate_edge(summary)
            _require(all(summary[s]['id'] not in keys for s in ('source', 'target')), 'dangling summary')
        # External protection is evaluated before any migration. Internal cycles
        # alone are not roots. A managed balance must move into the summary.
        live = self._protection(keys, balances=False)
        _require(not keys.intersection(live), 'protected detail')
        target = summary if op['gc_policy'] == 'redirect' else None
        self._migrate(keys, target, 'reject', collapse=True)
        self.g['dedup'][key] = True

    def _codec(self, stub, op):
        limits = {k: self.limits[k] for k in ('max_nodes', 'max_bytes')}
        limits['max_unpacked_bytes'] = _uint(self.unpack_left, 1)
        return dict(id=stub['id'], selector=stub['id'], op=op, policy=transforms._POLICY,
                    mode='lossless_pack' if op == 'Collapse' else 'verified_decompress',
                    conservation=[], limits=limits)

    def _pack(self, keys, stub):
        _require(stub['id'] in keys, 'unselected stub')
        details = [r for r in self.nodes.values() if r['id'] in keys]
        edges = []
        for edge in self.edges.values():
            if any(edge[s]['id'] in keys for s in ('source', 'target')):
                _require(all(edge[s]['id'] in keys for s in ('source', 'target')),
                         'unresolved pack boundary')
                edges.append(edge)
        # Scope-wide anchors and dedup stay in the content root, not in the codec.
        graph = dict(scope=self.g['scope'], type_version=self.g['type_version'],
                     nodes=details, edges=edges, anchors={}, dedup={}, boundary=[])
        self._freezable(graph)
        packed = transforms.apply(self._codec(stub, 'Collapse'), {'graph': graph}, scope=self.g['scope'])
        self.unpack_left -= len(canonical.canonical_bytes(graph))
        if 'blob' not in packed:
            return
        positions = {}
        for kind, index in (('nodes', self.nodes), ('edges', self.edges)):
            ids = {row['id'] for row in graph[kind]}
            positions[kind] = [i for i, key in enumerate(index) if key in ids]
        shell = dict(_binding(stub), type=stub['type'], attrs={}, packed=packed['blob'], positions=positions)
        if len(canonical.canonical_bytes([shell])) >= len(canonical.canonical_bytes(details + edges)):
            return
        for kind, index in (('nodes', self.nodes), ('edges', self.edges)):
            for row in graph[kind]:
                del index[row['id']]
                self.reserved[kind].add(row['id'])
        self.nodes[shell['id']] = shell
        self.frozen[shell['id']] = graph

    def _freezable(self, graph):
        for row in graph['nodes'] + graph['edges']:
            _require(not self.managed.intersection(row['attrs']), 'managed pack')
        for edge in graph['edges']:
            spec = self.rules.get(edge['type'], {})
            _require(spec.get('lifecycle_protection', 'none') == 'none', 'protected pack')

    def _restore_index(self, shell):
        _record(shell, 'id gen type attrs packed positions')
        _record(shell['positions'], 'nodes edges')
        _require(shell['attrs'] == {}, 'modified packed stub')
        graph = transforms.apply(self._codec(shell, 'Expand'), {'blob': shell['packed']},
                                 scope=self.g['scope'])['graph']
        self.unpack_left -= shell['packed']['unpacked_bytes']
        _require(graph['type_version'] == self.g['type_version'] and not graph['anchors'] and
                 not graph['dedup'], 'wrong packed binding')
        self.charge(len(graph['nodes']) + len(graph['edges']))
        self._freezable(graph)
        # The codec proves shape and closure, not the current type bindings.
        # Its frozen profile cannot contain another packed shell.
        _Graph(graph, self.g['scope'], self.limits)
        for kind, index in (('nodes', self.nodes), ('edges', self.edges)):
            places = _list(shell['positions'][kind], empty=True)
            _require(len(places) == len(graph[kind]) and places == sorted({_uint(i) for i in places}),
                     'invalid packed order')
            keys = {row['id'] for row in graph[kind]}
            _require(keys.intersection(index) == ({shell['id']} if kind == 'nodes' else set()) and
                     not keys.intersection(self.reserved[kind]) and not keys.intersection(self.retired[kind]),
                     'packed identity collision')
            self.reserved[kind].update(keys)
        original = next(r for r in graph['nodes'] if r['id'] == shell['id'])
        _require(original['gen'] == shell['gen'] and original['type'] == shell['type'], 'wrong stub')
        self.frozen[shell['id']] = graph

    def expand(self, op):
        _record(op, 'op mode stub', 'result')
        stub = _resolve(self.nodes, op['stub'])
        if op['mode'] == 'verified_decompress':
            _record(op, 'op mode stub')
            _require(stub['id'] in self.frozen, 'no retained encoding')
            graph = self.frozen.pop(stub['id'])
            del self.nodes[stub['id']]
            for kind, index in (('nodes', self.nodes), ('edges', self.edges)):
                # Retain array order on a round trip, even for a noncontiguous
                # selection. Unrelated deletions can shorten the live tail.
                live = iter(index.items())
                restored = {}
                for pos, row in zip(stub['positions'][kind], graph[kind]):
                    while len(restored) < pos and (entry := next(live, None)) is not None:
                        restored[entry[0]] = entry[1]
                    self.reserved[kind].remove(row['id'])
                    restored[row['id']] = row
                restored.update(live)
                index.clear()
                index.update(restored)
            return
        _record(op, 'op mode stub result')
        _require(op['mode'] == 'semantic_reconstruct' and 'packed' not in stub, 'unknown expansion')
        accepted = self.limits.get('results', {}).get(_local(op['result']))
        _record(accepted, 'scope type_version stub context nodes edges')
        _require(_ref(accepted['scope']) == _ref(self.g['scope']) and
                 _uint(accepted['type_version'], 1) == self.g['type_version'] and
                 _ref(accepted['stub']) == _ref(op['stub']), 'wrong reconstruction binding')
        result = _json_copy(accepted, self.limits['max_bytes'])
        visible = {stub['id']}
        for edge in self.edges.values():
            if self.active(edge) and op['stub'] in (edge['source'], edge['target']):
                visible.update((edge['source']['id'], edge['target']['id']))
        context = _select(self.nodes, result['context'])
        allowed = {row['id'] for row in context}
        _require(stub['id'] in allowed <= visible, 'unavailable context')
        for node in _list(result['nodes']):
            self.add('nodes', node)['reconstructed'] = True
            allowed.add(node['id'])
        for edge in _list(result['edges'], empty=True):
            self.add('edges', edge)['reconstructed'] = True
            self._validate_edge(edge)
            _require(all(edge[s]['id'] in allowed for s in ('source', 'target')), 'unavailable endpoint')
            if 'valid_span' in edge:
                span = edge['valid_span']
                _require(span['start'] == self._span(span), 'backdated reconstruction')


def _reduce_fields(rows, fields, managed, charge):
    names = {k for row in rows for k in row['attrs']}
    _require(type(fields) is dict and fields.keys() == names, 'incomplete field policy')
    charge(len(rows) * len(names))
    result = {}
    for name, rule in fields.items():
        values = [r['attrs'][name] for r in rows if name in r['attrs']]
        if rule == 'equal':
            _require(name not in managed and all(type(v) is type(values[0]) and v == values[0]
                                                  for v in values), 'field conflict')
            result[name] = values[0]
            continue
        _record(rule, 'op unit rounding zero_weight', 'weight')
        _local(rule['unit'])
        _require(all(type(v) is int for v in values) and len(values) == len(rows), 'incomplete quantity')
        if rule['op'] == 'sum':
            _require('weight' not in rule and rule['rounding'] == 'exact' and
                     rule['zero_weight'] == 'reject', 'invalid sum policy')
            result[name] = sum(values)
        else:
            _require(name not in managed and rule['op'] == 'weighted_avg' and
                     rule['rounding'] in ('floor', 'half_even') and rule['zero_weight'] in ('reject', 'zero'),
                     'invalid average policy')
            weight = _local(rule.get('weight'))
            weights = [_uint(r['attrs'].get(weight)) for r in rows]
            total = sum(weights)
            _require(total or rule['zero_weight'] == 'zero', 'zero weight')
            value = Fraction(sum(v * w for v, w in zip(values, weights)), total or 1)
            result[name] = round(value) if rule['rounding'] == 'half_even' else value // 1
    return result


_OPS = {'Split': _Graph.split, 'Merge': _Graph.merge, 'Redirect': _Graph.redirect,
        'Collapse': _Graph.collapse, 'Expand': _Graph.expand, 'Destroy': _Graph.destroy,
        'GC': _Graph.destroy, 'assert': _Graph.assertion, 'transition': _Graph.assertion}


def rewrite(graph: dict, operations: list[dict], *, scope: dict, limits: dict) -> dict:
    """Return an independent full graph or raise ValueError, with no partial effects.

    Operation order is significant. Fresh records supply their expected next
    generation (1 for unused IDs); changes of endpoints increment it internally.
    See tests/compiler_v8/test_scoped_graph.py for the closed operation shapes.
    """
    work = _Graph(graph, scope, limits)
    batch = _list(_json_copy(operations, limits['max_bytes']), empty=True)
    _require(len(batch) <= limits.get('max_operations', 32), 'operation limit')
    for op in batch:
        _require(type(op) is dict and _local(op.get('op')) in work.allowed, 'unavailable operation')
        _OPS[op['op']](work, op)
        work.validate()
        _require(work._balances() == work.baseline, 'conservation violation')
    return work.g


def propagation_view(graph: dict, *, scope: dict, limits: dict, scale: int) -> dict:
    """Build the local propagation input. No rule means no signal, even if an
    edge's scalar payload happens to contain propagation flags. Round down
    exactly once when moving from the declared fixed-point precision to scale.
    """
    _uint(scale, 1)
    work = _Graph(graph, scope, limits)
    nodes = [dict(_binding(n), type=n['type'], attrs=n['attrs']) for n in work.nodes.values()
             if 'packed' not in n]
    edges = []
    for edge in work.edges.values():
        rule = work.rules.get(edge['type'], {}).get('propagation')
        if rule and rule['enabled'] and work.active(edge):
            attrs = dict(propagation_enabled=True, bidirectional=rule['bidirectional'],
                         weight=rule['weight'] * scale // rule['precision'])
            edges.append(dict(_binding(edge), type=edge['type'], source=edge['source'],
                              target=edge['target'], attrs=attrs))
    view = dict(scope=work.g['scope'], nodes=nodes, edges=edges)
    _require(len(canonical.canonical_bytes(view)) <= limits['max_bytes'], 'projection byte limit')
    return view
