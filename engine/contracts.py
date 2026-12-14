"""Compile a declarative type catalogue into strict snapshot and partial turn contracts."""

import hashlib
import json
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, JsonValue, RootModel,
                      ValidationInfo, create_model, field_validator, model_validator)
from typing_extensions import TypedDict

from worldgraph import GraphData, GraphEdits, Transmission
from lifecycle import DetailEdits, Details, EntityLife, Key, Lifecycle, Tracking
from simulation import SimulationEdits
from rule_ir import validate_bundle
from property_types import Audience, Importance, Label, Unit
from type_system.native import CATALOGUE
from type_system.registry import Qualified
from type_system.values import validate_value


def source_digest():
    """Fingerprint on-disk type system sources independently of the loaded IR."""
    root = Path(__file__).resolve().parent
    files = [root / name for name in ('contracts.py', 'property_types.py', 'properties.py', 'worldgraph.py',
                                      'type_modules.py')]
    files.extend((root / 'type_system').rglob('*.py'))
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode() + b'\0')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


class Definition(Strict):
    type: Literal['Integer', 'Bounded', 'Resource', 'Text', 'Boolean', 'Decimal',
                  'Enum', 'Flags', 'Reference', 'Struct']
    min: int | None = None
    max: int | None = None
    capacity: int | None = None
    places: int = Field(default=2, ge=1, le=12)
    fields: dict[str, str] = {}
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
        if set(self.operations) - {'set'} and self.type not in ('Integer', 'Bounded'):
            raise ValueError('只有整数类型可以增减')
        return self


class Catalogue(Strict):
    version: Literal[7]
    types: dict[Qualified, Definition]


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


PRIMITIVES = {
    'core.Text': str, 'core.Boolean': Annotated[bool, checked({'type': 'Boolean'})],
    'core.Integer': Annotated[int, checked({'type': 'Integer'})],
    'core.Decimal': Annotated[str, checked({'type': 'Decimal'})], 'core.Enum': Nonblank,
    'std.Bounded': int, 'std.Resource': Annotated[ResourceValue, checked({'type': 'Resource'})],
    'core.Clock': Clock, 'core.JsonValue': JsonValue,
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
        spec = {'type': self.type.split('.')[1]}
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
    value: Annotated[int, Field(ge=0, le=100)]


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
    def __init__(self, raw: dict):
        self.catalogue = Catalogue.model_validate(raw)
        self.version = self.catalogue.version
        self.types = self.catalogue.types
        canonical = self.catalogue.model_dump(mode='json')
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        self.digest = hashlib.sha256(encoded.encode()).hexdigest()
        self.source_digest = source_digest()
        self.reserved = {key for spec in self.types.values() for key in spec.fields} | {'payments'}
        self.cache = {}
        self.building = set()
        payment = self.resolve('core.Payment')
        operations = {'routes': (dict[Nonblank, list[Nonblank]], {}), 'schedule': (list[self.resolve('spatial.Task')], []),
                      'definitions': (dict[str, JsonValue], {}), 'components': (dict[str, JsonValue], {}),
                      'graph': (GraphEdits, Field(default_factory=GraphEdits)),
                      'touch': (list[Nonblank], []), 'end_scopes': (list[Key], [])}
        self.record = create_model('RecordedTurn', __base__=Strict, input=str, narration=str,
                                   minutes=self.resolve('std.Count'), start_clock=(Clock | None, None),
                                   payments=list[payment], changes=dict[str, JsonValue], **operations)
        self.turn = create_model('Turn', __base__=Strict, input=Nonblank, narration=Nonblank,
                                 minutes=self.resolve('std.Count'), start_clock=(Clock | None, None),
                                 simulation=(SimulationEdits | None, None),
                                 payments=(list[payment], []), changes=(self.resolve('core.Snapshot', True), {}), **operations)
        for name in self.types:
            if name not in ('core.Snapshot', 'core.Character'):
                self.resolve(name)

    @cached_property
    def snapshot(self):
        # Card itself uses Height and Weight from the initialized catalogue.
        return self.resolve('core.Snapshot')

    def resolve(self, name, patch=False):
        key = name, patch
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
        if name == 'core.Transmission':
            return Transmission
        if name == 'core.GraphData':
            return GraphData
        if name == 'core.RulePacks':
            return Annotated[list[dict[str, JsonValue]], AfterValidator(validate_bundle)]
        if name == 'core.Tracking':
            return Tracking
        if name == 'core.Details':
            return DetailEdits if patch else Details
        if name == 'core.EntityLife':
            return EntityLife
        if name == 'core.CharacterProfile':
            from profiles import Card
            return Card
        if name == 'core.Extensions':
            return ExtensionEdits if patch else Extensions
        if name.startswith('Optional<') and name.endswith('>'):
            return self.resolve(name[9:-1], patch) | None
        if name.startswith('List<') and name.endswith('>'):
            return list[self.resolve(name[5:-1])]
        if name.startswith('Map<') and name.endswith('>'):
            key, value = name[4:-1].split(',', 1)
            return dict[self.resolve(key.strip()), self.resolve(value.strip(), patch)]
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
            for key, kind in spec.fields.items():
                base = kind[9:-1] if kind.startswith('Optional<') else kind
                if patch and (key in spec.readonly or (base in self.types and not self.types[base].operations)):
                    continue
                annotation = self.resolve(kind, patch)
                default = None if kind.startswith('Optional<') else ...
                if kind in ('core.Extensions', 'core.Details'):
                    default = Field(default_factory=dict)
                fields[key] = annotation if patch else (annotation, default)
            if patch:
                return partial(name, fields)
            return create_model(name, __base__=Strict, **fields)
        if patch:
            if spec.type == 'Resource':
                return partial(name, {'current': int | Increase | Decrease, 'capacity': Delta})
            options = {'set': self.resolve(name), 'increase': Increase, 'decrease': Decrease}
            result = None
            for op in spec.operations:
                result = options[op] if result is None else result | options[op]
            if result is None:
                raise ValueError(f'不能直接修改 {name}')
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
        return {'$schema': 'https://json-schema.org/draft/2020-12/schema',
                'x-version': self.version, **model.model_json_schema()}


RULES = Contracts(CATALOGUE)
