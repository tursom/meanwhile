"""Whitelisted extraction from a single restored node. No workspace or timeline lookups."""

from typing import Annotated, Literal
from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic import Field

import portable
import scenes
from setting import Identifier, origin_key
from type_system.registry import Strict, Qualified


ProfileField = Literal['pronoun', 'occupation', 'age_years', 'hair', 'eyes', 'languages', 'traits']
Name = Annotated[str, Field(min_length=1, max_length=64)]
Keys = Annotated[list[Name], Field(max_length=128)]
SCENE_FIELDS = ('facilities', 'environment', 'details', 'menu')
EVENT_LENGTH = 256
KNOWLEDGE_LENGTH = 2000


class Person(Strict):
    display_name: Name | None = None
    fields: list[ProfileField] = Field(default_factory=list, max_length=7)
    snapshot: list[Literal['height', 'weight']] = Field(default_factory=list, max_length=2)
    body: Keys = []
    skills: Keys = []
    outfit: Keys = []
    memories: dict[Name, Annotated[str, Field(min_length=1, max_length=KNOWLEDGE_LENGTH)] | None] = Field(default_factory=dict, max_length=128)
    components: list[Qualified] = Field(default_factory=list, max_length=32)
    extensions: Keys = []
    position: bool = False


class Selection(Person):
    characters: dict[Identifier, Person] = Field(default_factory=dict, max_length=15)
    items: dict[Identifier, Keys] = Field(default_factory=dict, max_length=128)
    scenes: dict[Identifier, Keys] = Field(default_factory=dict, max_length=64)
    passages: list[Identifier] = Field(default_factory=list, max_length=128)
    relationships: list[Annotated[str, Field(max_length=98)]] = Field(default_factory=list, max_length=128)
    external: Keys = []
    standalone: bool = False
    opening: bool = False
    source_token: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None


class Inspect(Strict):
    characters: list[Identifier] = Field(default_factory=list, max_length=15)


def export_options():
    schema = Selection.model_json_schema()['properties']
    inspect_limit = Inspect.model_json_schema()['properties']['characters']['maxItems']
    return {'format': 'character-export/1',
            'groups': [k for k in Person.model_fields if k != 'snapshot' and schema[k].get('type') == 'array'],
            'flags': [k for k in Selection.model_fields if k not in Person.model_fields and schema[k].get('type') == 'boolean'],
            'snapshot': schema['snapshot']['items']['enum'], 'fields': schema['fields']['items']['enum'],
            'sceneFields': list(SCENE_FIELDS), 'nameLength': schema['display_name']['anyOf'][0]['maxLength'],
            'eventLength': EVENT_LENGTH, 'knowledgeLength': KNOWLEDGE_LENGTH,
            'maxCharacters': min(schema['characters']['maxProperties'], inspect_limit)}


def check(ok, message):
    if not ok:
        raise HTTPException(400, message)


def text(value, limit=120):
    check(isinstance(value, str) and value.strip() and len(value) <= limit and value.isprintable()
          and not any(mark in value for mark in ('/', '\\', '{{', '}}')),
          '名称或所选文本过长、为空或含路径、占位符等不支持的内容，请改名或取消该项')
    return value


def profile(actor, choice):
    source = actor['profile']
    identity = source['identity']
    data = {'identity': {'name': text(choice.display_name if choice.display_name is not None else identity['name'], 64)}}
    unique(choice.fields, 'fields')
    unique(choice.snapshot, 'snapshot')
    for field in choice.fields:
        if field in ('hair', 'eyes'):
            data.setdefault('appearance', {})[field] = text((source.get('appearance') or {}).get(field))
        elif field == 'traits':
            traits = (source.get('personality') or {}).get('traits')
            check(traits, '该角色没有性格特征')
            data['personality'] = {'traits': [text(v) for v in traits]}
        elif field == 'languages':
            check(source.get('languages'), '该角色没有语言等级')
            data[field] = source[field]
        elif field == 'age_years':
            check(identity.get(field) is not None, '该角色年龄未知')
            data['identity'][field] = identity[field]
            if identity.get('age_approximate'):
                data['identity']['age_approximate'] = True
        else:
            data['identity'][field] = text(identity.get(field))
    for field in choice.snapshot:
        value = (actor.get('body') or {}).get(field)
        check('biology.Body' in actor['capabilities'] and value is not None, '该角色没有所选身体数值')
        data.setdefault('appearance', {})[{'height': 'height_cm', 'weight': 'weight_kg'}[field]] = value
    return data


def unique(keys, path):
    check(len(set(keys)) == len(keys), f'{path} 重复选择')
    return keys


def select(options, keys, path):
    unique(keys, path)
    check(all(k in options for k in keys), f'{path} 含不可移植或不存在的选项')
    return {k: options[k] for k in keys}


