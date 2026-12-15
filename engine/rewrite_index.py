"""Root-local accelerators. Values are fact IDs, never copies of mutable properties."""

import composition
from domains import property_lifecycle
from worldgraph import EDGE_LIMIT, NODE_LIMIT, check


PREFIX = '@rewrite/'
COUNTS = PREFIX + 'counts'


def _ref(ref):
    # A facility name need not be a graph Key.
    return ref.replace('%', '%25').replace('/', '%2F')


def indexes(state, dirty=None):
    """Rebuild from normalized facts, or emit just the rows owned by dirty facts."""
    graph = state['graph']
    managed = {kind: name for name, book in state['rewrites']['ledgers'].items() for kind in book['relations']}
    if dirty is None:
        yield COUNTS, [len(graph['nodes']), len(graph['edges'])]
    for group in ('nodes', 'edges'):
        for key, obj in graph[group].items():
            if dirty is not None and ('graph', group, key) not in dirty:
                continue
            kind = obj['type']
            yield f'{PREFIX}{group}/{kind}/{key}', key
            if group == 'nodes':
                continue
            source, target = _ref(obj['source']), _ref(obj['target'])
            yield f'{PREFIX}out/{source}/{kind}/{target}/{key}', key
            yield f'{PREFIX}in/{target}/{kind}/{source}/{key}', key
            if kind == composition.HAS_PART:
                yield f'{PREFIX}parent/{target}', key
                yield f"{PREFIX}slot/{source}/{obj['properties']['slot']}", key
            elif kind in managed:
                yield f'{PREFIX}balance/{managed[kind]}/{source}/{target}', key


def counts_after(view, before, after):
    delta = [len(after['graph'][k]) - len(before['graph'][k]) for k in ('nodes', 'edges')]
    if any(delta):
        sizes = view.get(COUNTS)
        check(sizes is not None, '缺少图容量索引')
        return [n + d for n, d in zip(sizes, delta, strict=True)]


def parts(view, parent):
    """Load only the requested subtree and the ancestor spine required by Forest."""
    nodes, edges, people = {}, {}, {}

    def entity(ref):
        kind, _, key = ref.partition(':')
        if kind == 'node':
            obj = view.get('graph/nodes/' + key)
            nodes[key] = obj
        elif kind == 'character':
            obj = view.get('characters/' + key)
            people[key] = obj
        else:
            obj = None
        check(obj is not None, f'无效组合父实体：{ref}')

    def mount(key):
        edge = view.get('graph/edges/' + key)
        check(key not in edges and edge and edge['type'] == composition.HAS_PART, '组合索引无效')
        edges[key] = edge
        return edge

    entity(parent)
    ref = parent
    while ref.startswith('node:') and (key := view.get(PREFIX + 'parent/' + _ref(ref))):
        edge = mount(key)
        check(edge['target'] == ref, '组合父级索引无效')
        ref = edge['source']
        entity(ref)
    pending = [parent]
    while pending:
        ref = pending.pop()
        prefix = PREFIX + 'slot/' + _ref(ref) + '/'
        for path, key in view.items(prefix):
            edge = mount(key)
            check(edge['source'] == ref and path == prefix + edge['properties']['slot'], '组合槽位索引无效')
            entity(edge['target'])
            pending.append(edge['target'])
    return composition.parts({'definitions': view.definitions, 'characters': people, 'components': view.hot['components'],
                              'graph': {'nodes': nodes, 'edges': edges}}, parent)


