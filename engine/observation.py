"""One observer's property boundary, independent of scene and UI rendering."""

import composition
from properties import properties, status_property
from type_system.values import reference_target


def position(person):
    if 'spatial' not in person:
        return None
    spatial = person['spatial']
    if not isinstance(spatial, dict):
        raise ValueError('spatial 必须是对象')
    return spatial.get('scene')


def local_scene(person):
    return position(person) if 'perception.Local' in person['capabilities'] else None


def sense_level(state, who, sense):
    components = state['components'].get('character:' + who, {})
    return components.get('play.SensoryDeprivation', {}).get(sense, 'open')


def observation_sources(state, who):
    """Only direct grants: a sensor lends its room, not its identity or grants."""
    people = state['characters']
    if who not in people:
        raise ValueError(f'未知人物：{who}')
    sources = people[who].get('observation_sources', [])
    if not isinstance(sources, list):
        raise ValueError(f'{who} 的 observation_sources 必须是实例 ID 列表')
    rooms = {}
    for key in sources:
        if not isinstance(key, str) or key == who or key in rooms or key not in people:
            raise ValueError(f'{who} 的感知来源无效或重复：{key}')
        here = local_scene(people[key])
        if not isinstance(here, str) or here not in state['scenes']:
            raise ValueError(f'感知来源 {key} 必须有有效位置和 perception.Local')
        rooms[key] = here
    return rooms


