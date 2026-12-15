"""Small, closed opening graphs. Only new-game casting can instantiate them."""

from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field

import scenes
import setting
import stdlib
from type_system.registry import Strict, Qualified, digest
from type_system.values import resolve_value, validate_value


Local = Annotated[str, Field(pattern=r'^[a-z][0-9]{1,4}$')]
Prefix = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,23}$')]
Text = Annotated[str, Field(min_length=1, max_length=2000, pattern=r'\S')]
BODY = {'height', 'weight', 'stamina', 'satiety', 'hydration', 'sleepiness', 'hygiene', 'health', 'thermal_comfort'}
GROWTH = {'progression.Advancement', 'progression.Practice', 'progression.Milestone'}
GEAR = {'equipment.Condition', 'equipment.Cut', 'equipment.Exterior', 'inventory.Container',
        'inventory.Package', 'inventory.Seal'}
RELATION = {'affection', 'trust', 'familiarity', 'dependence', 'vigilance', 'closeness', 'respect',
            'admiration', 'loyalty', 'gratitude', 'fear', 'resentment', 'jealousy', 'guilt', 'address_form'}


class Mount(Strict):
    resource: Qualified
    bindings: dict[Local, setting.Identifier] = Field(default_factory=dict, max_length=128)
    replace: dict[Local, setting.Identifier] = Field(default_factory=dict, max_length=16)
    scene: setting.Identifier | None = None
    revision: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None


class Actor(Strict):
    knowledge: list[Text] = []
    memories: list[Annotated[Text, Field(max_length=256)]] = []
    skills: list[Text] = []
    outfit: dict[str, Text] = {}
    body: dict = {}
    scene: Local | None = None
    components: dict[Qualified, dict] = {}
    extensions: dict[setting.Identifier, dict] = {}


class Item(Strict):
    name: Text
    temperature: int | None = None
    owner: Local | None = None
    hand: Literal['left', 'right'] | None = None
    scene: Local | None = None
    target: Local | None = None
    anchor: Local | None = None
    relation: Literal['at', 'on', 'inside', 'under', 'near'] | None = None
    components: dict[Qualified, dict] = {}


class Link(Strict):
    source: Local
    target: Local
    identity: Text
    values: dict[str, int | str] = {}


class Bundle(Strict):
    format: Literal['meanwhile.opening/1']
    cards: dict[Local, Qualified] = Field(min_length=1, max_length=16)
    actors: dict[Local, Actor]
    items: dict[Local, Item] = Field(max_length=128)
    scenes: dict[Local, dict] = Field(max_length=64)
    passages: dict[Local, dict] = Field(max_length=128)
    relationships: list[Link] = Field(max_length=128)
    slots: dict[Local, Literal['scene', 'character']] = Field(max_length=128)
    definitions: dict[Qualified, dict]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def component_lock(defs, catalog, name, owner):
    """Never infer skill semantics from labels or import a source system as a side effect."""
    spec = defs['components'].get(name)
    require(spec, f'components.{name} 缺少技能或装备定义')
    module = name.partition('.')[0]
    fields = [defs['properties'][key] for key in sorted(spec['properties'].values())]
    types = [resolve_value(defs, field['type']) for field in fields]
    lock = {'definition_digest': digest([spec, fields, types])}
    if module in stdlib.MODULES:
        require(name in (GEAR if owner == 'item' else GROWTH), f'components.{name} 不允许迁移')
        return {**lock, 'stdlib_version': defs['stdlib'][module]}
    # A custom proficiency must be an entire visible, non-timed numeric/enum component.
    require(owner == 'character' and all(t['type'] in ('Integer', 'Bounded', 'Enum') for t in types)
            and all(f['audience'] in ('self', 'observable', 'public') and not f.get('lifecycle') for f in fields),
            f'components.{name} 含不支持的属性')
    providers = [r for k, r in catalog['resources'].items() if k.partition('.')[0] == module
                 and r['type'] == 'core.TypePackage' and name in r['data']['definitions'].get('components', {})]
    require(len(providers) == 1, f'components.{name} 缺少冻结类型包')
    provider, = providers
    packages = {}
    todo = [module]
    while todo:
        key = todo.pop()
        if key not in packages:
            package = catalog['packages'][key]
            packages[key] = {field: package[field] for field in ('package_id', 'version', 'digest')}
            todo.extend(package['requires'])
    return {**lock, 'packages': packages, 'resource_id': provider['resource_id'],
            'resource_version': provider['resource_version'], 'resource_digest': digest(provider['data'])}


