"""Compile a declarative type catalogue into strict snapshot and partial turn contracts."""

import hashlib
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (AfterValidator, BaseModel, ConfigDict, Field, JsonValue, RootModel,
                      ValidationInfo, create_model, model_validator)
from typing_extensions import TypedDict

from worldgraph import GraphData, GraphEdits, Transmission
from lifecycle import DetailEdits, Details, EntityLife, Key, Lifecycle, Tracking
from simulation import SimulationEdits
from rule_ir import validate_bundle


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


class PanelField(Strict):
    path: str
    type: str
    label: str
    style: Literal['bar', 'amount', 'text']
    slot: Literal['cash', 'player_cash', 'relationship', 'metric'] = 'metric'


class Catalogue(Strict):
    version: int
    types: dict[str, Definition]
    panel: list[PanelField]


class Resource(Strict):
    @model_validator(mode='after')
    def check(self):
        if self.current is not None and self.current > self.capacity:
            raise ValueError('当前值不能超过容量')
        return self


Nonblank = Annotated[str, Field(pattern=r'\S')]
Clock = Annotated[str, Field(pattern=r'^([01][0-9]|2[0-3]):[0-5][0-9]$')]
Delta = Annotated[int, Field(gt=0)]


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


class Extension(Strict):
    label: Annotated[ShortText, Field(max_length=32)]
    note: ShortText | None = None
    visible: bool = False
    remaining_minutes: Delta | None = None
    lifecycle: Lifecycle | None = None

    @model_validator(mode='after')
    def check_duration(self):
        if self.remaining_minutes and self.lifecycle:
            raise ValueError('remaining_minutes 和 lifecycle 不能同时使用')
        return self


class TextState(Extension):
    type: Literal['Text']
    value: ShortText


class BooleanState(Extension):
    type: Literal['Boolean']
    value: bool


class IntegerState(Extension):
    type: Literal['Integer']
    value: int
    unit: Annotated[ShortText, Field(max_length=12)] | None = None


class BoundedState(IntegerState):
    type: Literal['Bounded']
    min: int
    max: int

    @model_validator(mode='after')
    def check(self):
        if not self.min <= self.value <= self.max or self.min == self.max:
            raise ValueError('扩展数值或范围无效')
        return self


class EnumState(Extension):
    type: Literal['Enum']
    values: Annotated[list[ShortText], Field(min_length=2, max_length=24), AfterValidator(unique)]
    value: ShortText

    @model_validator(mode='after')
    def check(self):
        if self.value not in self.values:
            raise ValueError('扩展值不属于已声明选项')
        return self


class CharacterState(Extension):
    type: Literal['CharacterRef']
    value: reference('characters')


class ItemState(Extension):
    type: Literal['ItemRef']
    value: reference('items')


ExtensionState = Annotated[TextState | BooleanState | IntegerState | BoundedState | EnumState
                           | CharacterState | ItemState, Field(discriminator='type')]
Extensions = Annotated[dict[ExtensionKey, ExtensionState], Field(max_length=32)]


class SetValue(Strict):
    value: ShortText | int | bool


class SetLife(Strict):
    lifecycle: Lifecycle | None


class ExtensionEdits(RootModel[dict[ExtensionKey, ExtensionState | SetValue | SetLife | Increase | Decrease | None]]):
    model_config = ConfigDict(strict=True)


def partial(name, fields):
    model = TypedDict(name + 'Changes', fields, total=False)
    model.__pydantic_config__ = Strict.model_config
    return model


