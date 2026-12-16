"""Compile a declarative type catalogue into strict snapshot and partial turn contracts."""

import hashlib
import json
from functools import cached_property, lru_cache
from pathlib import Path
from threading import RLock
from typing import Annotated, Literal

from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, JsonValue, MISSING, PlainSerializer, RootModel,
                      ValidationInfo, create_model, field_validator, model_validator)
from typing_extensions import TypedDict

from worldgraph import GraphData, GraphEdits, Transmission
from domains.lifecycle import DetailEdits, Details, EntityLife, Key, Lifecycle, Tracking
from timers import PendingTimers, TimerEdits
from action_contract import Actions, Generation, Outcome, Rewrites
from clothing import Attire, Garment
from author_contract import AuthorState, Value as StatusValue
from narrative import Narration, RecordedNarration
from simulation import SimulationEdits
from domains.rulebook import validate_bundle
from property_types import GROUPS, Audience, Importance, Label, Unit
import stdlib
from stdlib.std import TYPES as STANDARD_TYPES
from core import TYPES as CORE_TYPES, VERSION
from type_system.capabilities import fields_for
from type_system.expressions import is_optional, parse_type, unwrap_optional
from type_system.registry import Alias, PropertyDefinition, Qualified
from view_ir import LocalWidget
from type_system.values import validate_value


def source_digest():
    """Fingerprint on-disk type system sources independently of the loaded IR."""
    root = Path(__file__).resolve().parent
    files = [root / name for name in ('contracts.py', 'property_types.py', 'properties.py', 'worldgraph.py',
                                      'type_modules.py', 'observation.py', 'timers.py',
                                      'domains/property_lifecycle.py', 'domains/lifecycle.py', 'runtime/lifecycle.py',
                                      'action_contract.py', 'clothing.py', 'generations.py', 'relation_constraints.py', 'rewrite_index.py',
                                      'rewriting.py', 'transforms.py', 'transform_ledger.py', 'transform_units.py')]
    files.extend(root.glob('author*.py'))
    for folder in ('compiler', 'runtime', 'domains'):
        files.extend((root / folder).glob('evolution*.py'))
    for folder in ('type_system', 'core', 'stdlib'):
        files.extend((root / folder).rglob('*.py'))
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode() + b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


SOURCE_DIGEST = source_digest()


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


class Pulse(Strict):
    clock: Qualified
    ticks: int = Field(gt=0, le=10**15)


class EventOnly(Strict):
    event_only: Literal[True]

    @field_validator('event_only', mode='before')
    @classmethod
    def boolean(cls, value):
        if value is not True:
            raise ValueError('event_only 必须为 true')
        return value


class TurnInput(Strict):
    @model_validator(mode='before')
    @classmethod
    def duration(cls, raw):
        if isinstance(raw, dict) and 'advance' in raw:
            if set(raw) - {'input', 'narration', 'advance', 'actions'}:
                raise ValueError('advance 不能混用 minutes 或原生编辑')
            return {**raw, 'minutes': 0}
        return raw


class Actor(Strict):
    @model_validator(mode='after')
    def check_components(self):
        expected = fields_for(self.capabilities)
        actual = self.model_fields_set - CORE_TYPES['core.Character']['fields'].keys()
        if 'equipment.Wearable' in self.capabilities:
            actual.discard('attire')
        if actual != expected:
            raise ValueError(f'原生能力与字段不匹配：{sorted(actual ^ expected)}')
        return self


class TextJoin(Strict):
    source: Alias
    keys: list[Alias] = Field(min_length=1)
    separator: str