class ObserverContext:
    def __init__(self, state, who):
        self.state = state
        self.sources = observation_sources(state, who)
        person = state['characters'][who]
        self.scene = local_scene(person)
        self.sight = sense_level(state, who, 'sight') == 'open'
        self.sound = sense_level(state, who, 'sound') != 'blocked'
        self.visual_sources = {key for key in self.sources if self.sight and sense_level(state, key, 'sight') == 'open'}
        rooms = {self.sources[key] for key in self.visual_sources}
        if self.scene is not None and self.sight:
            rooms.add(self.scene)
        self.me = 'character:' + who
        self.here = 'scene:' + self.scene if self.scene is not None else None
        self.people_by_room = {room: {} for room in rooms}
        self.items_by_room = {room: {} for room in rooms}
        self.people = {}
        self.items = {}
        if self.scene is not None and not self.sight:
            self.people_by_room[self.scene] = {who: person['profile']['identity']['name']}
        for key, other in state['characters'].items():
            here = position(other)
            if here in rooms:
                self.people_by_room[here][key] = self.people[key] = other['profile']['identity']['name']
        for key, item in state['items'].items():
            loc = item.get('location')
            if loc and loc.get('scene') in rooms and loc['relation'] not in ('inside', 'under'):
                self.items_by_room[loc['scene']][key] = self.items[key] = item['name']
        inventory = person.get('inventory', ())
        self.held = {'item:' + k for k in inventory}
        names = self.names = {'world': '世界', self.me: person['profile']['identity']['name']}
        names.update({'character:' + k: name for k, name in self.people.items()})
        names.update({'item:' + k: name for k, name in self.items.items()})
        names.update({'item:' + k: state['items'][k]['name'] for k in inventory})
        self.targets = {'items': self.items.keys() | set(inventory), 'characters': self.people.keys() | {who},
                        'scenes': rooms}
        local = self.local = set(names)
        anchors = {self.me}
        for here in rooms:
            room = state['scenes'][here]
            ref = 'scene:' + here
            names[ref] = room['name']
            anchors.add(ref)
            local.add(ref)
            local.update(f'facility:{here}:{key}' for key in room['facilities'] or {})
        self.endpoints = {}
        for key in state['relationships']:
            a, b = key.split('->')
            if a in self.people and b in self.people_by_room[position(state['characters'][a])]:
                source, target = 'character:' + a, 'character:' + b
                ref = 'relationship:' + key
                self.endpoints[ref] = source, target
                names[ref] = names[source] + ' → ' + names[target]
                local.add(ref)
        graph = state['graph']
        forest = composition.Forest(state)
        # Ordinary nodes retain their global public scope. A link to a part never
        # establishes local visibility, for either the part or its ancestors.
        names.update({'node:' + k: k for k in graph['nodes'] if 'node:' + k not in forest.parents})
        for edge in graph['edges'].values():
            if not edge['enabled'] or edge['type'] == composition.HAS_PART:
                continue
            source, target = edge['source'], edge['target']
            for a, b in ((source, target), (target, source)):
                if a in anchors and b.startswith('node:') and b not in forest.parents:
                    local.add(b)
        self.owned_parts = set()
        for root in forest.children.keys() - forest.parents.keys():
            if root not in local:
                continue
            for child, _ in forest.walk(root):
                _, parent, _ = forest.parents[child]
                slot = forest.slots[child]
                if parent not in local or (root != self.me and slot.get('exposure') != 'observable'):
                    continue
                if root == self.me:
                    self.owned_parts.add(child)
                names[child] = names[parent] + ' · ' + slot['label']
                local.add(child)
        hidden = self.hidden_parts = forest.parents.keys() - local
        for key, edge in graph['edges'].items():
            if not edge['enabled'] or edge['source'] in hidden or edge['target'] in hidden:
                continue
            ref = 'edge:' + key
            self.endpoints[ref] = edge['source'], edge['target']
            names[ref] = key
        if 'author' in state:
            self._status_targets(rooms)

    def _status_targets(self, rooms):
        rows = self.state['author']['statuses']
        for row in rows.values():
            ref = row['target']
            kind, _, key = ref.partition(':')
            if kind == 'passage':
                door = self.state['passages'][key]
                if door['a'] in rooms or door['b'] in rooms:
                    self.names[ref] = key
                    self.local.add(ref)
            elif kind in ('facility', 'local', 'detail'):
                room, _, name = key.partition(':')
                if room in rooms:
                    self.names[ref] = self.names['scene:' + room] + ' · ' + name
                    self.local.add(ref)

    def _children(self, root, parent):
        # The parent must already be visible. Evaluate each child against the same
        # physical owner, never turn a private status ID into a new public anchor.
        for key, row in self.state['author']['statuses'].items():
            if row['target'] == parent:
                prop = status_property(self.state, root, key, row)
                if self._allows(prop):
                    yield prop, prop.value
                    yield from self._children(root, prop.key)

    def _allows(self, prop):
        owner = prop.owner
        if owner not in self.names or prop.importance == 'none':
            return False
        source, target = self.endpoints.get(owner, (None, None))
        match prop.audience:
            case 'public':
                return True
            case 'self':
                return owner == self.me or owner in self.held or owner in self.owned_parts
            case 'observable':
                return owner in self.local or (source in self.local and target in self.local)
            case 'source':
                return source == self.me
            case 'target':
                return target == self.me
            case 'endpoints':
                return self.me in (source, target)
            case _:
                return False

    def visible(self, owner):
        """Yield (property, display value) only after both checks, even for public fields."""
        if owner not in self.names:
            return
        for prop in properties(self.state, owner):
            if not self._allows(prop):
                continue
            target = reference_target(self.state['definitions'], prop.type)
            if target is None:
                yield prop, prop.value
                if prop.key.startswith('status:'):
                    yield from self._children(owner, prop.key)
            elif prop.value in self.targets.get(target, ()):
                yield prop, self.names[target.removesuffix('s') + ':' + prop.value]

    def scene_extensions(self, scene):
        """Keep the scene wire format, including resource capacity, after filtering."""
        if scene not in self.targets['scenes']:
            return {}
        entries = self.state['scenes'][scene]['extensions']
        return {p.key: entries[p.key]['value'] for p, _ in self.visible('scene:' + scene) if p.key in entries}

    def candidates(self):
        for owner in sorted(self.names):
            for prop, display in self.visible(owner):
                yield prop, self.names[owner], display