def memories(state, recall, who):
    actor = state['characters'][who]
    if 'cognition.Memory' not in actor['capabilities']:
        return {}
    result = {f'k{i}': v for i, v in enumerate(actor['knowledge'])}
    origin = origin_key(state['story_id'], state['origin'])
    result.update({f'o{i}': v for i, v in enumerate((actor['profile'].get('by_origin') or {}).get(origin, []))})
    for summary in recall.get((who, state['generations']['character:' + who]), ()):
        result[f'e{len(result)}'] = summary
    return result


def candidates(state, owner):
    result = {}
    for name, values in state['components'].get(owner, {}).items():
        try:
            portable.component_lock(state['definitions'], state['resources']['catalog'], name, owner.partition(':')[0])
        except ValueError:
            continue
        result[name] = values
    return result


def actor_options(state, recall, who):
    actor = state['characters'][who]
    card = actor['profile']
    body = {k: v for k, v in (actor.get('body') or {}).items() if k in portable.BODY and v is not None
            and (k != 'stamina' or v.get('current') is not None)}
    extensions = {}
    for key, raw in actor['extensions'].items():
        entry = {k: v for k, v in raw.items() if k not in ('importance', 'note', 'unit') and v is not None}
        if portable.temporary(entry):
            extensions[key] = entry
    return {'generation': state['generations']['character:' + who],
            'name': card['identity']['name'],
            'fields': {**{k: card['identity'].get(k) for k in ('pronoun', 'occupation', 'age_years')},
                       **{k: (card.get('appearance') or {}).get(k) for k in ('hair', 'eyes')},
                       'languages': card.get('languages'), 'traits': (card.get('personality') or {}).get('traits')},
            'body': body, 'memories': memories(state, recall, who), 'outfit': actor.get('outfit', {}),
            'skills': {f's{i}': v for i, v in enumerate(actor.get('skills', []))},
            'components': candidates(state, 'character:' + who), 'extensions': extensions,
            'position': (actor.get('spatial') or {}).get('scene')}


def relation_allowed(state, pair, actors):
    a, b = pair.split('->')
    return a in actors and all(state['generations']['character:' + k] == 1 for k in (a, b))


def inspect(state, recall, who, extra):
    actors = select(state['characters'], [who, *extra], 'characters')
    owners = scenes.owners(state)
    return {'catalog': export_options(), 'actors': {key: actor_options(state, recall, key) for key in actors},
            'characters': {key: value['profile']['identity']['name'] for key, value in state['characters'].items()},
            'items': {key: {'name': value['name'], 'owner': owners.get(key), 'location': value.get('location'),
                            'components': candidates(state, 'item:' + key)} for key, value in state['items'].items()
                      if not value.get('lifecycle')},
            'scenes': {key: {'name': value['name'], 'parent': value.get('parent'),
                             'fields': [f for f in SCENE_FIELDS if value.get(f)]}
                       for key, value in state['scenes'].items()},
            'passages': {key: {f: value[f] for f in ('a', 'b', 'door')} for key, value in state['passages'].items()},
            'relationships': {pair: rel['identity'] for pair, rel in state['relationships'].items()
                              if relation_allowed(state, pair, actors)}}


def resource(manifest, suffix, kind, data, uid=None):
    name = manifest['id'] + '.' + suffix
    manifest['resources'].append({'id': name, 'resource_id': uid or str(uuid5(UUID(manifest['package_id']), suffix)),
                                  'resource_version': '1.0.0', 'type': kind, 'data': data})
    return name


