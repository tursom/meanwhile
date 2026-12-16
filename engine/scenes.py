"""Spatial rules. A map is seeded once, then belongs to the timeline snapshot."""

import json
import re
from functools import cached_property

from copy import deepcopy

import meanwhile_native as _native
from observation import ObserverContext, observation_sources, position, sense_level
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
    _native.spatial_seed(state, deepcopy(layout), start.scene)


def where(state, who):
    """Physical position only. Neither perception nor a grant places an entity."""
    check(who in state['characters'], f'未知人物：{who}')
    return position(state['characters'][who])


def _location(state):
    return _native.spatial_location(state)


def sync_location(state):
    _native.spatial_sync(state)


def owners(state):
    return _native.spatial_owners(state)


def graph(state):
    return _native.spatial_graph(state)


def item_rooms(state, holders=None):
    """Resolve nested containers to the room of the outer item or its carrier."""
    return _native.spatial_item_rooms(state, holders)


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
    _native.spatial_move(previous, state, routes, changes, trace=trace)


def relocate_items(previous, state, changes, routes=()):
    _native.spatial_relocate(previous, state, changes, routes)


def apply_native(previous, state, routes, changes, *, trace=None):
    """Settle a staged native edit, without running or registering scene tasks."""
    return _native.spatial_apply(previous, state, routes, changes, trace=trace)


class SceneTasks:
    """Bound to one placement snapshot, before or after movement, never both."""

    def __init__(self, state, *, tracing=False):
        self.state = state
        self.tracing = tracing

    def _assign(self, props, key, value):
        return _native.spatial_assign(props, key, value, self.tracing)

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
        return _native.spatial_task(self.state, task, 'facility', apply, self.tracing, None)

    def lighting(self, task, apply):
        return _native.spatial_task(self.state, task, 'lighting', apply, self.tracing, None)

    def pose(self, task, apply):
        check(task.get('target') != self.state['controlled_id'], '不得自动替玩家行动')
        return _native.spatial_task(self.state, task, 'pose', apply, self.tracing, None)

    def temperature(self, task, apply):
        return _native.spatial_task(self.state, task, 'temperature', apply, self.tracing, self.positions)

    handlers = {'facility': facility, 'lighting': lighting, 'pose': pose, 'temperature': temperature}

    def run(self, task, *, apply):
        check(task['scene'] in self.state['scenes'] and task['value'].strip(), '定时任务缺少有效场景或结果')
        handler = self.handlers.get(task['kind'])
        check(handler, '未知场景任务')
        return handler(self, task, apply)


def schedule(state, tasks):
    _native.spatial_schedule(state, tasks, SceneTasks(state))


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
        elif kind == 'clothing.ChangeFootwear':
            # Kept shoes and already-worn targets may not have item effects.
            roles = outcome['roles']
            bound_items.update(roles[s][5:] for s in ('left', 'right') if s in roles)
            bound_items.update(outcome['params'].get('previous_ids', {}).values())
            for effect in outcome['effects']:
                if effect['field'] == 'attire':
                    worn = (effect['before'] or {}).get('worn', {})
                    for side in ('left', 'right'):
                        if side in roles and (key := worn.get(side + '_shoe', {}).get('item')):
                            bound_items.add(key)
        elif kind == 'clothing.TakeOff':
            if key := outcome['params'].get('item'):
                bound_items.add(key)
            else:
                for effect in outcome['effects']:
                    if effect['field'] == 'attire':
                        bound_items.add(effect['before']['worn'][outcome['params']['key']]['item'])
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
    if turn.get('actions'):
        _check_action_edits(previous, state, changes)
    _native.spatial_finish(previous, state, changes)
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

    def __init__(self, state, observer, here, links, visual):
        self.columns = set()
        self.bindings = {}
        self.origins = {}
        people = observer.people_by_room.get(here, {}) if visual else {}
        items = observer.items_by_room.get(here, {}) if visual else {}
        self.placements = {key: state['items'][key]['location'] for key in items}
        self.passages = {key: state['passages'][key] for key in links.get(here, {}).values()} if visual else {}
        refs = {'character:' + key for key in people} | {'item:' + key for key in items}
        if here is not None and visual:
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


