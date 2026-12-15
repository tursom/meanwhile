"""Spatial rules. A map is seeded once, then belongs to the timeline snapshot."""

import json
import re
from functools import cached_property

from copy import deepcopy

from domains import lifecycle
from observation import ObserverContext, observation_sources, position
from type_modules import extension_field
from worldgraph import WorldGraph


def check(ok, message):
    if not ok:
        raise ValueError(message)


def start_layout(start, world, catalog, definitions):
    if 'spatial' not in definitions['stdlib']:
        check(start.scene is None, '起点 scene 需要启用 spatial 标准库')
        return None
    layout = world.layout
    data = catalog['resources'][layout]['data'] if layout else {}
    check(start.scene is None or start.scene in data.get('scenes', {}), f'未知初始场景：{start.scene}')
    return data


def seed(state, start, world):
    layout = start_layout(start, world, state.get('resources', {}).get('catalog'), state['definitions'])
    if layout is None:
        state.update(scenes={}, passages={}, pending=[])
        sync_location(state)
        return
    data = deepcopy(layout)
    rooms, edges = data.get('scenes', {}), data.get('passages', {})
    default = start.scene
    for room in rooms.values():
        room['last_updated'] = state['world']['elapsed_minutes']
    state.update(scenes=rooms, passages=edges, pending=[])
    for who, person in state['characters'].items():
        if 'spatial' in person:
            check(isinstance(person['spatial'], dict), f'{who} 的 spatial 必须是对象')
            here = person['spatial'].setdefault('scene', default)
            check(isinstance(here, str) and here in rooms, f'{who} 缺少有效初始场景：{here}')
    sync_location(state)
    holders = owners(state)
    for key, item in state['items'].items():
        if key not in holders and 'location' not in item:
            check(default is not None, f'{key} 缺少初始位置')
            item['location'] = {'relation': 'at', 'scene': default}


def where(state, who):
    """Physical position only. Neither perception nor a grant places an entity."""
    check(who in state['characters'], f'未知人物：{who}')
    return position(state['characters'][who])


def _location(state):
    here = where(state, state['controlled_id'])
    if here is None:
        return None
    check(isinstance(here, str) and here in state['scenes'], f'未知场景：{here}')
    return state['scenes'][here]['name']


def sync_location(state):
    state['world']['location'] = _location(state)


def owners(state):
    result = {}
    for who, person in state['characters'].items():
        inventory = person.get('inventory', ())
        for item in inventory:
            check(item in state['items'], f'未知物品：{item}')
            check(item not in result, f'{item} 被重复持有')
            result[item] = who
        held = [item for item in person.get('hands', {}).values() if item is not None]
        check(len(held) == len(set(held)), '同一物品不能重复占用两只手')
        check(all(item in inventory for item in held), f'{who} 手中物品不在随身物品中')
    return result


def graph(state):
    rooms = state['scenes']
    links = {key: {} for key in rooms}
    for key, edge in state['passages'].items():
        a, b = edge.get('a'), edge.get('b')
        check(a in rooms and b in rooms and a != b, f'通道端点无效：{key}')
        check(b not in links[a], f'重复通道：{a} 与 {b}')
        check(edge.get('door') in ('open', 'closed', 'locked'), f'通道缺少有效门状态：{key}')
        links[a][b] = links[b][a] = key
    return links


def item_rooms(state, holders=None):
    """Resolve nested containers to the room of the outer item or its carrier."""
    if holders is None:
        holders = owners(state)
    result = {}
    for item in state['items']:
        path = set()
        key = item
        while key not in result:
            check(key in state['items'] and key not in path, f'物品引用不存在或循环嵌套：{key}')
            path.add(key)
            loc = state['items'][key].get('location')
            if key in holders:
                check(not loc, f'{key} 同时在背包和场景中')
                result[key] = where(state, holders[key])
                break
            check(loc and bool(loc.get('scene')) != bool(loc.get('target')), f'{key} 必须有唯一位置')
            if loc.get('scene'):
                room = loc['scene']
                check(room in state['scenes'], f'{key} 所在场景不存在')
                if loc.get('anchor') is not None:
                    check(loc['anchor'] in (state['scenes'][room].get('facilities') or {}), f'{key} 设施不存在')
                else:
                    check(loc.get('relation') == 'at', f'{key} 缺少定位目标')
                result[key] = room
                break
            check(loc.get('anchor') is None and loc.get('relation') != 'at', f'{key} 容器位置无效')
            key = loc['target']
        for part in path:
            result[part] = result[key]
    return result