class Definition(Strict):
    type: Literal['Integer', 'Bounded', 'Resource', 'Text', 'Boolean', 'Decimal',
                  'Enum', 'Flags', 'Reference', 'Struct']
    min: int | None = None
    max: int | None = None
    capacity: int | None = None
    places: int = Field(default=2, ge=1, le=12)
    fields: dict[str, str] = {}
    properties: dict[Alias, Qualified] = {}
    joins: dict[Alias, TextJoin] = {}
    formatter: Literal['money'] | None = None
    labels: dict[str, Label] = {}
    readonly: list[str] = []
    values: list[str] = []
    target: str | None = None
    operations: list[Literal['set', 'increase', 'decrease']] = ['set']
    thresholds: dict[int, str] = {}
    unit: str = ''

    @field_validator('thresholds', mode='before')
    @classmethod
    def threshold_keys(cls, thresholds):
        # JSON object keys are strings, including in catalogue.model_dump(mode='json').
        if not isinstance(thresholds, dict):
            return thresholds
        result = {}
        for key, label in thresholds.items():
            if isinstance(key, str) and str(int(key)) == key:
                key = int(key)
            if key in result:
                raise ValueError('阈值重复')
            result[key] = label
        return result

    @model_validator(mode='after')
    def check(self):
        if self.type == 'Bounded' and (self.min is None or self.max is None):
            raise ValueError('Bounded 必须设置 min 和 max')
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError('min 不能超过 max')
        if self.type == 'Resource' and (self.capacity is None or self.capacity <= (self.min or 0)):
            raise ValueError('Resource 需要有效容量')
        if self.type in ('Enum', 'Flags') and (not self.values or len(set(self.values)) != len(self.values)):
            raise ValueError('枚举值为空或重复')
        if self.type == 'Reference' and not self.target:
            raise ValueError('引用缺少目标集合')
        if self.type == 'Struct' and (not self.fields or set(self.readonly) - self.fields.keys()):
            raise ValueError('结构体字段或只读字段无效')
        if self.formatter and self.type != 'Integer':
            raise ValueError('金额格式只适用于整数')
        if self.labels and (self.type != 'Enum' or self.labels.keys() - set(self.values)):
            raise ValueError('枚举标签无效')
        if self.type != 'Struct' and (self.properties or self.joins):
            raise ValueError('只有结构体能绑定属性')
        for alias, join in self.joins.items():
            if alias in self.fields or alias not in self.properties or self.fields.get(join.source) != 'Map<core.Text,core.Text>':
                raise ValueError(f'派生文本绑定无效：{alias}')
        if set(self.operations) - {'set'} and self.type not in ('Integer', 'Bounded', 'Resource'):
            raise ValueError('只有整数和资源可以增减')
        return self


class Catalogue(Strict):
    version: Literal[VERSION]
    types: dict[Qualified, Definition]
    properties: dict[Qualified, PropertyDefinition]

    @model_validator(mode='after')
    def check_bindings(self):
        if self.properties.keys() & (self.types.keys() | PRIMITIVES.keys()):
            raise ValueError('原生属性与类型重名')
        for name, spec in self.types.items():
            for alias, ref in spec.properties.items():
                field = 'core.Text' if alias in spec.joins else spec.fields.get(alias)
                nullable = field is not None and is_optional(field)
                if nullable:
                    field = unwrap_optional(field)
                if ref not in self.properties or self.properties[ref].type != field:
                    raise ValueError(f'属性绑定无效或类型不匹配：{name}.{alias} → {ref}')
                life = self.properties[ref].lifecycle
                if life:
                    if alias in spec.joins or alias in spec.readonly:
                        raise ValueError('派生或只读属性不能声明期限')
                    from type_system.values import PRIMITIVES as values
                    life.check_type(values.get(field) or self.types[field].model_dump(),
                                    binding='optional' if nullable else 'required')
        return self


def checked(spec):
    def validate(value):
        validate_value(spec, value)
        return value
    return AfterValidator(validate)


def resource_model(name, spec):
    minimum = spec.min or 0

    @model_validator(mode='after')
    def check(self):
        # Unknown current amounts are native snapshot state, not numeric values.
        if self.current is not None:
            validate_value({'type': 'Resource', 'min': minimum, 'capacity': self.capacity},
                           {'current': self.current, 'capacity': self.capacity})
        return self

    amount = Annotated[int, Field(ge=minimum)]
    return create_model(name, __base__=Strict, __validators__={'check': check}, current=(amount | None, ...),
                        capacity=(Annotated[int, Field(gt=minimum)], spec.capacity))