class Contracts:
    def __init__(self, raw):
        self.catalogue = Catalogue.model_validate(yaml.safe_load(raw))
        self.version = self.catalogue.version
        self.digest = hashlib.sha256(raw).hexdigest()
        self.types = self.catalogue.types
        self.reserved = {key for spec in self.types.values() for key in spec.fields} | {'payments'}
        self.cache = {}
        self.building = set()
        payment = self.resolve('Payment')
        operations = {'routes': (dict[Nonblank, list[Nonblank]], {}), 'schedule': (list[self.resolve('Task')], []),
                      'graph': (GraphEdits, Field(default_factory=GraphEdits)),
                      'touch': (list[Nonblank], []), 'end_scopes': (list[Key], [])}
        self.record = create_model('RecordedTurn', __base__=Strict, input=str, narration=str,
                                   minutes=self.resolve('Count'), start_clock=(Clock | None, None),
                                   payments=list[payment], changes=dict[str, JsonValue], **operations)
        self.turn = create_model('Turn', __base__=Strict, input=Nonblank, narration=Nonblank,
                                 minutes=self.resolve('Count'), start_clock=(Clock | None, None),
                                 simulation=(SimulationEdits | None, None),
                                 payments=(list[payment], []), changes=(self.resolve('Snapshot', True), {}), **operations)
        for name in self.types:
            if name not in ('Snapshot', 'Character'):
                self.resolve(name)
        for field in self.catalogue.panel:
            if field.type not in self.types:
                raise ValueError(f'状态栏类型不存在：{field.type}')
            spec = self.types[field.type]
            if field.style == 'bar' and spec.type != 'Resource' and (spec.max is None or spec.max <= (spec.min or 0)):
                raise ValueError(f'进度条缺少有效范围：{field.type}')

    @cached_property
    def snapshot(self):
        # Card itself uses Height and Weight from the initialized catalogue.
        return self.resolve('Snapshot')

    def resolve(self, name, patch=False):
        key = name, patch
        if key in self.building:
            raise ValueError(f'循环类型定义：{name}')
        if key not in self.cache:
            self.building.add(key)
            self.cache[key] = self.compile(name, patch)
            self.building.remove(key)
        return self.cache[key]

    def compile(self, name, patch):
        if name == 'Transmission':
            return Transmission
        if name == 'GraphData':
            return GraphData
        if name == 'RulePacks':
            return Annotated[list[dict[str, JsonValue]], AfterValidator(validate_bundle)]
        if name == 'Tracking':
            return Tracking
        if name == 'Details':
            return DetailEdits if patch else Details
        if name == 'EntityLife':
            return EntityLife
        if name == 'CharacterProfile':
            from profiles import Card
            return Card
        if name == 'Extensions':
            return ExtensionEdits if patch else Extensions
        if name.startswith('Optional<') and name.endswith('>'):
            return self.resolve(name[9:-1], patch) | None
        if name.startswith('List<') and name.endswith('>'):
            return list[self.resolve(name[5:-1])]
        if name.startswith('Map<') and name.endswith('>'):
            key, value = name[4:-1].split(',', 1)
            return dict[self.resolve(key.strip()), self.resolve(value.strip(), patch)]
        if name == 'RecordedTurn':
            return self.record
        primitives = {'Text': str, 'Boolean': bool, 'Integer': int, 'Clock': Clock, 'Version': Literal[self.version]}
        if name in primitives:
            return primitives[name]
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
                if kind in ('Extensions', 'Details'):
                    default = Field(default_factory=dict)
                if kind == 'Tracking':
                    default = Field(default_factory=Tracking)
                if kind == 'GraphData':
                    default = Field(default_factory=GraphData)
                if kind == 'RulePacks':
                    default = Field(default_factory=list)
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
            amount = Annotated[int, Field(ge=spec.min or 0)]
            return create_model(name, __base__=Resource, current=(amount | None, ...),
                                capacity=(Annotated[int, Field(gt=spec.min or 0)], spec.capacity))
        if spec.type == 'Reference':
            return reference(spec.target)
        if spec.type in ('Enum', 'Flags'):
            choice = Literal[tuple(spec.values)]
            if spec.type == 'Flags':
                return Annotated[list[choice], AfterValidator(unique), Field(json_schema_extra={'uniqueItems': True})]
            return choice
        meta = {'x-type': name, 'x-unit': spec.unit, 'x-operations': spec.operations,
                'x-thresholds': spec.thresholds}
        if spec.type == 'Decimal':
            # Decimal values travel as canonical base-10 strings, never binary floats.
            sign = '' if spec.min == 0 else '-?'
            pattern = rf'^{sign}(0|[1-9][0-9]*)(\.[0-9]{{1,{spec.places}}})?$'
            def bounded(text):
                number = Decimal(text)
                if (spec.min is not None and number < spec.min) or (spec.max is not None and number > spec.max):
                    raise ValueError(f'{name} 超出范围')
                return text
            return Annotated[str, Field(pattern=pattern, json_schema_extra=meta), AfterValidator(bounded)]
        if spec.type in ('Integer', 'Bounded'):
            return Annotated[int, Field(ge=spec.min, le=spec.max, json_schema_extra=meta)]
        return primitives[spec.type]

    def schema(self, target):
        model = {'snapshot': self.snapshot, 'turn': self.turn}[target]
        return {'$schema': 'https://json-schema.org/draft/2020-12/schema',
                'x-version': self.version, **model.model_json_schema()}

    def panel(self, state, detailed=False, *, lead='anna', player='tursom', currency=None):
        for field in self.catalogue.panel:
            if field.slot == 'relationship' and f'{lead}->{player}' not in state['relationships']:
                continue
            value = state
            path = field.path.replace('{lead}', lead).replace('{player}', player)
            for key in path.split('.'):
                if value is None:
                    break
                if not isinstance(value, dict) or key not in value:
                    raise ValueError(f'状态栏路径无效：{field.path}')
                value = value[key]
            spec = self.types[field.type]
            high = spec.max
            if value is not None and spec.type == 'Resource':
                high, value = value['capacity'], value['current']
            if value is None:
                text = '未定'
            elif field.style == 'bar':
                text = f'{value}/{high}'
                if detailed:
                    low = spec.min or 0
                    filled = round(10 * (value - low) / (high - low))
                    label = next((spec.thresholds[n] for n in sorted(spec.thresholds, reverse=True) if n <= value), '')
                    text = f"{'█' * filled}{'░' * (10 - filled)} {text} {label}".rstrip()
            else:
                text = f'{value:,}' if field.style == 'amount' else str(value)
            unit = currency if currency and field.type == 'Money' else spec.unit
            yield field, f'{text} {unit}'.rstrip()


RULES = Contracts(Path(__file__).with_name('types.yaml').read_bytes())