def validate(state):
    rooms = state['scenes']
    graph(state)
    for key in (*rooms, *state['passages']):
        check(re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', key), f'无效场景或通道 ID：{key}')
    for key, room in rooms.items():
        check(room['name'].strip(), '场景名称不能为空')
        check(room['last_updated'] <= state['world']['elapsed_minutes'], '场景时间超前')
        seen = {key}
        parent = room.get('parent')
        while parent is not None:
            check(parent in rooms, f'未知上级场景：{parent}')
            check(parent not in seen, f'场景层级循环：{key}')
            seen.add(parent)
            parent = rooms[parent].get('parent')
    for who, person in state['characters'].items():
        observation_sources(state, who)
        here = where(state, who)
        if 'spatial' in person:
            check(isinstance(here, str) and here in rooms, f'{who} 所在场景不存在：{here}')
            for field in ('anchor', 'covered_by'):
                value = person['spatial'].get(field)
                check(value is None or value in (rooms[here].get('facilities') or {}), f'{who} 的 {field} 不在当前场景')
        if person.get('gaze') is not None:
            check(here is not None and here == where(state, person['gaze']), '不能隔着房间直视人物')
    check(state['world']['location'] == _location(state), '玩家位置与场景不一致')
    item_rooms(state)


def move(previous, state, routes, changes, *, trace=None):
    links = graph(state)
    for who, edits in changes.get('characters', {}).items():
        if 'spatial' in edits:
            check('spatial' in previous['characters'][who] and 'scene' not in edits['spatial'],
                  f'{who} 不能直接设置位置')
    for key, old in previous['passages'].items():
        check(key in state['passages'], '已有通道不能移除')
        edge = state['passages'][key]
        check((old['a'], old['b']) == (edge['a'], edge['b']), '已有通道不能改接')
        check(not (old['door'] == 'locked' and edge['door'] == 'open'), '锁门需先解锁至 closed')
    for who, route in routes.items():
        here = where(state, who)
        check(here in links, f'{who} 没有可移动的起点')
        check(route, '移动路线不能为空')
        for dest in route:
            key = links[here].get(dest)
            check(key and state['passages'][key]['door'] == 'open', f'{here} 到 {dest} 没有打开的通道')
            if trace is not None:
                ref = 'passage:' + key
                trace.result.setdefault('route', []).append((here, ref, state['generations'][ref], dest))
            here = dest
        person = state['characters'][who]
        edits = changes.get('characters', {}).get(who, {})
        moved = {'spatial': {'scene': here, 'anchor': None, 'facing': None, 'covered_by': None,
                             **edits.get('spatial', {})}}
        for field in ('posture', 'gaze_scene'):
            if field in person and field not in edits:
                moved[field] = None
        if 'pose' in person and 'pose' not in edits:
            moved['pose'] = '刚刚抵达。'
            if 'pose_brief' in person and 'pose_brief' not in edits:
                moved['pose_brief'] = None
        person.update(moved)
        if trace is not None:
            trace.claims.update(('character:' + who, field) for field in moved)
    for who, person in state['characters'].items():
        if person.get('gaze') and 'gaze' not in changes.get('characters', {}).get(who, {}):
            here = where(state, who)
            if here is None or here != where(state, person['gaze']):
                person['gaze'] = None
    sync_location(state)


def relocate_items(previous, state, changes, routes=()):
    # Movement precedes handoff. A carried container moves all its contents.
    for who, edits in changes.get('characters', {}).items():
        for field in ('inventory', 'hands', 'outfit'):
            if field in edits:
                check(field in previous['characters'][who], f'{who} 没有 {field} 能力')
    for key, old in previous['items'].items():
        check(key in state['items'] and state['items'][key]['name'] == old['name'],
              f'不能移除或更换已有物品身份：{key}')
    before, after = owners(previous), owners(state)
    carried = {**previous, 'characters': state['characters']}
    original = item_rooms(carried, before)
    for key, item in state['items'].items():
        edit = changes.get('items', {}).get(key, {})
        if 'location' in edit:
            item['location'] = edit['location']
        elif key in after:
            item['location'] = None
        elif key in before:
            check(original[key] is not None, f'{key} 缺少放下位置')
            item['location'] = {'scene': original[key], 'relation': 'at', 'anchor': None, 'target': None}
        elif key not in original:
            here = where(state, state['controlled_id'])
            check(here is not None, f'{key} 需要明确指定位置')
            item['location'] = {'scene': here, 'relation': 'at'}
    final = item_rooms(state, after)
    moved = set()
    for key, room in original.items():
        check(room == final[key], f'{key} 不能跨场景取放，请先随身携带再移动')
        if room is None:
            check(before.get(key) == after.get(key) and
                  previous['items'][key].get('location') == state['items'][key].get('location'),
                  f'{key} 无位置，不能取放')
        old = previous['items'][key].get('location') or {}
        new = state['items'][key].get('location') or {}
        if (before.get(key) != after.get(key) or before.get(key) in routes or
                any(old.get(field) != new.get(field) for field in ('scene', 'target', 'anchor', 'relation'))):
            moved.add(key)
    edits = changes.get('items', {})
    for key, edit in edits.items():
        if 'lifecycle' in edit:
            item = state['items'][key]
            detail = (item.get('lifecycle') or {}).get('detail')
            check(not detail or lifecycle.public_placement(item, detail['scene']),
                  f'{key} 降级目标必须匹配物品最终所在的公开位置')
    lifecycle.invalidate_placements(state['items'], moved, edits)


def apply_native(previous, state, routes, changes, *, trace=None):
    """Settle a staged native edit, without running or registering scene tasks."""
    touched = {where(state, who) for who in routes}
    move(previous, state, routes, changes, trace=trace)
    relocate_items(previous, state, changes, routes)
    for route in routes.values():
        touched.update(route)
    for key in changes.get('passages', {}):
        edge = state['passages'][key]
        touched.update((edge['a'], edge['b']))
    return touched


class SceneTasks:
    """Bound to one placement snapshot, before or after movement, never both."""

    def __init__(self, state, *, tracing=False):
        self.state = state
        self.tracing = tracing

    def _assign(self, props, key, value):
        if self.tracing:
            change = {'after': value}
            if key in props:
                change['before'] = props[key]
        props[key] = value
        if self.tracing:
            return change

    @cached_property
    def positions(self):
        return item_rooms(self.state)

    @staticmethod
    def slot(task):
        kind, target = task['kind'], task.get('target')
        if kind == 'pose':
            return f'character:{target}', 'pose'
        if kind == 'temperature':
            return f'item:{target}', 'temperature'
        field = 'environment.lighting' if kind == 'lighting' else f'facilities.{target}'
        return 'scene:' + task['scene'], field

    @staticmethod
    def manual_write(request, slot):
        owner, field = slot
        kind, key = owner.split(':', 1)
        patch = request.changes.get(kind + 's', {}).get(key, {})
        if kind == 'character' and key in request.routes:
            return True  # move() supplies a new pose even without an explicit edit.
        parent, _, child = field.partition('.')  # Facility IDs may themselves contain dots.
        return parent in patch and (not child or patch[parent] is None or child in patch[parent])

    def facility(self, task, apply):
        fixtures = self.state['scenes'][task['scene']].get('facilities') or {}
        target = task.get('target')
        if apply:
            if target in fixtures:
                return self._assign(fixtures, target, task['value'])
        else:
            check(target in fixtures, '设施不在任务场景')

    def lighting(self, task, apply):
        check(task.get('target') is None, '灯光任务无需指定目标')
        if apply:
            room = self.state['scenes'][task['scene']]
            room['environment'] = dict(room.get('environment') or {})
            return self._assign(room['environment'], 'lighting', task['value'])

    def pose(self, task, apply):
        target = task.get('target')
        person = self.state['characters'].get(target, {})
        check(target != self.state['controlled_id'], '不得自动替玩家行动')
        if apply:
            if 'pose' in person and position(person) == task['scene']:
                return self._assign(person, 'pose', task['value'])
        else:
            check(where(self.state, target) == task['scene'], '人物不在任务场景')
            check('pose' in person, '任务目标没有 pose 字段')

    def temperature(self, task, apply):
        target = task.get('target')
        here = self.positions.get(target) == task['scene']
        check(re.fullmatch(r'-?[0-9]{1,4}', task['value']), '温度须填整数文本')
        if apply:
            if here:
                return self._assign(self.state['items'][target], 'temperature', int(task['value']))
        else:
            check(here, '物品不在任务场景')

    handlers = {'facility': facility, 'lighting': lighting, 'pose': pose, 'temperature': temperature}

    def run(self, task, *, apply):
        check(task['scene'] in self.state['scenes'] and task['value'].strip(), '定时任务缺少有效场景或结果')
        handler = self.handlers.get(task['kind'])
        check(handler, '未知场景任务')
        return handler(self, task, apply)


def schedule(state, tasks):
    if not tasks:
        return
    now = state['world']['elapsed_minutes']
    handlers = SceneTasks(state)
    seen = {(event['due'], handlers.slot(event['task'])) for event in state['pending']}
    for task in tasks:
        handlers.run(task, apply=False)
        due, slot = now + task['after'], handlers.slot(task)
        check((due, slot) not in seen, f'场景定时任务冲突：{due} {slot}')
        seen.add((due, slot))
        state['pending'].append({'due': due, 'task': task})
    state['pending'].sort(key=lambda entry: entry['due'])


def _check_action_edits(previous, state, changes):
    """Check turn-wide transitions and aliases not visible in a field write diff."""
    unlocked = set()
    bound_items = set()
    doors = {key for key, edit in changes.get('passages', {}).items() if 'door' in edit}
    links = graph(previous) if doors else {}
    for outcome in state['turn'].get('outcomes', ()):
        kind = outcome['type']
        if kind == 'spatial.SetDoor':
            for effect in outcome['effects']:
                if effect['before'] == 'locked':
                    unlocked.add(effect['owner'])
                check(effect['owner'] not in unlocked or effect['after'] != 'open', '解锁后下一步才能开门')
        elif kind == 'spatial.Move' and doors:
            route = outcome['params']['route']
            # A round trip may have no net spatial write.
            here = next((e['before']['scene'] for e in outcome['effects'] if e['field'] == 'spatial'), route[-1])
            for dest in route:
                check(links[here][dest] not in doors, '不能手写调整动作途经的门')
                here = dest
        elif kind in ('inventory.PickUp', 'inventory.Drop', 'inventory.Give', 'inventory.Hold',
                      'inventory.Release', 'equipment.Wear') and 'item' in outcome['roles']:
            bound_items.add(outcome['roles']['item'].removeprefix('item:'))
    if bound_items:
        before, after = owners(previous), owners(state)
        for key in bound_items:
            check(before.get(key) == after.get(key) and 'location' not in changes.get('items', {}).get(key, {}),
                  f'不能手写调整动作物品的归属或位置：{key}')


def finish(previous, state, changes):
    turn = state['turn']
    now = state['world']['elapsed_minutes']
    if turn.get('actions'):
        _check_action_edits(previous, state, changes)
    touched = {here for who in state['characters'] if (here := where(state, who)) is not None}
    for key in changes.get('scenes', {}):
        check(state['scenes'][key].get('name', '').strip(), '新场景需要名称')
        touched.add(key)
    touched.update(apply_native(previous, state, turn['routes'], changes))
    for room in touched:
        state['scenes'][room]['last_updated'] = now
    # A pending activity belongs to the original room, not a later return to it.
    positions = item_rooms(state)
    def still_here(task):
        target = task['target']
        if task['kind'] == 'pose':
            return where(state, target) == task['scene']
        if task['kind'] == 'temperature':
            return positions.get(target) == task['scene']
        return True
    state['pending'] = [e for e in state['pending'] if still_here(e['task'])]
    schedule(state, turn['schedule'])


def _ambient(state, here, world, sense):
    if here is None:
        return
    projection = 'sound' if sense == 'noise' else 'smell'
    costs = world.distances(projection, 'scene:' + here, 8)
    for cost, key in sorted((cost, ref.removeprefix('scene:')) for ref, cost in costs.items()):
        env = state['scenes'][key].get('environment') or {}
        if key != here and env.get(sense) and cost <= (env.get(sense + '_range') or 0):
            yield key, cost, env[sense + '_range'], env[sense]


def signals(state, here, world, sense):
    return [text for _, _, _, text in _ambient(state, here, world, sense)]


class _RoomWitness:
    """The authorized room query, independent of its display rows."""

    def __init__(self, state, observer, here, links):
        self.columns = set()
        self.bindings = {}
        self.origins = {}
        people = observer.people_by_room.get(here, {})
        items = observer.items_by_room.get(here, {})
        self.placements = {key: state['items'][key]['location'] for key in items}
        self.passages = {key: state['passages'][key] for key in links.get(here, {}).values()}
        refs = {'character:' + key for key in people} | {'item:' + key for key in items}
        if here is not None:
            refs.add('scene:' + here)
            refs.update(f'facility:{here}:{key}' for key in state['scenes'][here]['facilities'] or {})
            refs.update('scene:' + dest for dest in links[here])
            refs.update('passage:' + key for key in self.passages)
        self.generations = {ref: state['generations'][ref] for ref in sorted(refs)}

    def record(self, state, recorder, key, projection):
        # Unclassified projections (including environmental and sensory evidence)
        # remain exact. Only producer-declared columns admit additional facts.
        exact = {k: v for k, v in projection.items() if k not in self.columns}
        signals = {}
        graph = state['graph']
        for signal in projection['signals']:
            rule = graph['rules'][signal['rule']]
            signals[signal['rule']] = dict(source=rule['source'], generation=state['generations'][rule['source']],
                                           projection=rule['projection'], spec=graph['projections'].get(rule['projection']))
        recorder.record('scene', key, dict(generations=self.generations, placements=self.placements,
                                           passages=self.passages, locals=sorted(projection['locals'] or {}),
                                           origins=self.origins, signals=signals, exact=exact))


def _room_view(state, observer, here, world, links, witness=None):
    def attributes(**columns):
        if witness is not None:
            witness.columns.update(columns)
        return columns

    def received(sense):
        if witness is None:
            return signals(state, here, world, sense)
        rows = list(_ambient(state, here, world, sense))
        witness.origins[sense] = [[key, state['generations']['scene:' + key], cost, reach]
                                  for key, cost, reach, _ in rows]
        return [text for _, _, _, text in rows]

    room = state['scenes'][here] if here is not None else {}
    occupants = {key: next((value for prop, value in observer.visible('character:' + key) if prop.key == 'pose'), '')
                 for key in observer.people_by_room.get(here, {})}
    positions = {key: state['characters'][key]['spatial'] for key in observer.people_by_room.get(here, {})}
    extensions = observer.scene_extensions(here)
    if witness is not None:
        for key in extensions:
            entry = room['extensions'][key]
            field = extension_field(state['definitions'], entry)
            witness.bindings['extensions', key] = [entry.get('property'), field['type'], field['audience'],
                                                   field.get('unit')]
    return {
        'scene': here, 'name': room.get('name'), 'environment': room.get('environment'),
        'facilities': room.get('facilities'), **attributes(people=occupants),
        'items': observer.items_by_room.get(here, {}), **attributes(details=room.get('details', {}).copy()),
        'positions': positions, **attributes(locals=room.get('locals'), menu=room.get('menu')),
        'exits': {dest: {'passage': key, 'door': state['passages'][key]['door']}
                  for dest, key in links.get(here, {}).items()},
        'heard': received('noise'), 'smelled': received('smell'),
        **attributes(extensions=extensions),
    }


def view(state, who, world=None):
    """Flat local perception plus one room view per explicitly authorized source ID."""
    return _project(state, who, world)


def _project(state, who, world=None, witnesses=None):
    from domains import evolution_view
    facet = evolution_view.view(state, who)
    if facet and facet['space'] != 'native':
        return {'observer': who, 'scene': facet['position'], 'name': facet['name'],
                'exits': facet['exits'], 'evolution': facet}
    observer = ObserverContext(state, who)
    world = world or WorldGraph._from_validated(state)
    links = graph(state)

    def room(here):
        witness = None
        if witnesses is not None:
            witness = witnesses[here] = _RoomWitness(state, observer, here, links)
        return _room_view(state, observer, here, world, links, witness)

    local = room(observer.scene)
    local['signals'] = world.perceive(who, observer.scene)
    if facet:
        local['evolution'] = facet
    if state.get('author', {}).get('statuses'):
        local['statuses'] = [{'owner': p.owner, 'label': p.label, 'value': value}
                             for p, _, value in observer.candidates() if p.key.startswith('status:')]
    feeds = {}
    for here in dict.fromkeys(observer.sources.values()):
        if here == observer.scene:
            feed = local.copy()
            received = local['signals']
        else:
            feed = room(here)
            received = world.perceive(who, here)
        # Personal signals belong to the observer, never to a room feed.
        feed['signals'] = [s for s in received if s['target'] == 'scene:' + here]
        feeds[here] = feed
    return {'observer': who, **local, 'sources': {k: feeds[v] for k, v in observer.sources.items()}}


_MISSING = object()


def _differences(old, new, path=(), bindings=()):
    """Path and final value; a missing member is not a JSON null or an empty value."""
    if isinstance(old, dict) and isinstance(new, dict) and path not in bindings:
        for key in sorted(old.keys() | new.keys()):
            yield from _differences(old.get(key, _MISSING), new.get(key, _MISSING), (*path, key), bindings)
    elif (type(old) is not type(new) or
          json.dumps(old, sort_keys=True, allow_nan=False) != json.dumps(new, sort_keys=True, allow_nan=False)):
        # A typed property value (including a split resource), a list or a
        # replacement of a non-map is one fact, not a collection of partial edits.
        yield path, new


def trial_observation(before, after, who, recorder):
    """Record endpoint evidence privately. Deliver only changes in the authorized scene view."""
    previous = view(before, who)
    witnesses = {}
    current = _project(after, who, witnesses=witnesses)
    changed, removed = {}, []

    def deliver(path, value):
        if value is _MISSING:
            removed.append(list(path))
            return
        target = changed
        for part in path[:-1]:
            target = target.setdefault(part, {})
        target[path[-1]] = deepcopy(value)

    def room(old, new, prefix, key):
        witness = witnesses[new['scene']]
        witness.record(after, recorder, key, new)
        if old is None:
            # First grant: each visible cell is new, not one replacement of a
            # previous column. Empty columns carry no property commitments.
            old = {k: {} for k in witness.columns if isinstance(new[k], dict)}
        for path, value in _differences(old, new, bindings=witness.bindings):
            deliver(prefix + path, value)
            if path[0] in witness.columns:
                result = {'removed': True} if value is _MISSING else {'value': value}
                if path in witness.bindings:
                    result['binding'] = witness.bindings[path]
                recorder.observe(key + path, result)

    if not witnesses:
        # A non-native facet has no native room or grants. Never fall through to them.
        recorder.record('scene', (who, 'facet'), current)
        for path, value in _differences(previous, current):
            deliver(path, value)
    else:
        sources = current.pop('sources')
        old_sources = previous.pop('sources', {})
        person = after['characters'][who]
        generations = after['generations']
        recorder.record('scene', (who, 'audience'), dict(
            minute=after['world']['elapsed_minutes'], generation=generations['character:' + who],
            position=person.get('spatial'), local=current['scene'], sources=observation_sources(after, who),
            inventory={k: generations['item:' + k] for k in person.get('inventory', ())}))
        room(previous, current, (), (who, 'local'))
        for source in sorted(old_sources.keys() - sources.keys()):
            deliver(('sources', source), _MISSING)
        for source, feed in sorted(sources.items()):
            room(old_sources.get(source), feed, ('sources', source), (who, 'source', source))
    if removed:
        changed['removed'] = removed
    return changed
