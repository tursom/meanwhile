"""Connect the native schema, pinned packages and branch-local declarations."""

from copy import deepcopy
from functools import lru_cache
import json
import re

from contracts import RULES
from type_system.registry import GROUPS, Component, Edge, Node, PropertyDefinition, TypeRegistry, digest
from type_system.values import PRIMITIVES, adjust_value, capabilities, resolve_value, validate_value


def builtin_definitions():
    data = {group: {} for group in GROUPS}
    data.update(modules={}, structs={})
    data['types'].update(deepcopy(PRIMITIVES))
    for key, spec in RULES.types.items():
        record = spec.model_dump(mode='json', exclude_none=True, exclude_defaults=True)
        if spec.type == 'Struct':
            data['structs'][key] = record
        elif key not in PRIMITIVES:
            data['types'][key] = record
    return data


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
    return kind in ('character', 'relationship', 'item', 'scene') and name in state[kind + 's']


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


def validate_property(definitions, owner, field, value):
    audience = field['audience']
    if audience in ('source', 'target', 'endpoints') and not owner.startswith(('edge:', 'relationship:')):
        raise ValueError('只有边支持端点可见性')
    if audience == 'self' and not owner.startswith(('character:', 'intimacy:', 'item:')):
        raise ValueError('self 需要人物或持有物')
    if owner.startswith('intimacy:') and audience not in ('hidden', 'self'):
        raise ValueError('私密扩展不能公开')
    # Inline declarations have a typed Pydantic value contract of their own.
    if 'value' not in field:
        validate_value(resolve_value(definitions, field['type']), value)


@lru_cache(maxsize=32)
def _check_registry(encoded):
    # Cache only immutable input and a successful check, never a mutable snapshot.
    data = json.loads(encoded)
    if len({name for group in (*GROUPS, 'structs') for name in data[group]}) != sum(
            len(data[group]) for group in (*GROUPS, 'structs')):
        raise ValueError('类型注册表存在重复 ID')
    for name, spec in data['types'].items():
        if not isinstance(spec, dict) or not isinstance(spec.get('type'), str):
            raise ValueError(f'类型定义无效：{name}')
        if 'base' in spec:
            parent = resolve_value(data, spec['base'])
            if parent['type'] != spec['type'] or not set(spec.get('operations', ['set'])) <= capabilities(parent):
                raise ValueError(f'非法基类或操作：{name}')
    for field in data['properties'].values():
        resolve_value(data, PropertyDefinition.model_validate(field).type)
    for group, model in [('components', Component), ('nodes', Node), ('edges', Edge)]:
        for name, obj in data[group].items():
            if set(model.model_validate(obj).properties.values()) - data['properties'].keys():
                raise ValueError(f'{name} 存在未定义属性')


def validate(state):
    definitions = state['definitions']
    if definitions.keys() != {*GROUPS, 'structs', 'modules'} or not all(isinstance(d, dict) for d in definitions.values()):
        raise ValueError('类型注册表不完整')
    _check_registry(json.dumps(definitions, sort_keys=True, ensure_ascii=False, allow_nan=False))
    schema = TypeRegistry(definitions).graph_schema()
    for group in ('node_types', 'edge_types'):
        records = schema.get(group, {})
        for key in state['graph'][group]:
            if not key.startswith('graph.') and key not in records:
                raise ValueError(f'未注册的限定类型：{key}')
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
                validate_property(definitions, owner, field, values[alias])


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
        add(name, 'struct', spec, refs)
    for name, prop in data['properties'].items():
        add(name, 'property', prop, [prop['type']])
    for group in ('nodes', 'edges', 'components'):
        for name, definition in data[group].items():
            refs = list(definition['properties'].values())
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
    return {'digest': digest(data), 'entries': entries}