Nonblank = Annotated[str, Field(pattern=r'\S')]
Clock = Annotated[str, Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')]
Delta = Annotated[int, Field(gt=0)]


class ResourceValue(TypedDict):
    __pydantic_config__ = Strict.model_config
    current: int
    capacity: int


class Invocation(TypedDict):
    __pydantic_config__ = Strict.model_config
    action: Nonblank
    actor: Nonblank


Invocations = Annotated[list[Invocation], Field(max_length=32)]


PRIMITIVES = {
    'core.Text': str, 'core.Boolean': Annotated[bool, checked({'type': 'Boolean'})],
    'core.Integer': Annotated[int, checked({'type': 'Integer'})],
    'core.Decimal': Annotated[str, checked({'type': 'Decimal'})], 'core.Enum': Nonblank,
    'std.Bounded': int, 'std.Resource': Annotated[ResourceValue, checked({'type': 'Resource'})],
    'core.Clock': Clock, 'core.JsonValue': JsonValue,
    'core.EmptyMap': Annotated[dict, Field(max_length=0)],
    'core.EmptyList': Annotated[list, Field(max_length=0)],
    'core.Absent': type(None),
}


class Increase(Strict):
    increase: Delta


class Decrease(Strict):
    decrease: Delta


def reference(target):
    def check(key: str, info: ValidationInfo):
        # References can be added in the same turn. Resolve against the merged snapshot.
        if info.context is not None and key not in info.context.get(target, {}):
            raise ValueError(f'{target} 中不存在 {key}')
        return key
    return Annotated[Nonblank, AfterValidator(check), Field(json_schema_extra={'x-target': target})]


def unique(values):
    if len(values) != len(set(values)):
        raise ValueError('标记不能重复')
    return values


ExtensionKey = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')]
ShortText = Annotated[str, Field(pattern=r'^[^\r\n\t]*\S[^\r\n\t]*$', max_length=120)]
ExtensionValue = str | int | bool | ResourceValue


class ExtensionDuration(Strict):
    remaining_minutes: Delta | None = None
    lifecycle: Lifecycle | None = None

    @model_validator(mode='after')
    def check_duration(self):
        if self.remaining_minutes and self.lifecycle:
            raise ValueError('remaining_minutes 和 lifecycle 不能同时使用')
        return self


class RegisteredExtension(ExtensionDuration):
    # The registry supplies metadata and validates the value after same-turn declarations.
    property: Qualified
    value: ExtensionValue


class Extension(ExtensionDuration):
    label: Label
    note: ShortText | None = None
    audience: Audience = 'hidden'
    importance: Importance = 'normal'


class ValueExtension(Extension):
    @model_validator(mode='after')
    def check_value(self):
        # The discriminated union has already checked the fully qualified ID.
        spec = STANDARD_TYPES.get(self.type) or {'type': self.type.split('.')[1]}
        value = self.value
        if self.type == 'std.Resource':
            spec['capacity'] = self.capacity
            value = {'current': value, 'capacity': self.capacity}
        elif self.type == 'std.Bounded':
            if self.min >= self.max:
                raise ValueError('扩展范围无效')
            spec.update(min=self.min, max=self.max)
        elif self.type == 'core.Enum':
            spec['values'] = self.values
        validate_value(spec, value)
        return self


class TextState(ValueExtension):
    type: Literal['core.Text']
    value: ShortText


class BooleanState(ValueExtension):
    type: Literal['core.Boolean']
    value: bool


class IntegerState(ValueExtension):
    type: Literal['core.Integer']
    value: int
    unit: Unit | None = None


class PercentageState(IntegerState):
    type: Literal['std.Percentage']
    value: Annotated[int, Field(ge=STANDARD_TYPES['std.Percentage']['min'], le=STANDARD_TYPES['std.Percentage']['max'])]


class ResourceState(IntegerState):
    type: Literal['std.Resource']
    capacity: Delta
    value: Annotated[int, Field(ge=0)]


class BoundedState(IntegerState):
    type: Literal['std.Bounded']
    min: int
    max: int


class EnumState(ValueExtension):
    type: Literal['core.Enum']
    values: Annotated[list[ShortText], Field(min_length=2, max_length=24), AfterValidator(unique)]
    value: ShortText


class CharacterState(Extension):
    type: Literal['core.CharacterRef']
    value: reference('characters')


class ItemState(Extension):
    type: Literal['core.ItemRef']
    value: reference('items')


ExtensionState = Annotated[TextState | BooleanState | IntegerState | BoundedState | EnumState | ResourceState | PercentageState
                           | CharacterState | ItemState, Field(discriminator='type')]
Extensions = Annotated[dict[ExtensionKey, ExtensionState | RegisteredExtension], Field(max_length=32)]


class SetValue(Strict):
    value: ExtensionValue


class SetLife(Strict):
    lifecycle: Lifecycle | None


class SetImportance(Strict):
    importance: Importance


ExtensionEdit = ExtensionState | RegisteredExtension | SetValue | SetLife | SetImportance | Increase | Decrease | None


class ExtensionEdits(RootModel[dict[ExtensionKey, ExtensionEdit]]):
    model_config = ConfigDict(strict=True)


def partial(name, fields):
    model = TypedDict(name + 'Changes', fields, total=False)
    model.__pydantic_config__ = Strict.model_config
    return model


class Contracts:
    def __init__(self, raw: dict, *, modules=stdlib.DEFAULT):
        self.modules = modules
        self.capabilities = tuple(name for name, _ in stdlib.capabilities(modules))
        self.catalogue = Catalogue.model_validate(raw)
        self.version = self.catalogue.version
        self.types = self.catalogue.types
        canonical = self.catalogue.model_dump(mode='json')
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.digest = hashlib.sha256(encoded.encode()).hexdigest()
        self.source_digest = SOURCE_DIGEST
        # An extension is flattened only within the struct that owns it.
        self._reserved = {kind: frozenset(spec.fields.keys() | spec.properties.keys() | {'payments'})
                          for kind, name in {**GROUPS, 'intimacy': 'social.Intimacy'}.items()
                          if (spec := self.types.get(name)) is not None}
        self._reserved['character'] |= {'attire'}
        self._reserved['item'] |= {'garment'}
        self.cache = {}
        self.building = set()
        self._compile_lock = RLock()
        payment = self.resolve('core.Payment')
        spatial = 'spatial' in modules
        route_step = Annotated[Nonblank, Field(json_schema_extra={'x-target': 'scenes'})]
        routes = Annotated[dict[Nonblank, list[route_step]], Field(json_schema_extra={'x-key-target': 'characters'})]
        operations = {'arrivals': (list[Nonblank] | MISSING, MISSING),
                      'advance': (Pulse | EventOnly | MISSING, MISSING),
                      'routes': (routes if spatial else PRIMITIVES['core.EmptyMap'], {}),
                      'schedule': (list[self.resolve('spatial.Task')] if spatial else PRIMITIVES['core.EmptyList'], []),
                      'timers': (TimerEdits, {}), 'actions': (Actions, []),
                      'status_values': (dict[Key, StatusValue | None], {}),
                      'view_widgets': (dict[Qualified, LocalWidget], {}),
                      'definitions': (dict[str, JsonValue], {}), 'components': (dict[str, JsonValue], {}),
                      'graph': (GraphEdits, Field(default_factory=GraphEdits)),
                      'touch': (list[Nonblank], []), 'end_scopes': (list[Key], [])}
        self.record = create_model('RecordedTurn', __base__=Strict, input=str, narration=RecordedNarration,
                                   minutes=self.resolve('std.Count'), start_clock=(Clock | None, None),
                                   invoke=(Invocations | MISSING, MISSING),
                                   narrative_blocks=(dict[str, str], {}),
                                   outcomes=(list[Outcome], []),
                                   evolution_report=(dict[str, JsonValue] | MISSING, MISSING),
                                   payment_balances=(list[self.resolve('std.Money') | None], []),
                                   payments=list[payment], changes=dict[str, JsonValue], **operations)
        self.turn = create_model('Turn', __base__=TurnInput, input=Nonblank, narration=Narration,
                                 minutes=self.resolve('std.Count'), start_clock=(Clock | None, None),
                                 invoke=(Invocations, []),
                                 simulation=(SimulationEdits | None, None),
                                 payments=(list[payment], []), changes=(self.resolve('core.Snapshot', True), {}), **operations)
        for name in self.types:
            if name not in ('core.Snapshot', 'core.Character'):
                self.resolve(name)

    def reserved_for(self, owner: str) -> frozenset[str]:
        kind = owner.partition(':')[0]
        if kind not in self._reserved:
            raise ValueError(f'未知扩展主体：{owner}')
        return self._reserved[kind]

    @cached_property
    def snapshot(self):
        return self.resolve('core.Snapshot')

    def resolve(self, name, patch=False):
        key = name, patch
        if key in self.cache:
            return self.cache[key]
        # The cached module contract is shared by concurrent saves. Only a
        # recursive call in the compiling thread indicates a cycle.
        with self._compile_lock:
            if key in self.building:
                raise ValueError(f'循环类型定义：{name}')
            if key not in self.cache:
                self.building.add(key)
                try:
                    self.cache[key] = self.compile(name, patch)
                finally:
                    self.building.remove(key)
            return self.cache[key]

    def compile(self, name, patch):
        if name == 'core.Rewrites':
            return Rewrites
        if name == 'core.Generations':
            return dict[Nonblank, Generation]
        if name == 'core.Transmission':
            return Transmission
        if name == 'core.GraphData':
            return GraphData
        if name == 'core.RulePacks':
            return Annotated[list[dict[str, JsonValue]], AfterValidator(validate_bundle)]
        if name == 'core.Tracking':
            return Tracking
        if name == 'core.Timers':
            return PendingTimers
        if name == 'core.Details':
            return DetailEdits if patch else Details
        if name == 'core.EntityLife':
            return EntityLife
        if name == 'core.CharacterProfile':
            from profiles import Card
            return Annotated[Card, PlainSerializer(lambda card: card.model_dump(exclude_unset=True))]
        if name == 'core.Extensions':
            return ExtensionEdits if patch else Extensions
        expr = parse_type(name)
        if expr.name == 'Optional':
            return self.resolve(expr.args[0], patch) | None
        if expr.name == 'List':
            return list[self.resolve(expr.args[0])]
        if expr.name == 'Map':
            key, value = expr.args
            return dict[self.resolve(key), self.resolve(value, patch)]
        if name == 'core.RecordedTurn':
            return self.record
        if name == 'core.Version':
            return Literal[self.version]
        if name in PRIMITIVES:
            return PRIMITIVES[name]
        if name not in self.types:
            raise ValueError(f'未定义类型：{name}')
        spec = self.types[name]
        if spec.type == 'Struct':
            fields = {}
            actor = name == 'core.Character'
            for key, kind in spec.fields.items():
                base = unwrap_optional(kind)
                if patch and (key in spec.readonly or base in ('core.EmptyMap', 'core.EmptyList', 'core.Absent')
                              or (base in self.types and not self.types[base].operations)):
                    continue
                annotation = self.resolve(kind, patch)
                default = None if is_optional(kind) else ...
                if kind in ('core.Extensions', 'core.Details'):
                    default = Field(default_factory=dict)
                if actor and not patch:
                    if key not in CORE_TYPES['core.Character']['fields']:
                        annotation, default = annotation | MISSING, MISSING
                    elif key == 'capabilities':
                        annotation = (Annotated[list[Literal[self.capabilities]], Field(json_schema_extra={'uniqueItems': True})]
                                      if self.capabilities else PRIMITIVES['core.EmptyList'])
                    elif key == 'archetype':
                        annotation = Qualified
                fields[key] = annotation if patch else (annotation, default)
            if patch:
                return partial(name, fields)
            if actor and 'equipment.Wearable' in self.capabilities:
                fields['attire'] = (Annotated[Attire, PlainSerializer(lambda x: x.model_dump(exclude_none=True))]
                                    | MISSING, MISSING)
            if name == 'core.Item' and 'equipment.Wearable' in self.capabilities:
                fields['garment'] = (Annotated[Garment, PlainSerializer(lambda x: x.model_dump(exclude_none=True))]
                                     | MISSING, MISSING)
            if name == 'core.Snapshot':
                # Engine-owned state, never available through a turn's changes.
                fields['evolution'] = (dict[str, JsonValue], ...)
                fields['author'] = (AuthorState | MISSING, MISSING)
                fields['resources'] = (dict[str, JsonValue] | MISSING, MISSING)
            return create_model(name, __base__=Actor if actor else Strict, **fields)
        if patch:
            options = {'set': int if spec.type == 'Resource' else self.resolve(name),
                       'increase': Increase, 'decrease': Decrease}
            result = None
            for op in spec.operations:
                result = options[op] if result is None else result | options[op]
            if result is None:
                raise ValueError(f'不能直接修改 {name}')
            if spec.type == 'Resource':
                fields = {'current': result}
                if 'set' in spec.operations:
                    fields['capacity'] = Delta
                return partial(name, fields)
            return result
        if spec.type == 'Resource':
            return resource_model(name, spec)
        if spec.type == 'Reference':
            return reference(spec.target)
        if spec.type in ('Enum', 'Flags'):
            choice = Annotated[Literal[tuple(spec.values)], checked({'type': 'Enum', 'values': spec.values})]
            if spec.type == 'Flags':
                return Annotated[list[choice], AfterValidator(unique), Field(json_schema_extra={'uniqueItems': True})]
            return choice
        meta = {'x-type': name, 'x-unit': spec.unit, 'x-operations': spec.operations,
                'x-thresholds': spec.thresholds}
        value_spec = spec.model_dump(include={'type', 'min', 'max'}, exclude_none=True)
        if spec.type == 'Decimal':
            # Decimal values travel as canonical base-10 strings, never binary floats.
            sign = '' if spec.min == 0 else '-?'
            pattern = rf'^{sign}(0|[1-9][0-9]*)(\.[0-9]{{1,{spec.places}}})?$'
            value_spec['places'] = spec.places
            return Annotated[str, Field(pattern=pattern, json_schema_extra=meta), checked(value_spec)]
        if spec.type in ('Integer', 'Bounded'):
            return Annotated[int, Field(ge=spec.min, le=spec.max, json_schema_extra=meta), checked(value_spec)]
        return PRIMITIVES['core.' + spec.type]

    def schema(self, target):
        model = {'snapshot': self.snapshot, 'turn': self.turn}[target]
        schema = model.model_json_schema()
        if target == 'turn':
            schema['required'].remove('minutes')
            pulse = ('input', 'narration', 'advance', 'actions')
            schema['oneOf'] = [{'required': ['minutes'], 'not': {'required': ['advance']}},
                               {'required': ['advance'], 'propertyNames': {'enum': list(pulse)}}]
        return {'$schema': 'https://json-schema.org/draft/2020-12/schema', 'x-version': self.version, **schema}


@lru_cache(maxsize=16)
def for_modules(modules=stdlib.DEFAULT):
    return Contracts(stdlib.catalogue(modules), modules=modules)


def for_registry(definitions):
    return for_modules(stdlib.pinned(definitions))


def default_rules():
    """Authoring schema only. Runtime callers use for_registry on the selected node."""
    return for_modules(stdlib.DEFAULT)
