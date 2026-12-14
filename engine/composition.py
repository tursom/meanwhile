"""Ownership is derived exclusively from graph.edges, never from ordinary reachability."""

from collections import defaultdict
import re


HAS_PART = 'composition.HasPart'
SLOT_FIELD = {'type': 'core.Text', 'label': '槽位', 'audience': 'hidden', 'importance': 'normal'}
MAX_DEPTH = 16
actions = frozenset({'composition.Attach', 'composition.Move', 'composition.Swap', 'composition.Delete'})


def is_part(state, ref):
    if not ref.startswith('node:'):
        return False
    node = state['graph']['nodes'].get(ref[5:])
    return bool(node and state['definitions']['nodes'].get(node['type'], {}).get('role') == 'part')


def _slots(state, ref):
    kind, _, key = ref.partition(':')
    definitions = state['definitions']
    if kind == 'character' and key in state['characters']:
        name = state['characters'][key]['archetype']
        return definitions['archetypes'].get(name, {}).get('slots', {})
    if kind == 'node' and key in state['graph']['nodes']:
        name = state['graph']['nodes'][key]['type']
        return definitions['nodes'].get(name, {}).get('slots', {})
    raise ValueError(f'无效组合父实体：{ref}')


def mounts(graph):
    return ((key, edge) for key, edge in graph['edges'].items() if edge['type'] == HAS_PART)


class Forest:
    """Ephemeral, validated index. Each consumer uses its own snapshot."""

    def __init__(self, state):
        graph = state['graph']
        self.parents = {}
        self.children = defaultdict(dict)
        self.slots = {}
        for key, edge in mounts(graph):
            source, target = edge['source'], edge['target']
            if (not edge.get('enabled', True) or edge.get('lifecycle') is not None or
                    edge.get('strength', 'weak') != 'weak' or edge.get('cost', 1) != 1 or
                    edge.get('transmittance', 1) != 1 or 'edge:' + key in state['components']):
                raise ValueError(f'组合结构边不允许关闭、改权重、期限或组件：{key}')
            props = edge.get('properties', {})
            if props.keys() != {'slot'} or not isinstance(props['slot'], str):
                raise ValueError(f'组合结构边仅接受 slot：{key}')
            slot = props['slot']
            spec = _slots(state, source).get(slot)
            if not spec or not is_part(state, target) or graph['nodes'][target[5:]]['type'] not in spec['accepts']:
                raise ValueError(f'{source}.{slot} 不接受部件 {target}')
            if target in self.parents or slot in self.children[source]:
                raise ValueError(f'重复父级或槽位占用：{source}.{slot} → {target}')
            self.parents[target] = key, source, slot
            self.children[source][slot] = target
            self.slots[target] = spec
        for key, node in graph['nodes'].items():
            ref = 'node:' + key
            if not is_part(state, ref):
                continue
            if ref not in self.parents:
                raise ValueError(f'部件缺少组合父级：{ref}')
            if (node.get('lifecycle') or {}).get('policy', 'permanent') != 'permanent':
                raise ValueError(f'部件不能独立过期：{ref}')
            path = set()
            while ref in self.parents:
                if ref in path or len(path) >= MAX_DEPTH:
                    raise ValueError(f'组合成环或深度超过 {MAX_DEPTH}：{ref}')
                path.add(ref)
                ref = self.parents[ref][1]

    def walk(self, root, path=()):
        for slot, child in sorted(self.children.get(root, {}).items()):
            yield child, (*path, slot)
            yield from self.walk(child, (*path, slot))


def validate(state):
    Forest(state)


def parts(state, parent_ref):
    """Narrator query. Stable, relative slot paths; no empty slots or duplicated values."""
    _slots(state, parent_ref)
    forest = Forest(state)
    result = []
    for child, path in forest.walk(parent_ref):
        key, parent, slot = forest.parents[child]
        spec = forest.slots[child]
        result.append({'path': list(path), 'parent': parent, 'slot': slot, 'label': spec['label'],
                       'exposure': spec.get('exposure', 'self'), 'edge': 'edge:' + key, 'ref': child,
                       'type': state['graph']['nodes'][child[5:]]['type']})
    return result


