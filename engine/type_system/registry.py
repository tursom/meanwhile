"""Compile declarative modules into a closed, serializable registry for one timeline."""

from copy import deepcopy
from graphlib import TopologicalSorter
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from property_types import Audience, Importance, Label, Unit
from .capabilities import fields_for
from .graph import node_types
from .values import capabilities, resolve_value, validate_value


Namespace = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*$', max_length=32)]
Version = Annotated[str, Field(pattern=r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$', max_length=32)]
Qualified = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$', max_length=81)]
Alias = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')]
Endpoint = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*\.[A-Z][a-zA-Z0-9_]{0,47}$', max_length=81)]
GROUPS = ('types', 'properties', 'components', 'nodes', 'edges')
DECLARATIONS = (*GROUPS, 'structs', 'archetypes')
RESERVED = {'core', 'std', 'local', 'graph', 'world', 'story', 'composition'}


def digest(obj):
    data = json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


class ValueType(Strict):
    base: Qualified
    min: int | None = None
    max: int | None = None
    capacity: int | None = None
    places: int | None = Field(default=None, ge=1, le=12)
    values: list[Label] | None = Field(default=None, min_length=1, max_length=64)
    operations: list[Literal['set', 'increase', 'decrease']] | None = Field(default=None, max_length=3)

    def compile(self, types):
        parent = resolve_value({'types': types}, self.base)
        fields = self.model_dump(exclude_none=True)
        kind = parent['type']
        allowed = {'Integer': {'min', 'max'}, 'Bounded': {'min', 'max'}, 'Decimal': {'min', 'max', 'places'},
                   'Resource': {'min', 'capacity'}, 'Enum': {'values'}}.get(kind, set())
        if fields.keys() - {'base', 'operations'} - allowed:
            raise ValueError(f'{self.base} 不接受这些约束')
        if self.operations is not None:
            if len(set(self.operations)) != len(self.operations) or not set(self.operations) <= capabilities(parent):
                raise ValueError('不能扩大基类操作权限或重复声明操作')
        if self.values and (len(set(self.values)) != len(self.values) or
                            (parent.get('values') and not set(self.values) <= set(parent['values']))):
            raise ValueError('枚举选项重复或超出基类范围')
        if self.min is not None and parent.get('min') is not None and self.min < parent['min']:
            raise ValueError('不能降低基类下限')
        if self.max is not None and parent.get('max') is not None and self.max > parent['max']:
            raise ValueError('不能提高基类上限')
        if self.places is not None and self.base != 'core.Decimal' and self.places > parent.get('places', 2):
            raise ValueError('不能扩大基类的小数位数')
        spec = {**parent, **fields}
        if spec.get('min') is not None and spec.get('max') is not None and spec['min'] > spec['max']:
            raise ValueError('类型范围无效')
        if kind == 'Resource' and spec['capacity'] <= spec['min']:
            raise ValueError('资源容量无效')
        if kind == 'Enum' and not spec.get('values'):
            raise ValueError('枚举需要选项')
        return spec


Scalar = str | int | bool


class Equals(Strict):
    equals: Scalar


class Reset(Strict):
    reset: Scalar


class PropertyLife(Strict):
    turns: int | None = Field(default=None, gt=0)
    minutes: int | None = Field(default=None, gt=0)
    when: Equals | None = None
    on_expire: Literal['clear', 'remove'] | Reset
    refresh: Literal['write', 'once'] = 'write'

    @model_validator(mode='after')
    def check_clock(self):
        if (self.turns is None) == (self.minutes is None):
            raise ValueError('属性期限须选择 turns 或 minutes 之一')
        return self

    def check_type(self, spec, *, binding=None):
        if self.when:
            validate_value(spec, self.when.equals)
        if isinstance(self.on_expire, Reset):
            if spec['type'] == 'Reference':
                raise ValueError('属性过期不能生成引用')
            validate_value(spec, self.on_expire.reset)
        elif binding is not None and (self.on_expire, binding) not in {('clear', 'optional'), ('remove', 'extension')}:
            raise ValueError('clear 仅适用于可空字段，remove 仅适用于扩展；必填属性须指定 reset')


class PropertyDefinition(Strict):
    type: Qualified
    label: Label
    audience: Audience = 'hidden'
    importance: Importance = 'normal'
    unit: Unit | None = None
    lifecycle: PropertyLife | None = Field(default=None, exclude_if=lambda value: value is None)


class Component(Strict):
    properties: dict[Alias, Qualified] = Field(min_length=1, max_length=32)


class Struct(Component):
    """Compiled package struct, not an input contract for snapshot fields."""
    type: Literal['Struct']
    fields: dict[Alias, Qualified] = Field(min_length=1, max_length=32)

    def validate_properties(self, data):
        if self.fields != _field_types(data, self.properties):
            raise ValueError('结构体字段与属性类型不匹配')


def _field_types(data, properties, group='structs', *, part=False):
    fields = {}
    for alias, ref in properties.items():
        prop = data['properties'].get(ref)
        if prop is None:
            raise ValueError(f'未声明属性：{ref}')
        spec = resolve_value(data, prop['type'])
        if group in ('nodes', 'edges'):
            if spec['type'] not in ('Integer', 'Bounded', 'Boolean', 'Text', 'Decimal', 'Enum', 'Reference'):
                raise ValueError(f'图属性只支持标量类型：{ref}')
            if ((prop['audience'] == 'self' and not part) or
                    (group == 'nodes' and prop['audience'] in ('source', 'target', 'endpoints'))):
                raise ValueError(f'图属性可见范围不适用：{ref}')
        if prop.get('lifecycle'):
            PropertyLife.model_validate(prop['lifecycle']).check_type(spec, binding='required')
        fields[alias] = prop['type']
    return fields


def _expand(data, obj, dependency):
    properties = {}
    for alias, ref in obj.properties.items():
        if ref in data['structs']:
            dependency(ref)
            if ref.partition('.')[0] in ('core', 'std'):
                raise ValueError(f'不能展开原生结构体：{ref}')
            nested = Struct.model_validate(data['structs'][ref])
            nested.validate_properties(data)
            fields = {f'{alias}_{key}': prop for key, prop in nested.properties.items()}
        else:
            fields = {alias: ref}
        for key, prop in fields.items():
            if key in properties:
                raise ValueError(f'展开后字段重名：{key}')
            dependency(prop)
            properties[key] = prop
    # Reapply the destination's alias and field-count limits after expansion.
    return type(obj).model_validate({**obj.model_dump(), 'properties': properties})


class Slot(Strict):
    label: Label
    accepts: list[Qualified] = Field(min_length=1, max_length=64)
    exposure: Literal['self', 'observable'] = 'self'

    @model_validator(mode='after')
    def distinct(self):
        if len(set(self.accepts)) != len(self.accepts):
            raise ValueError('槽位部件类型重复')
        return self


class Slotted(Strict):
    slots: dict[Alias, Slot] = Field(default_factory=dict, max_length=64, exclude_if=lambda v: not v)

    def validate_slots(self, data, namespace, requires=None):
        for key, slot in self.slots.items():
            for ref in slot.accepts:
                if requires is not None and ref.partition('.')[0] not in {namespace, *requires}:
                    raise ValueError(f'槽位 {key} 引用了未声明依赖的部件：{ref}')
                if data['nodes'].get(ref, {}).get('role') != 'part':
                    raise ValueError(f'槽位 {key} 需要已声明的部件类型：{ref}')


class GraphFields(Strict):
    properties: dict[Alias, Qualified] = Field(default_factory=dict, max_length=24)


class Node(GraphFields, Slotted):
    role: Literal['part'] | None = Field(default=None, exclude_if=lambda v: v is None)


class Edge(GraphFields):
    source: Endpoint
    target: Endpoint
    unique: bool = True
    allow_self: bool = False


class Archetype(Slotted):
    capabilities: list[Qualified] = Field(default_factory=list, max_length=64)
    components: dict[Qualified, dict[Alias, JsonValue]] = Field(default_factory=dict, max_length=32)

    @model_validator(mode='after')
    def check(self):
        fields_for(self.capabilities)
        return self

    def validate_components(self, data):
        for name, values in self.components.items():
            spec = data['components'].get(name)
            if not spec or values.keys() != spec['properties'].keys():
                raise ValueError(f'原型组件未声明或字段不匹配：{name}')
            for key, prop in spec['properties'].items():
                field = data['properties'][prop]
                validate_value(resolve_value(data, field['type']), values[key])


class Definitions(Strict):
    types: dict[Qualified, ValueType] = Field(default_factory=dict, max_length=64)
    properties: dict[Qualified, PropertyDefinition] = Field(default_factory=dict, max_length=128)
    structs: dict[Qualified, Component] = Field(default_factory=dict, max_length=64, exclude_if=lambda v: not v)
    components: dict[Qualified, Component] = Field(default_factory=dict, max_length=64)
    nodes: dict[Qualified, Node] = Field(default_factory=dict, max_length=64)
    edges: dict[Qualified, Edge] = Field(default_factory=dict, max_length=64)
    archetypes: dict[Qualified, Archetype] = Field(default_factory=dict, max_length=64, exclude_if=lambda v: not v)


class Package(Strict):
    ir: Literal['story.types/1']
    id: Namespace
    version: Version
    requires: dict[Namespace, Version] = Field(default_factory=dict, max_length=16)
    definitions: Definitions
    archetypes: dict[Qualified, Archetype] = Field(default_factory=dict, max_length=64, exclude_if=lambda v: not v)

    @model_validator(mode='after')
    def check_id(self):
        if self.id in RESERVED:
            raise ValueError('类型包使用了保留命名空间')
        if any(not key.startswith(self.id + '.') for key in self.archetypes):
            raise ValueError('原型命名空间错误')
        return self


class TypeRegistry:
    def __init__(self, definitions):
        self.data = definitions

    def _stage(self):
        # Declarations only add records. Publish the tables together after validation.
        return TypeRegistry({group: table.copy() for group, table in self.data.items()})

    def _check_namespace(self, namespace, *, official=False):
        from stdlib import MODULES

        reserved = namespace in MODULES or namespace in self.data.get('stdlib', {})
        if namespace in {'core', 'std', 'graph', 'composition'} or (reserved and not official):
            raise ValueError(f'保留命名空间 {namespace}')
        if namespace in self.data['modules']:
            raise ValueError(f'重复类型包：{namespace}')

    def install(self, packages, *, official=False):
        by_id = {p.id: p for p in packages}
        if len(by_id) != len(packages):
            raise ValueError('重复类型包')
        pinned = self.data.get('stdlib', {})
        for p in packages:
            self._check_namespace(p.id, official=official)
            if p.id in pinned and pinned[p.id] != p.version:
                raise ValueError(f'标准库版本冲突：{p.id}')
            for name, version in p.requires.items():
                actual = (by_id[name].version if name in by_id else
                          self.data['modules'].get(name, {}).get('version', pinned.get(name)))
                if actual != version:
                    raise ValueError(f'{p.id} 需要类型包 {name} {version}')
        staged = self._stage()
        order = TopologicalSorter({k: sorted(p.requires.keys() & by_id.keys()) for k, p in sorted(by_id.items())})
        for key in order.static_order():
            p = by_id[key]
            staged._declare(p.definitions, p.id, p.requires)
            staged._install_archetypes(p.archetypes, p.id, p.requires)
            staged.data['modules'][p.id] = {'version': p.version, 'requires': p.requires.copy()}
        self.data.update(staged.data)
        return self.data

    def install_archetypes(self, archetypes, namespace, *, requires=None):
        self._check_namespace(namespace)
        self._install_archetypes(archetypes, namespace, requires)

    def _install_archetypes(self, archetypes, namespace, requires):
        definitions = {}
        for name, spec in archetypes.items():
            if not name.startswith(namespace + '.') or any(name in self.data[g] for g in DECLARATIONS):
                raise ValueError(f'原型命名空间错误或重复定义：{name}')
            if requires is not None and any(k.split('.')[0] not in {namespace, *requires} for k in spec.components):
                raise ValueError(f'{name} 引用了未声明依赖的组件')
            spec.validate_components(self.data)
            spec.validate_slots(self.data, namespace, requires)
            definitions[name] = spec.model_dump()
        if sum(len(self.data[g]) for g in DECLARATIONS) + len(definitions) > 1024:
            raise ValueError('类型注册表已满')
        self.data['archetypes'].update(definitions)

    def declare(self, definitions, namespace='local', *, requires=None):
        self._check_namespace(namespace)
        staged = self._stage()
        staged._declare(definitions, namespace, requires)
        self.data.update(staged.data)
        return self.data

    def _declare(self, definitions, namespace, requires):
        block = definitions if isinstance(definitions, Definitions) else Definitions.model_validate(definitions)
        data = self.data
        names = {key for group in DECLARATIONS for key in data[group]}
        for group in (*GROUPS, 'structs'):
            for key in getattr(block, group):
                if not key.startswith(namespace + '.') or key in names:
                    raise ValueError(f'命名空间错误或重复定义：{key}')
                names.add(key)
        if len(names) > 1024:
            raise ValueError('类型注册表已满')

        def dependency(key):
            module = key.partition('.')[0]
            if requires is not None and module not in {'core', 'std', namespace} and module not in requires:
                raise ValueError(f'未声明类型包依赖：{module}')

        types = data['types']
        order = TopologicalSorter({k: [v.base] for k, v in block.types.items()})
        for key in order.static_order():
            if key in block.types:
                definition = block.types[key]
                dependency(definition.base)
                types[key] = definition.compile(types)
        for key, field in block.properties.items():
            dependency(field.type)
            spec = resolve_value(data, field.type)
            if spec['type'] == 'Enum' and not spec.get('values'):
                raise ValueError('枚举必须先声明选项')
            if field.lifecycle:
                field.lifecycle.check_type(spec)
                if field.lifecycle.on_expire == 'clear':
                    raise ValueError('注册属性不可空，请使用 reset 或 remove')
            data['properties'][key] = field.model_dump()
        order = TopologicalSorter({key: [ref for ref in obj.properties.values() if ref in block.structs]
                                   for key, obj in block.structs.items()})
        for key in order.static_order():
            obj = _expand(data, block.structs[key], dependency)
            data['structs'][key] = {'type': 'Struct', 'fields': _field_types(data, obj.properties),
                                    'properties': obj.properties}
        for group in ('components', 'nodes', 'edges'):
            for key, definition in getattr(block, group).items():
                obj = _expand(data, definition, dependency)
                _field_types(data, obj.properties, group, part=group == 'nodes' and obj.role == 'part')
                if group == 'edges':
                    for endpoint in (obj.source, obj.target):
                        if endpoint not in node_types(data['stdlib']):
                            dependency(endpoint)
                            if endpoint not in data['nodes']:
                                raise ValueError(f'未知节点类型：{endpoint}')
                data[group][key] = obj.model_dump()
        # Link after all node declarations: recursive types and forward references are legal.
        for node in block.nodes.values():
            node.validate_slots(data, namespace, requires)
        self._install_archetypes(block.archetypes, namespace, requires)

    def graph_schema(self):
        result = {}
        for group in ('nodes', 'edges'):
            for name, definition in self.data[group].items():
                record = deepcopy(definition)
                if group == 'nodes':
                    # Composition metadata lives in the pinned registry, not in editable graph.* types.
                    record.pop('role', None)
                    record.pop('slots', None)
                fields = {key: self.data['properties'][ref] for key, ref in record.pop('properties').items()}
                result.setdefault(group[:-1] + '_types', {})[name] = {**record, 'fields': fields}
        return result
