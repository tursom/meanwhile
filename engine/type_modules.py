"""Connect the native schema, pinned packages and branch-local declarations."""

from copy import deepcopy
from functools import lru_cache
from graphlib import TopologicalSorter
import json
import re

import composition
import contracts
import stdlib as library
from type_system.capabilities import fields_for
from type_system.graph import EDGE_SIGNATURES, edge_types, node_types
from type_system.registry import (GROUPS, Archetype, Component, Edge, Node, Package, PropertyDefinition,
                                  Struct, TypeRegistry, ValueType, digest)
from type_system.values import PRIMITIVES, adjust_value, capabilities, resolve_value, validate_value


def builtin_definitions(*, stdlib=None):
    modules = library.select(stdlib)
    return deepcopy(_builtins(contracts.for_modules(modules)))


@lru_cache(maxsize=16)
def _builtins(rules):
    data = {group: {} for group in GROUPS}
    data.update(modules={}, structs={}, archetypes={'core.Entity': Archetype().model_dump()},
                stdlib={name: library.VERSION for name in rules.modules})
    data['types'].update(deepcopy(PRIMITIVES))
    for key, spec in rules.types.items():
        record = spec.model_dump(mode='json', exclude_none=True, exclude_defaults=True)
        if spec.type == 'Struct':
            data['structs'][key] = record
        elif key in PRIMITIVES:
            raise ValueError(f'原生声明与基础类型重复：{key}')
        else:
            data['types'][key] = record
    data['properties'] = {key: prop.model_dump() for key, prop in rules.catalogue.properties.items()}
    packages = [Package.model_validate(raw) for raw in library.packages(rules.modules)]
    return TypeRegistry(data).install(packages, official=True)


def install_graph(state):
    graph = state['graph']
    schema = TypeRegistry(state['definitions']).graph_schema()
    for group, declarations in schema.items():
        for name, obj in declarations.items():
            if name in graph[group] and graph[group][name] != obj:
                raise ValueError(f'图类型重名：{name}')
            graph[group][name] = obj


def _exists(state, owner):
    if owner == 'world':
        return True
    kind, _, name = owner.partition(':')
    if kind in ('node', 'edge'):
        return name in state['graph'][kind + 's']
    return kind in ('character', 'relationship', 'item', 'scene', 'passage') and name in state[kind + 's']


def remove_orphans(state):
    for ref in list(state['components']):
        if not _exists(state, ref):
            del state['components'][ref]


def extension_field(definitions, entry):
    if 'property' not in entry:
        return entry
    key = entry['property']
    field = definitions['properties'].get(key)
    if field is None:
        raise ValueError(f'未注册属性：{key}')
    return field


def validate_property(state, owner, field, value):
    audience = field['audience']
    if audience in ('source', 'target', 'endpoints') and not owner.startswith(('edge:', 'relationship:')):
        raise ValueError('只有边支持端点可见性')
    if audience == 'self' and not owner.startswith(('character:', 'intimacy:', 'item:')):
        if not composition.is_part(state, owner):
            raise ValueError('self 需要人物、持有物或组合部件')
    if owner.startswith('intimacy:') and audience not in ('hidden', 'self'):
        raise ValueError('私密扩展不能公开')
    # Inline declarations have a typed Pydantic value contract of their own.
    if 'value' not in field:
        validate_value(resolve_value(state['definitions'], field['type']), value, state=state)


