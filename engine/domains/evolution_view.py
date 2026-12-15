"""Read-only, actor-local projections of the locked evolution runtime."""


def location(graph, layer, here):
    if graph.get('complete', True) is not True or graph.get('authorized', True) is not True:
        raise ValueError('无权读取场所或路径不完整')
    layer_id = graph['nodes'].get(here.removeprefix('node:'), {}).get('layer')

    def place(ref):
        if not ref.startswith('node:'):
            return None
        node = graph['nodes'].get(ref[5:])
        if (node and node.get('layer') == layer_id and node['type'] in layer['places']
                and node.get('enabled', True) is True and node.get('authorized', True) is True):
            fields = graph.get('node_types', {}).get(node['type'], {}).get('fields')
            if fields is not None:
                meta = fields.get('name')
                if (meta is None or meta.get('authorized', True) is not True or
                        meta.get('audience') in ('hidden', 'self', 'private')):
                    return ref
            name = node.get('properties', {}).get('name')
            return name if isinstance(name, str) else ref

    name = place(here)
    if name is None:
        raise ValueError('活动形态不在本层场所')
    movement = layer.get('movement') or {}
    direction = movement.get('direction', 'forward')
    exits = {}
    for edge in graph.get('edges', {}).values():
        if (edge.get('enabled', True) is not True or edge.get('authorized', True) is not True
                or edge['type'] not in movement.get('edges', ())):
            continue
        source, target = edge['source'], edge['target']
        if source == here and direction in ('forward', 'both'):
            dest = target
        elif target == here and direction in ('reverse', 'both'):
            dest = source
        else:
            continue
        if any(end + '_generation' in edge and edge[end + '_generation'] !=
               graph['nodes'].get(edge[end][5:], {}).get('generation', 0) for end in ('source', 'target')):
            continue
        label = place(dest)
        if label is not None:
            exits[dest] = label
    return name, exits


def view(state, who):
    """Only the active actor receives this facet. Never traverse the native graph."""
    runtime = state.get('evolution') or {}
    active = runtime.get('active')
    if not active:
        return None
    facet = runtime['facets'][active]
    if facet['actor'] != 'character:' + who or who != state['controlled_id']:
        return None
    layer = runtime['layers'][facet['layer']]
    clock = layer.get('clock')
    if layer['space'] == 'native':
        scene = state['characters'][who].get('spatial', {}).get('scene')
        here = 'scene:' + scene if scene else None
        name = state['scenes'][scene]['name'] if scene else None
        exits = {}
        if scene:
            for passage in state.get('passages', {}).values():
                a, b = passage['a'], passage['b']
                if scene in (a, b):
                    dest = b if scene == a else a
                    exits['scene:' + dest] = state['scenes'][dest]['name']
        now = state['world']['elapsed_minutes']
    else:
        here = name = None
        exits = {}
        if layer['space'] == 'graph':
            here = facet['position']
            name, exits = location(runtime['graph'], layer, here)
        now = runtime['times'][clock] if clock else None

    inbox = [{key: message[key] for key in ('type', 'at', 'message')}
             for message in runtime.get('inbox', {}).get(active, ())]
    pending = [{'reason': item['reason'], 'choices': list(item['choices'])}
               for item in runtime.get('pending', {}).get(active, ())]
    actions = {key for key, spec in runtime.get('actions', {}).items()
               if spec['facet'] == active and (not spec.get('at') or spec['at'] == here)}
    actions.update(key for key, spec in runtime.get('jobs', {}).get('actions', {}).items()
                   if spec.get('layer') == facet['layer'] and spec.get('clock') == clock
                   and spec.get('facet', active) == active and not spec.get('automatic'))
    if pending:
        actions = set(pending[0]['choices'])
    return {'facet': active, 'actor': facet['actor'], 'layer': facet['layer'], 'space': layer['space'],
            'position': here, 'name': name, 'exits': exits, 'clock': clock, 'clocks': {clock: now} if clock else {},
            'inbox': inbox, 'pending': pending, 'actions': sorted(actions)}


def report(state, local):
    """A switch receipt must not carry the previous facet's clock or cause."""
    raw = state['turn'].get('evolution_report') or {}
    if raw.get('switch'):
        return {'switch': True}
    if raw.get('clock') not in (None, local['clock']):
        return {}
    keys = ['status', 'interrupted', 'reason', 'switch']
    if local['clock']:
        keys.extend(('clock', 'from', 'requested_until', 'actual_until'))
    return {key: raw[key] for key in keys if key in raw}