def check_edits(graph, definitions, edits):
    """Allow initial materialization, never remounting by raw writes."""
    for ref in edits.property_edits:
        if ref.startswith('edge:') and graph['edges'].get(ref[5:], {}).get('type') == HAS_PART:
            raise ValueError('组合边的 slot 只能通过动作修改')
    for key, edge in edits.edges.items():
        old = graph['edges'].get(key)
        if old and old['type'] == HAS_PART:
            raise ValueError('不能直接替换或解除组合边')
        if edge and edge.type == HAS_PART:
            target = edge.target.removeprefix('node:')
            if old or target in graph['nodes'] or not edits.nodes.get(target):
                raise ValueError('仅新建部件可同时声明新组合边')
    types = definitions['nodes']
    for key, replacement in edits.nodes.items():
        old = graph['nodes'].get(key)
        if not old or not replacement or old['type'] == replacement.type:
            continue
        if any(types.get(name, {}).get('role') == 'part' or types.get(name, {}).get('slots')
               for name in (old['type'], replacement.type)):
            raise ValueError(f'组合实体不能原地改类型：node:{key}')


def descendants(graph, roots):
    children = defaultdict(list)
    for _, edge in mounts(graph):
        children[edge['source']].append(edge['target'])
    stack = list(roots)
    seen = set(roots)
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
                yield child


def _cascade(state, roots):
    graph = state['graph']
    dead = roots | set(descendants(graph, roots))
    edges = set()
    for key, edge in graph['edges'].items():
        if edge['source'] not in dead and edge['target'] not in dead:
            continue
        if edge['type'] != HAS_PART and edge['enabled'] and edge['strength'] == 'strong' and edge['source'] not in dead:
            raise ValueError(f'仍有外部强引用：edge:{key}')
        edges.add(key)
    if any(rule['source'] in dead for rule in graph['rules'].values()):
        raise ValueError('组合子树仍为规则来源')
    for ref in dead:
        graph['nodes'].pop(ref[5:], None)
    for key in edges:
        del graph['edges'][key]
    dead.update('edge:' + key for key in edges)
    for ref in dead:
        state['components'].pop(ref, None)
    return dead


def finish(previous, state, request):
    """After graph and component edits, before timers.finish and the final validation."""
    before, graph = previous['graph'], state['graph']
    deleted = {'node:' + key for key, obj in request.graph.nodes.items() if obj is None}
    # Only sweep composition trees. Ordinary node deletion keeps its original semantics.
    roots = {ref for _, edge in mounts(before) for ref in (edge['source'], edge['target']) if ref in deleted}
    if roots:
        dead = _cascade(state, roots)
        for ref in dead:
            kind, key = ref.split(':')
            if (ref in request.graph.property_edits or ref in request.components or
                    getattr(request.graph, kind + 's').get(key) is not None):
                raise ValueError(f'不能同时写入和级联删除：{ref}')
        # Direct and action writes are checked by the planner. Cover implicit descendants too.
        for key, task in previous['timers'].items():
            if task['due'] <= state['world']['elapsed_minutes'] and key not in request.timers:
                targets = task['action']['roles'].values() if 'action' in task else [task['owner']]
                if dead.intersection(targets):
                    raise ValueError(f'删除与到期定时任务冲突：{key}')
    # Recreating an ID in the same queue would inherit clocks and unexpired tasks.
    used_nodes, used_edges = set(), set()
    for op in request.actions:
        if op.type != 'composition.Attach':
            continue
        key = op.roles['part'][5:]
        edge = op.params.get('edge', op.id)
        if key in before['nodes'] or key in used_nodes or edge in before['edges'] or edge in used_edges:
            raise ValueError('换件必须使用新部件和组合边 ID')
        used_nodes.add(key)
        used_edges.add(edge)