class Scope:
    """Close an action/observer slice before running the ordinary validators and planner."""

    def __init__(self, view, state):
        self.view = view
        self.state = state
        self.graph = state['graph']
        self.pending = set(state['components'])
        self.delete = False

    def _select(self, path, kind='edge'):
        for _, key in self.view.items(PREFIX + path + '/'):
            self.pending.add(kind + ':' + key)

    def _incident(self, ref):
        self._select('in/' + _ref(ref))
        self._select('out/' + _ref(ref))

    def _actions(self, request):
        plans = self.state['rewrites']['transforms']
        import stdlib
        standard_actions = stdlib.actions(stdlib.pinned(self.view.definitions))
        actions = [op.model_dump() for op in request.actions]
        actions.extend(t['action'] for t in self.state['timers'].values()
                       if 'action' in t and t['due'] <= self.view.now + request.minutes)
        attachments = transfers = 0
        for op in actions:
            name, roles = op['type'], op['roles']
            self.pending.update(roles.values())
            if name == 'composition.Attach':
                attachments += 1
                key = op['params'].get('edge', op['id'])
                check(isinstance(key, str) and self.view.get('graph/edges/' + key) is None, '组合边 ID 无效或重复')
            elif name == 'composition.Delete':
                self.delete = True
            elif name in plans:
                plan = plans[name]
                check(roles.keys() == plan['roles'].keys(), '变换角色不匹配')
                for condition in plan.get('require', ()):
                    match = condition['edge']
                    # Include parallel and disabled edges. The planner decides uniqueness.
                    source, target = roles[match['source']], roles[match['target']]
                    self._select(f"out/{_ref(source)}/{match['type']}/{_ref(target)}")
                transfers += sum('transfer' in effect for effect in plan['effects'])
            else:
                check(name in composition.actions or name == 'economy.Pay' or name in standard_actions,
                      '动作需要完整拓扑')
        if attachments or transfers:
            sizes = self.view.get(COUNTS)
            check(sizes and sizes[0] + attachments <= NODE_LIMIT and
                  sizes[1] + attachments + transfers <= EDGE_LIMIT, '图容量需全量检查')
            # A generated edge may disappear before the final ID collision check.
            check(not transfers or (transfers == 1 and not self.delete), '中间存量需全量检查')

    def _visible(self, rooms):
        # Public ordinary nodes are global. Non-public nodes can also become
        # observable via an incident link from a person or a sensor room.
        for key in self.state['characters']:
            ref = 'character:' + key
            self.pending.add(ref)
            self._incident(ref)
        for key in rooms:
            self._incident('scene:' + key)
        for kind in ('node', 'edge'):
            for name, decl in self.graph[kind + '_types'].items():
                if kind == 'node' and self.state['definitions']['nodes'].get(name, {}).get('role') == 'part':
                    continue  # Reachable only via the visible root's mounts.
                if any(f['audience'] == 'public' or (kind == 'edge' and f['audience'] != 'hidden')
                       for f in decl['fields'].values()):
                    self._select(kind + 's/' + name, kind)

    def load(self, request, rooms, *, display):
        for group in ('node_types', 'edge_types', 'projections'):
            for path, obj in self.view.items('graph/' + group + '/'):
                self.graph[group][path.split('/', 2)[2]] = obj
        for name, book in self.state['rewrites']['ledgers'].items():
            self.pending.update(book['accounts'])
            self._select('balance/' + name)  # All batches, including unrelated capacity users.
        for task in self.state['timers'].values():
            if 'action' in task:
                self.pending.update(task['action']['roles'].values())
            else:
                self.pending.add(task['owner'])
        if request:
            self._actions(request)
            self.pending.update(request.components)
            self.pending.update(request.graph.property_edits)
            for key, event in request.graph.events.items():
                if event is None:
                    self._incident('event:' + key)
            check(not any('facilities' in change for change in request.changes.get('scenes', {}).values()),
                  '设施引用需全量检查')
        if display:
            self._visible(rooms)
        seen = set()
        while self.pending:
            ref = self.pending.pop()
            if ref in seen:
                continue
            seen.add(ref)
            kind, _, key = ref.partition(':')
            if kind in ('node', 'character'):
                self._select('slot/' + _ref(ref))
            if kind not in ('node', 'edge'):
                continue  # Native endpoints must close in the spatial slice or validation falls back.
            group = kind + 's'
            path = f'graph/{group}/{key}'
            obj = self.view.get(path)
            if obj is None:
                continue  # A later action may create this ID.
            self.graph[group][key] = property_lifecycle.decode_record(self.state, path, obj)
            if kind == 'edge':
                self.pending.update((obj['source'], obj['target']))
            elif parent := self.view.get(PREFIX + 'parent/' + _ref(ref)):
                self.pending.add('edge:' + parent)
                if self.delete:
                    self._incident(ref)  # Cascade and incoming strong references, even across trees.
        # Match a full CAS traversal's stable order, independent of set iteration.
        for group in ('nodes', 'edges'):
            self.graph[group] = dict(sorted(self.graph[group].items()))
