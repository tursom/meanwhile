"""Compile declarative modules into a closed, serializable registry for one timeline."""

from copy import deepcopy
from graphlib import TopologicalSorter
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from property_types import Audience, Importance, Label, Unit
from .values import capabilities, resolve_value


Namespace = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*$', max_length=32)]
Version = Annotated[str, Field(pattern=r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$', max_length=32)]
Qualified = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$', max_length=81)]
Alias = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')]
Endpoint = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]*\.[A-Z][a-zA-Z0-9_]{0,47}$', max_length=81)]
GROUPS = ('types', 'properties', 'components', 'nodes', 'edges')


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


class PropertyDefinition(Strict):
    type: Qualified
    label: Label
    audience: Audience = 'hidden'
    importance: Importance = 'normal'
    unit: Unit | None = None


class Component(Strict):
    properties: dict[Alias, Qualified] = Field(min_length=1, max_length=32)


class Node(Strict):
    properties: dict[Alias, Qualified] = Field(default_factory=dict, max_length=24)


class Edge(Node):
    source: Endpoint
    target: Endpoint
    unique: bool = True
    allow_self: bool = False


class Definitions(Strict):
    types: dict[Qualified, ValueType] = Field(default_factory=dict, max_length=64)
    properties: dict[Qualified, PropertyDefinition] = Field(default_factory=dict, max_length=128)
    components: dict[Qualified, Component] = Field(default_factory=dict, max_length=64)
    nodes: dict[Qualified, Node] = Field(default_factory=dict, max_length=64)
    edges: dict[Qualified, Edge] = Field(default_factory=dict, max_length=64)


class Package(Strict):
    ir: Literal['story.types/1']
    id: Namespace
    version: Version
    requires: dict[Namespace, Version] = Field(default_factory=dict, max_length=16)
    definitions: Definitions

    @model_validator(mode='after')
    def check_id(self):
        if self.id in ('core', 'std', 'local', 'graph', 'world', 'story'):
            raise ValueError('类型包使用了保留命名空间')
        return self


class TypeRegistry:
    def __init__(self, definitions):
        self.data = definitions

    def install(self, packages):
        by_id = {p.id: p for p in packages}
        if len(by_id) != len(packages):
            raise ValueError('重复类型包')
        for p in packages:
            for name, version in p.requires.items():
                if name not in by_id or by_id[name].version != version:
                    raise ValueError(f'{p.id} 需要类型包 {name} {version}')
        for key in TopologicalSorter({k: sorted(p.requires) for k, p in sorted(by_id.items())}).static_order():
            p = by_id[key]
            self.declare(p.definitions, p.id, requires=p.requires)
            self.data['modules'][p.id] = {'version': p.version, 'requires': p.requires}
        return self.data

    def declare(self, definitions, namespace='local', *, requires=None):
        # Do not publish a partial declaration when the last dependency fails.
        previous = self.data
        self.data = {group: table.copy() for group, table in previous.items()}
        try:
            self._declare(definitions, namespace, requires)
        except Exception:
            self.data = previous
            raise
        previous.update(self.data)
        self.data = previous
        return previous

    def _declare(self, definitions, namespace, requires):
        block = definitions if isinstance(definitions, Definitions) else Definitions.model_validate(definitions)
        data = self.data
        names = {key for group in (*GROUPS, 'structs') for key in data[group]}
        native = {k.partition('.')[0] for k in data['structs']} | {'core', 'std'}
        if namespace in native:
            raise ValueError(f'保留命名空间 {namespace}')
        for group in GROUPS:
            for key in getattr(block, group):
                if not key.startswith(namespace + '.') or key in names:
                    raise ValueError(f'命名空间错误或重复定义：{key}')
                names.add(key)
        if len(names) > 1024:
            raise ValueError('类型注册表已满')

        def dependency(key):
            module = key.partition('.')[0]
            if requires is not None and module not in native | {namespace} | requires.keys():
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
            data['properties'][key] = field.model_dump()
        for group in ('components', 'nodes', 'edges'):
            for key, obj in getattr(block, group).items():
                for ref in obj.properties.values():
                    dependency(ref)
                    if ref not in data['properties']:
                        raise ValueError(f'未声明属性：{ref}')
                if group == 'edges':
                    for endpoint in (obj.source, obj.target):
                        if endpoint not in ('core.Character', 'core.Scene', 'core.Item', 'core.Facility', 'core.Event'):
                            dependency(endpoint)
                            if endpoint not in data['nodes']:
                                raise ValueError(f'未知节点类型：{endpoint}')
                data[group][key] = obj.model_dump()

    def graph_schema(self):
        result = {}
        for group in ('nodes', 'edges'):
            for name, definition in self.data[group].items():
                record = deepcopy(definition)
                fields = {key: self.data['properties'][ref] for key, ref in record.pop('properties').items()}
                result.setdefault(group[:-1] + '_types', {})[name] = {**record, 'fields': fields}
        return result