@lru_cache(maxsize=32)
def _check_registry(encoded):
    # Cache only immutable input and a successful check, never a mutable snapshot.
    data = json.loads(encoded)
    native = builtin_definitions(stdlib=library.pinned(data))
    groups = (*GROUPS, 'structs', 'archetypes', 'modules')
    reserved = {'core', 'std', 'composition', *library.MODULES}
    for group in groups:
        pinned = {name: spec for name, spec in data[group].items()
                  if name.partition('.')[0] in reserved or name in native[group]}
        if digest(pinned) != digest(native[group]):
            raise ValueError(f'不能删除或改写原生定义：{group}')
    declarations = (*GROUPS, 'structs', 'archetypes')
    if len({name for group in declarations for name in data[group]}) != sum(len(data[group]) for group in declarations):
        raise ValueError('类型注册表存在重复 ID')
    references = {}
    for name, spec in data['types'].items():
        if not isinstance(spec, dict) or not isinstance(spec.get('type'), str):
            raise ValueError(f'类型定义无效：{name}')
        if spec['type'] == 'Reference' and name not in native['types']:
            references[name] = ValueType.model_validate({k: spec[k] for k in ('base', 'operations') if k in spec})
            continue
        if 'base' in spec:
            parent = resolve_value(data, spec['base'])
            if parent['type'] != spec['type'] or not set(spec.get('operations', ['set'])) <= capabilities(parent):
                raise ValueError(f'非法基类或操作：{name}')
    # Replay only reference declarations, starting from trusted native targets.
    compiled = native['types']
    for name in TopologicalSorter({k: [v.base] for k, v in references.items()}).static_order():
        if name in references:
            compiled[name] = references[name].compile(compiled)
            if compiled[name] != data['types'][name]:
                raise ValueError(f'非法引用类型：{name}')
    for field in data['properties'].values():
        prop = PropertyDefinition.model_validate(field)
        spec = resolve_value(data, prop.type)
        if prop.lifecycle:
            prop.lifecycle.check_type(spec)
    for group, model in [('components', Component), ('nodes', Node), ('edges', Edge)]:
        for name, obj in data[group].items():
            spec = model.model_validate(obj)
            if set(spec.properties.values()) - data['properties'].keys():
                raise ValueError(f'{name} 存在未定义属性')
            if group == 'nodes':
                _validate_slots(data, name, spec)
            for ref in obj['properties'].values():
                life = data['properties'][ref].get('lifecycle')
                if life and not isinstance(life['on_expire'], dict):
                    raise ValueError(f'{name} 必填属性须指定 reset')
    for name, raw in data['structs'].items():
        if name not in native['structs']:
            Struct.model_validate(raw).validate_properties(data)
    for name, raw in data['archetypes'].items():
        archetype = Archetype.model_validate(raw)
        fields_for(archetype.capabilities, data['stdlib'])
        archetype.validate_components(data)
        _validate_slots(data, name, archetype)


def _validate_slots(data, name, spec):
    namespace = name.partition('.')[0]
    spec.validate_slots(data, namespace, data['modules'].get(namespace, {}).get('requires'))


def validate(state):
    definitions = state['definitions']
    if definitions.keys() != {*GROUPS, 'structs', 'modules', 'archetypes', 'stdlib'} or not all(isinstance(d, dict) for d in definitions.values()):
        raise ValueError('类型注册表不完整')
    _check_registry(json.dumps(definitions, sort_keys=True, ensure_ascii=False, allow_nan=False))
    schema = TypeRegistry(definitions).graph_schema()
    for group in ('node_types', 'edge_types'):
        records = schema.get(group, {})
        for key in state['graph'][group]:
            if not key.startswith('graph.') and key not in records:
                raise ValueError(f'未注册的限定类型：{key}')
            if group == 'node_types' and definitions['nodes'].get(key, {}).get('role') != 'part':
                if any(f['audience'] == 'self' for f in state['graph'][group][key]['fields'].values()):
                    raise ValueError(f'{key} 非部件节点不支持 self')
        for name, record in records.items():
            if state['graph'][group].get(name) != record:
                raise ValueError(f'不能删除或改写已注册的图类型：{name}')
    if len(state['components']) > 4096:
        raise ValueError('组件主体过多')
    for owner, attached in state['components'].items():
        if not _exists(state, owner) or not isinstance(attached, dict) or not 1 <= len(attached) <= 32:
            raise ValueError(f'无效组件主体或数量：{owner}')
        for key, values in attached.items():
            component = definitions['components'].get(key)
            if not component or not isinstance(values, dict) or values.keys() != component['properties'].keys():
                raise ValueError(f'未定义组件或属性不匹配：{key}')
            for alias, prop in component['properties'].items():
                field = definitions['properties'][prop]
                validate_property(state, owner, field, values[alias])


def edit_property(definitions, field, value, edit):
    spec = resolve_value(definitions, field['type'])
    if isinstance(edit, dict) and len(edit) == 1 and edit.keys() <= {'increase', 'decrease'}:
        op, amount = next(iter(edit.items()))
        if type(amount) is not int or amount <= 0:
            raise ValueError('属性增减量须为正整数')
        delta = amount if op == 'increase' else -amount
        return adjust_value(spec, value, delta, clamp=False)
    if 'set' not in capabilities(spec):
        raise ValueError('此属性不允许直接设置')
    validate_value(spec, edit)
    return edit