def _attach(state, roles, params, action_id):
    from worldgraph import Edge, Node, EDGE_LIMIT, NODE_LIMIT, _field_specs, validate_fields
    graph = state['graph']
    ref, parent = roles['part'], roles['parent']
    key = params.get('edge', action_id)
    if (not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', key) or
            not re.fullmatch(r'node:[a-z][a-z0-9_-]{0,47}', ref)):
        raise ValueError('组合边或部件 ID 无效')
    if key in graph['edges'] or len(graph['edges']) >= EDGE_LIMIT:
        raise ValueError('组合边 ID 重复或已满')
    if 'type' in params:
        if ref[5:] in graph['nodes'] or len(graph['nodes']) >= NODE_LIMIT:
            raise ValueError('部件 ID 重复或已满')
        obj = Node(type=params['type'], properties=params.get('properties', {})).model_dump()
        spec = graph['node_types'].get(obj['type'])
        if not spec:
            raise ValueError('部件类型未声明')
        fields = _field_specs(state['definitions'], {obj['type']: spec})
        validate_fields(ref, obj, fields, state)
        graph['nodes'][ref[5:]] = obj
    elif 'properties' in params:
        raise ValueError('只能在创建部件时初始化属性')
    graph['edges'][key] = Edge(type=HAS_PART, source=parent, target=ref, properties={'slot': params['slot']}).model_dump()


def _position(forest, ref):
    if ref not in forest.parents:
        raise ValueError(f'不是已挂接部件：{ref}')
    key, parent, slot = forest.parents[ref]
    return {'edge': 'edge:' + key, 'parent': parent, 'slot': slot}


def action(state, action):
    """Stage structural edits in private tables. Publish only a valid final forest."""
    name, roles, params = action['type'], action['roles'], action['params']
    if name not in actions:
        raise ValueError(f'未知组合动作：{name}')
    expected = {'composition.Swap': {'a', 'b'}, 'composition.Delete': {'part'}}.get(name, {'part', 'parent'})
    extra = {'type', 'properties', 'edge'} if name == 'composition.Attach' else set()
    required = {'slot'} if 'parent' in expected else set()
    if roles.keys() != expected or not required <= params.keys() <= required | extra:
        raise ValueError(f'{name} 角色或参数不匹配')
    graph = state['graph']
    draft = {**state, 'graph': {**graph, 'nodes': graph['nodes'].copy(), 'edges': graph['edges'].copy()},
             'components': state['components'].copy()}
    refs = [roles['a'], roles['b']] if name == 'composition.Swap' else [roles['part']]
    prior = {}
    if name == 'composition.Attach':
        _attach(draft, roles, params, action['id'])
    else:
        before = Forest(state)
        if name == 'composition.Delete':
            refs.extend(child for child, _ in before.walk(refs[0]))
        prior = {ref: _position(before, ref) for ref in refs}
        if name == 'composition.Delete':
            dead = _cascade(draft, {refs[0]})
            if len(dead) > 64:
                raise ValueError('组合删除超出动作预算')
        else:
            destinations = [prior[refs[1]], prior[refs[0]]] if name == 'composition.Swap' else [
                {'parent': roles['parent'], 'slot': params['slot']}]
            for ref, dest in zip(refs, destinations):
                key, parent, slot = before.parents[ref]
                if (parent, slot) == (dest['parent'], dest['slot']):
                    raise ValueError('部件位置未改变')
                draft['graph']['edges'][key] = {**graph['edges'][key], 'source': dest['parent'],
                                                'properties': {'slot': dest['slot']}}
    after = Forest(draft)
    effects = [{'part': ref, 'before': prior.get(ref),
                'after': _position(after, ref) if ref in after.parents else None} for ref in refs]
    graph.update(nodes=draft['graph']['nodes'], edges=draft['graph']['edges'])
    state['components'] = draft['components']
    return effects