def _room_view(state, observer, here, world, links, witness=None, *, visual=True, audio=True):
    def attributes(**columns):
        if witness is not None:
            witness.columns.update(columns)
        return columns

    def received(sense):
        if sense == 'noise' and not audio:
            return []
        if witness is None:
            return signals(state, here, world, sense)
        rows = list(_ambient(state, here, world, sense))
        witness.origins[sense] = [[key, state['generations']['scene:' + key], cost, reach]
                                  for key, cost, reach, _ in rows]
        return [text for _, _, _, text in rows]

    room = state['scenes'][here] if here is not None else {}
    environment = room.get('environment')
    if environment and (not visual or not audio):
        environment = {k: v for k, v in environment.items() if (visual or k not in ('lighting', 'privacy'))
                       and (audio or k not in ('noise', 'noise_range'))}
    if not visual:
        room = {}
    people = observer.people_by_room.get(here, {})
    if not visual:
        people = {k: v for k, v in people.items() if 'character:' + k == observer.me}
    occupants, outfits = {}, {}
    for key in people:
        visible = dict((prop.key, value) for prop, value in observer.visible('character:' + key)
                       if prop.key in ('pose', 'outerwear'))
        occupants[key] = visible.get('pose', '')
        if 'attire' in state['characters'][key] and visible.get('outerwear'):
            outfits[key] = visible['outerwear']
    positions = {key: state['characters'][key]['spatial'] for key in people}
    extensions = observer.scene_extensions(here) if visual else {}
    if witness is not None:
        for key in extensions:
            entry = room['extensions'][key]
            field = extension_field(state['definitions'], entry)
            witness.bindings['extensions', key] = [entry.get('property'), field['type'], field['audience'],
                                                   field.get('unit')]
    return {
        'scene': here, 'name': room.get('name'), 'environment': environment,
        'facilities': room.get('facilities'), **attributes(people=occupants),
        **({'outerwear': outfits} if outfits else {}),
        'items': observer.items_by_room.get(here, {}) if visual else {},
        **attributes(details=room.get('details', {}).copy()),
        'positions': positions, **attributes(locals=room.get('locals'), menu=room.get('menu')),
        'exits': {dest: {'passage': key, 'door': state['passages'][key]['door']}
                  for dest, key in links.get(here, {}).items()} if visual else {},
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

    def room(here, visual, audio):
        witness = _RoomWitness(state, observer, here, links, visual) if witnesses is not None else None
        return _room_view(state, observer, here, world, links, witness, visual=visual, audio=audio), witness

    local_key = observer.scene, observer.sight, observer.sound
    local, local_witness = room(*local_key)
    if witnesses is not None:
        witnesses[who, 'local'] = local_witness
    local['signals'] = world.perceive(who, observer.scene)
    if facet:
        local['evolution'] = facet
    if state.get('author', {}).get('statuses'):
        local['statuses'] = [{'owner': p.owner, 'label': p.label, 'value': value}
                             for p, _, value in observer.candidates() if p.key.startswith('status:')]
    feeds = {}
    sources = {}
    for source, here in observer.sources.items():
        visual = source in observer.visual_sources
        audio = observer.sound and sense_level(state, source, 'sound') != 'blocked'
        key = here, visual, audio
        if key not in feeds:
            if key == local_key:
                feed, witness = local.copy(), local_witness
                received = local['signals']
            else:
                feed, witness = room(*key)
                received = world.perceive(who, here)
            # Personal signals belong to the observer, never to a room feed.
            feed['signals'] = [s for s in received if s['target'] == 'scene:' + here]
            feeds[key] = feed, witness
        sources[source], witness = feeds[key]
        if witnesses is not None:
            witnesses[who, 'source', source] = witness
    return {'observer': who, **local, 'sources': sources}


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
        witness = witnesses[key]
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