def load(library, resource):
    entry = library['resources'].get(resource)
    package = resource.partition('.')[0]
    require(entry and entry['type'] == package + '.OpeningType', f'未安装开局资源 {resource}')
    data = Bundle.model_validate(entry['data'])
    require(data.cards.keys() == data.actors.keys() and all(
        card.startswith(package + '.') and library['resources'].get(card, {}).get('type') == 'narrative.Character'
        for card in data.cards.values()), '开局人物资源不匹配')
    components = {name for record in (*data.actors.values(), *data.items.values()) for name in record.components}
    require(components == data.definitions.keys(), '开局组件与定义锁不匹配')
    require(all(link.source in data.cards for link in data.relationships), '开局关系缺少起点人物')
    used = {link.target for link in data.relationships if link.target not in data.cards}
    exits = set()
    for key, room in data.scenes.items():
        require(isinstance(room.get('name'), str) and (room.get('parent') is None or isinstance(room['parent'], str)),
                f'scenes.{key} 缺少名称或上级引用无效')
    for key, edge in data.passages.items():
        require(all(isinstance(edge.get(side), str) for side in ('a', 'b'))
                and (edge['a'] in data.scenes or edge['b'] in data.scenes), f'passages.{key} 端点无效')
        exits.update({edge['a'], edge['b']} - data.scenes.keys())
    require(not used & exits and data.slots == {**dict.fromkeys(used, 'character'), **dict.fromkeys(exits, 'scene')},
            '开局外部槽与通道、关系端点不符')
    for group, records in (('target', data.items), ('parent', data.scenes)):
        for key in records:
            seen = set()
            while key:
                require(key in records and key not in seen and len(seen) < 24, f'{group} 引用缺失、成环或超过 24 层')
                seen.add(key)
                key = records[key].target if group == 'target' else records[key].get(group)
    return data


def options(library):
    result = {}
    for name, entry in library['resources'].items():
        if entry['type'] != name.partition('.')[0] + '.OpeningType' or entry['data'].get('format') != 'meanwhile.opening/1':
            continue
        try:
            data = load(library, name)
        except ValueError:
            # A malformed third-party opening must not disable ordinary casting.
            continue
        uses = {k: [] for k in data.slots}
        for link in data.relationships:
            if link.target in uses:
                uses[link.target].append(f'{link.source} → {link.identity}')
        for key, edge in data.passages.items():
            for side, other in (('a', 'b'), ('b', 'a')):
                if edge[side] in uses:
                    uses[edge[side]].append(f"{key} ↔ {data.scenes[edge[other]]['name']}")
        result[name] = {'cards': data.cards, 'slots': data.slots, 'revision': revision(library, name),
                        'uses': {k: '、'.join(values) for k, values in uses.items()},
                        'packages': sorted({key.partition('.')[0] for key in data.definitions
                                            if key.partition('.')[0] not in stdlib.MODULES}),
                        'definitions': sorted(data.definitions), 'scenes': len(data.scenes), 'items': len(data.items)}
    return result


def revision(library, resource):
    return library['packages'][resource.partition('.')[0]]['digest']


def check_story(story_id, catalog, definitions):
    """A materialized story must honor the same locks even without a casting request."""
    name = story_id + '.Opening'
    entry = catalog['resources'].get(name)
    if not entry or entry['type'] != story_id + '.OpeningType' or entry['data'].get('format') != 'meanwhile.opening/1':
        return
    data = load(catalog, name)
    for component, expected in data.definitions.items():
        actual = component_lock(definitions, catalog, component, 'item' if component in GEAR else 'character')
        require(actual == expected, f'components.{component} 版本或定义摘要不符')


def expand(plan, entry_type):
    """Expand only on a private copy. Do not add the package to the target runtime."""
    library = setting.library()
    result = plan.model_copy(deep=True)
    mounts = []
    for prefix, mount in plan.openings.items():
        data = load(library, mount.resource)
        require(not mount.revision or revision(library, mount.resource) == mount.revision, '开局包已变更，请重新预览')
        require(mount.bindings.keys() == data.slots.keys(), f'{prefix}.bindings 必须逐一绑定 {sorted(data.slots)}')
        require(mount.replace.keys() <= data.cards.keys(), f'{prefix}.replace 未知开局人物')
        ids = {key: mount.replace.get(key, f'{prefix}_{key}') for key in data.cards}
        for key, who in ids.items():
            require(who not in {*result.add, *result.replace, *result.remove, 'external'}, f'开局人物 ID 冲突：{who}')
            entries = result.replace if key in mount.replace else result.add
            entries[who] = entry_type(card=data.cards[key], adaptation='original', scene=mount.scene if not data.actors[key].scene else None)
        mounts.append((prefix, mount, data, ids))
    require(len(result.add) + len(result.replace) <= 64, '开局人物过多')
    return result, mounts


def _components(state, owner, values, locks):
    defs = state['definitions']
    for name, record in values.items():
        lock = component_lock(defs, state['resources']['catalog'], name, owner.partition(':')[0])
        require(lock == locks.get(name), f'{owner}.components.{name} 版本或定义摘要不符')
        spec = defs['components'][name]['properties']
        require(record.keys() == spec.keys(), f'{owner}.components.{name} 字段不完整')
        for alias, prop in spec.items():
            validate_value(resolve_value(defs, defs['properties'][prop]['type']), record[alias])
        state['components'].setdefault(owner, {})[name] = deepcopy(record)


def _add(collection, key, value):
    require(key not in collection, f'开局对象冲突：{key}')
    collection[key] = value