def apply_components(state, edits, effects):
    definitions = state['definitions']
    computed = {(row['actor'], row['field']) for row in effects}
    for owner, changes in edits.items():
        if not _exists(state, owner) or not isinstance(changes, dict) or not changes:
            raise ValueError(f'无效组件变更：{owner}')
        attached = state['components'].setdefault(owner, {})
        for key, patch in changes.items():
            if key not in definitions['components']:
                raise ValueError(f'未声明组件：{key}')
            fields = definitions['components'][key]['properties']
            if patch is None:
                if key not in attached or any((owner, key + '.' + alias) in computed for alias in fields):
                    raise ValueError('不能移除不存在或已结算的组件')
                del attached[key]
                continue
            if not isinstance(patch, dict) or not patch or patch.keys() - fields.keys():
                raise ValueError(f'无效属性变更：{key}')
            if key not in attached:
                attached[key] = deepcopy(patch)
                continue
            for alias, value in patch.items():
                if (owner, key + '.' + alias) in computed:
                    raise ValueError(f'{key}.{alias} 已由规则包结算')
                field = definitions['properties'][fields[alias]]
                attached[key][alias] = edit_property(definitions, field, attached[key][alias], value)
        if not attached:
            del state['components'][owner]


def reflect(state):
    data = state['definitions']
    entries = {}
    native = data['structs'].keys() | data['types'].keys()

    def add(name, kind, definition, refs=(), caps=()):
        entries[name] = {'kind': kind, 'definition': deepcopy(definition), 'capabilities': sorted(caps),
                         'dependencies': sorted(set(refs)), 'usages': []}

    for name, spec in data['types'].items():
        add(name, 'type', spec, [spec['base']] if 'base' in spec else [], capabilities(spec))
    for name, spec in data['structs'].items():
        refs = [key for decl in spec['fields'].values() for key in re.findall(r'\w+\.\w+', decl) if key in native]
        refs.extend(spec.get('properties', {}).values())
        add(name, 'struct', spec, refs)
    for name, prop in data['properties'].items():
        add(name, 'property', prop, [prop['type']])
    for name in sorted(node_types(data['stdlib'])):
        if name not in entries:
            add(name, 'node', {'intrinsic': True})
    for name in sorted(edge_types(data['stdlib'])):
        _, sources, target = EDGE_SIGNATURES[name]
        add(name, 'edge', {'intrinsic': True, 'sources': list(sources), 'target': target}, [*sources, target])
    add(composition.HAS_PART, 'edge', {'intrinsic': True, 'source': {'declares': 'slots'},
                                      'target': {'role': 'part'}, 'fields': {'slot': composition.SLOT_FIELD}})
    for name, capability in library.capabilities(data['stdlib']):
        if name not in entries:
            fields = {key: kind for key, (kind, _) in capability.fields.items()}
            refs = [key for decl in fields.values() for key in re.findall(r'\w+\.\w+', decl) if key in native]
            add(name, 'capability', {'fields': fields, 'requires': list(capability.requires)}, [*refs, *capability.requires])
    def accepted(spec):
        return [ref for slot in spec.get('slots', {}).values() for ref in slot['accepts']]

    for name, spec in data['archetypes'].items():
        add(name, 'archetype', spec, [*spec['capabilities'], *spec['components'], *accepted(spec)])
    for group in ('nodes', 'edges', 'components'):
        for name, definition in data[group].items():
            refs = [*definition['properties'].values(), *accepted(definition)]
            if group == 'edges':
                refs.extend(definition[side] for side in ('source', 'target'))
            add(name, group[:-1], definition, refs)
    for group in ('node_types', 'edge_types'):
        for key, definition in state['graph'][group].items():
            if key not in entries:
                refs = [f['type'] for f in definition['fields'].values()]
                if group == 'edge_types':
                    refs.extend(definition[side] for side in ('source', 'target'))
                add(key, group.split('_')[0], definition, refs)
    for name, entry in sorted(entries.items()):
        for dependency in entry['dependencies']:
            if dependency in entries:
                entries[dependency]['usages'].append(name)
    return {'digest': digest(entries), 'entries': entries}