def extract(manifest, state, recall, who, choice, uid):
    actors = select(state['characters'], [who, *choice.characters], 'characters')
    choices = {who: choice, **choice.characters}
    cards = {}
    ids = {key: f'c{i}' for i, key in enumerate(actors, 1)}
    for key, actor in actors.items():
        cards[ids[key]] = resource(manifest, 'Character' if key == who else 'Character' + ids[key][1:],
                                   'narrative.Character', profile(actor, choices[key]), uid if key == who else None)
    extra = choice.model_dump(exclude_defaults=True, exclude={'fields', 'display_name', 'snapshot', 'source_token'})
    if not extra:
        return None, {}
    rooms = {key: f'r{i}' for i, key in enumerate(choice.scenes, 1)}
    items = {key: f'i{i}' for i, key in enumerate(choice.items, 1)}
    select(state['scenes'], rooms, 'scenes')
    select(state['items'], items, 'items')
    slots, used, definitions = {}, {}, {}
    unique(choice.external, 'external')
    hints = {}

    def resolve(kind, original, path):
        index = ids if kind == 'character' else rooms
        if original in index:
            return index[original]
        ref = kind + ':' + original
        check(ref in choice.external, f'{path} 需要包含 {ref} 或显式声明外部绑定')
        local = used.setdefault(ref, f'x{len(used) + 1}')
        slots[local] = kind
        hints[local] = ref
        return local

    def components(owner, keys):
        values = select(candidates(state, owner), keys, owner + '.components')
        for name in values:
            lock = portable.component_lock(state['definitions'], state['resources']['catalog'], name, owner.partition(':')[0])
            definitions[name] = lock
            for package, meta in lock.get('packages', {}).items():
                manifest['requires'][package] = meta['version']
                manifest['dependency_ids'][package] = meta['package_id']
        return values

    people, changes = {}, []
    for key, person in choices.items():
        opts = actor_options(state, recall, key)
        body = select(opts['body'], [*person.body, *person.snapshot], key + '.body')
        record = {'body': body, 'skills': list(select(opts['skills'], person.skills, key + '.skills').values()),
                  'outfit': select(opts['outfit'], person.outfit, key + '.outfit'),
                  'extensions': select(opts['extensions'], person.extensions, key + '.extensions'),
                  'components': components('character:' + key, person.components), 'memories': [], 'knowledge': []}
        if person.position:
            check(opts['position'] in rooms, f'{key}.position 请先包含所在房间')
            record['scene'] = rooms[opts['position']]
        for mem, before in select(opts['memories'], person.memories, key + '.memories').items():
            after = person.memories[mem]
            value = text(before if after is None else after, EVENT_LENGTH if mem.startswith('e') else KNOWLEDGE_LENGTH)
            record['memories' if mem.startswith('e') else 'knowledge'].append(value)
            if before != value:
                changes.append({'character': key, 'before': before, 'after': value})
        people[ids[key]] = {k: v for k, v in record.items() if v}

    layout, fixtures, edges = {}, {}, {}
    for key, fields in choice.scenes.items():
        source = state['scenes'][key]
        room = layout[rooms[key]] = {'name': text(source['name'])}
        if source.get('parent') in rooms:
            room['parent'] = rooms[source['parent']]
        for field in unique(fields, 'scenes.' + key):
            check(field in SCENE_FIELDS and source.get(field), '场景字段无效')
            if field in ('facilities', 'details'):
                mapping = {f: f'f{i}' for i, f in enumerate(source[field], 1)}
                if field == 'facilities':
                    fixtures[key] = mapping
                room[field] = {mapping[k]: text(v, 2000) for k, v in source[field].items()}
            else:
                room[field] = {k: v for k, v in source[field].items() if v is not None}
    for i, (key, edge) in enumerate(select(state['passages'], choice.passages, 'passages').items(), 1):
        check(edge['a'] in rooms or edge['b'] in rooms, f'passages.{key} 需要至少一个已包含房间')
        link = {k: edge[k] for k in ('door', 'sound_transmission', 'smell_transmission') if edge.get(k) is not None}
        for side in ('a', 'b'):
            link[side] = resolve('scene', edge[side], f'passages.{key}.{side}')
        edges[f'p{i}'] = link

    owners, inventory = scenes.owners(state), {}
    for key, fields in choice.items.items():
        source = state['items'][key]
        check(not source.get('lifecycle'), f'items.{key}.lifecycle 不支持迁移')
        value = inventory[items[key]] = {'name': text(source['name']), 'components': components('item:' + key, fields)}
        if source.get('temperature') is not None:
            value['temperature'] = source['temperature']
        if key in owners:
            owner = owners[key]
            check(owner in ids, f'items.{key}.owner 请先包含持有人')
            value['owner'] = ids[owner]
            for hand, held in actors[owner].get('hands', {}).items():
                if held == key:
                    value['hand'] = hand
        else:
            loc = source['location']
            value['relation'] = loc['relation']
            if loc['target']:
                check(loc['target'] in items, f'items.{key}.target 请先包含容器')
                value['target'] = items[loc['target']]
            else:
                room = loc['scene']
                check(room in rooms, f'items.{key}.scene 请先包含房间')
                value['scene'] = rooms[room]
                if loc['anchor']:
                    check(loc['anchor'] in fixtures.get(room, {}), f'items.{key}.anchor 请包含设施')
                    value['anchor'] = fixtures[room][loc['anchor']]
    links = []
    for pair, rel in select(state['relationships'], choice.relationships, 'relationships').items():
        check(relation_allowed(state, pair, actors), '关系起点未包含或代次不可核验')
        a, b = pair.split('->')
        links.append({'source': ids[a], 'target': resolve('character', b, 'relationships.' + pair),
                      'identity': text(rel['identity']),
                      'values': {k: v for k, v in rel.items() if k in portable.RELATION and v is not None}})
    check(set(used) == set(choice.external), '存在多余或已包含的外部绑定')
    check(not (choice.standalone and slots), '独立故事不能有未绑定的外部端点')
    data = {'format': 'meanwhile.opening/1', 'cards': cards, 'actors': people, 'items': inventory,
            'scenes': layout, 'passages': edges, 'relationships': links, 'slots': slots, 'definitions': definitions}
    kind = resource(manifest, 'OpeningType', 'core.ResourceType', {'fields': {
        k: {'type': 'refs' if k == 'cards' else 'text' if k == 'format' else 'objects' if k == 'relationships' else 'object',
            'required': True, **({'target': 'narrative.Character'} if k == 'cards' else {})} for k in data}})
    opening = resource(manifest, 'Opening', kind, data)
    return data, {'opening': opening, 'slots': slots, 'binding_hints': hints, 'conversions': changes,
                  'local_ids': {'characters': ids, 'items': items, 'scenes': rooms}}