def assemble(state, mounts, waiting):
    """Apply after map seeding, before evolution, tracking and generation allocation."""
    base_rooms = set(state['scenes'])
    people = state['characters']
    base_people = people.keys() - waiting.keys() - {who for _, _, _, ids in mounts for who in ids.values()}
    report = {}
    for prefix, mount, data, ids in mounts:
        rooms = {key: f'{prefix}_{key}' for key in data.scenes}
        items = {key: f'{prefix}_{key}' for key in data.items}
        actors = dict(ids)
        for slot, kind in data.slots.items():
            target = mount.bindings[slot]
            pool, mapping = (base_rooms, rooms) if kind == 'scene' else (base_people, actors)
            require(target in pool and slot not in mapping, f'{prefix}.bindings.{slot} 需要目标起点的 {kind}')
            if kind == 'character':
                require('social.Relations' in people[target]['capabilities'], f'{prefix}.bindings.{slot} 缺少社交能力')
            mapping[slot] = target

        def ref(mapping, key, path):
            require(key in mapping, f'{prefix}.{path} 缺少引用目标 {key}')
            return mapping[key]

        for key, raw in data.scenes.items():
            require(raw.keys() <= {'name', 'facilities', 'details', 'environment', 'parent', 'menu'}, '场景字段无效')
            room = deepcopy(raw)
            if room.get('parent'):
                room['parent'] = ref(rooms, room['parent'], key + '.parent')
            _add(state['scenes'], rooms[key], dict(room, last_updated=0))
        for key, raw in data.passages.items():
            edge = dict(raw)
            for side in ('a', 'b'):
                edge[side] = ref(rooms, edge.get(side), key + '.' + side)
            _add(state['passages'], f'{prefix}_{key}', edge)
        serial = 0
        for local, actor in data.actors.items():
            who = ids[local]
            person = people[who]
            for field in ('skills', 'knowledge', 'outfit', 'body'):
                values = getattr(actor, field)
                if not values:
                    continue
                require(field in person, f'{who}.{field} 缺少能力')
                if field == 'body':
                    require(values.keys() <= BODY, '不支持的身体字段')
                if isinstance(values, list):
                    person[field].extend(values)
                else:
                    person[field].update(deepcopy(values))
            if actor.scene:
                require('spatial' in person, f'{who}.spatial 缺少位置能力')
                person['spatial'] = {'scene': ref(rooms, actor.scene, local + '.scene')}
            for key, extension in actor.extensions.items():
                require(temporary(extension), f'{who}.extensions.{key} 不支持此状态或时钟')
                _add(person['extensions'], key, deepcopy(extension))
            if actor.memories:
                require('knowledge' in person, f'{who}.memories 缺少记忆能力')
            for text in actor.memories:
                serial += 1
                _add(state['graph']['events'], f'{prefix}_m{serial}', {'summary': text, 'witnesses': [who]})
            _components(state, 'character:' + who, actor.components, data.definitions)
        for local, item in data.items.items():
            key = items[local]
            value = {'name': item.name, 'temperature': item.temperature}
            require(sum(bool(v) for v in (item.scene, item.target, item.owner)) == 1, f'{key} 必须有唯一归属')
            if item.owner:
                require(not (item.anchor or item.relation), f'{key} 不能同时位于场景')
                person = people[ref(ids, item.owner, local + '.owner')]
                require('inventory' in person, f'{key}.owner 缺少持有能力')
                person['inventory'].append(key)
                if item.hand:
                    require('hands' in person and not person['hands'].get(item.hand), f'{key}.hand 缺少空手')
                    person['hands'][item.hand] = key
            else:
                require(not item.hand, f'{key}.hand 必须由持有人手持')
                value['location'] = {'relation': item.relation, 'anchor': item.anchor,
                                     'scene': ref(rooms, item.scene, local + '.scene') if item.scene else None,
                                     'target': ref(items, item.target, local + '.target') if item.target else None}
            _add(state['items'], key, value)
            _components(state, 'item:' + key, item.components, data.definitions)
        for link in data.relationships:
            src = ref(ids, link.source, 'relationships.source')
            dst = ref(actors, link.target, 'relationships.target')
            require(src != dst and link.values.keys() <= RELATION, '关系端点或数值无效')
            _add(state['relationships'], f'{src}->{dst}', dict(link.values, identity=link.identity, impressions=[], promises=[]))
        report[prefix] = {'characters': ids, 'items': items, 'scenes': {k: rooms[k] for k in data.scenes},
                          'bindings': mount.bindings, 'events': serial, 'relationships': len(data.relationships),
                          'passages': len(data.passages), 'definitions': sorted(data.definitions),
                          'growth_fields': {ids[k]: sorted(actor.components) for k, actor in data.actors.items() if actor.components}}
    scenes.sync_location(state)
    state['resources']['catalog']['casting']['openings'] = report


def temporary(entry):
    return (entry.get('type') in ('core.Integer', 'core.Boolean', 'std.Percentage', 'std.Bounded', 'std.Resource')
            and entry.get('audience') in ('self', 'public', 'observable') and not entry.get('lifecycle')
            and not entry.keys() - {'type', 'audience', 'label', 'value', 'min', 'max', 'capacity', 'remaining_minutes'})
