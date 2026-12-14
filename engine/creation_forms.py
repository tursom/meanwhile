"""Compile authoring controls and registry-bound creation targets into one answer contract."""

from dataclasses import dataclass
from decimal import Decimal
from typing import get_args

from pydantic import TypeAdapter

from profiles import Card, Height, Weight
from type_system.values import capabilities, resolve_value, validate_value


@dataclass(frozen=True)
class Control:
    annotation: object
    encoding: str
    extension: str | None = None
    options: bool = False

    def describe(self):
        return {'encoding': self.encoding, 'options': self.options,
                'choices': ['true', 'false'] if self.encoding == 'boolean' else []}


CONTROLS = {
    'Text': Control(str, 'string', 'core.Text', options=True),
    'Integer': Control(int, 'integer', 'core.Integer'),
    'Height': Control(Height, 'decimal'), 'Weight': Control(Weight, 'decimal'),
    'Decimal': Control(str, 'decimal'),
    'Enum': Control(str, 'string', 'core.Enum', options=True),
    'List': Control(list[str], 'array', options=True),
    'Boolean': Control(bool, 'boolean', 'core.Boolean'),
}
LANGUAGE_LABELS = {'none': '不会', 'basic': '基础', 'intermediate': '中等', 'fluent': '流利', 'native': '母语'}
LANGUAGES = get_args(get_args(Card.model_fields['languages'].annotation)[1])


def component_target(definitions, path):
    component, _, alias = path.removeprefix('components.').rpartition('.')
    binding = definitions['components'].get(component, {}).get('properties', {}).get(alias)
    prop = definitions['properties'].get(binding)
    if not prop:
        raise ValueError(f'未声明的组件属性：{path}')
    spec = resolve_value(definitions, prop['type'])
    kind = spec['type']
    if kind not in ('Integer', 'Bounded', 'Decimal', 'Enum', 'Text', 'Boolean'):
        raise ValueError(f'创角组件仅支持标量属性：{path}')
    if kind == 'Enum' and not spec.get('values'):
        raise ValueError(f'组件枚举未声明选项：{path}')
    if 'set' not in capabilities(spec) or prop['audience'] in ('source', 'target', 'endpoints'):
        raise ValueError(f'人物不可写入组件属性：{path}')
    return prop, spec, 'Integer' if kind == 'Bounded' else kind


def component_fields(definitions):
    """Suggestions for the story editor, limited to this story's writable targets."""
    fields = {}
    for name, component in definitions['components'].items():
        for alias in component['properties']:
            path = f'components.{name}.{alias}'
            try:
                prop, spec, kind = component_target(definitions, path)
            except ValueError:
                continue
            fields[path] = {'type': kind, 'label': prop['label'], 'value_type': prop['type'],
                            'options': spec.get('values', []), 'min': spec.get('min'), 'max': spec.get('max')}
    return fields


def bind(rule, definitions):
    """Narrow the registry contract without mutating cached story or type definitions."""
    spec = {}
    kind = rule.type
    if rule.field.startswith('components.'):
        prop, spec, kind = component_target(definitions, rule.field)
        if rule.type not in (None, kind):
            raise ValueError(f'{rule.field} 需要 {kind} 控件（{prop["type"]}）')
    elif rule.field.startswith('languages.'):
        if kind != 'Enum':
            raise ValueError('语言水平需要枚举控件')
        spec = {'values': LANGUAGES}
    control = CONTROLS[kind]
    if rule.field.startswith('state.extensions.') and not control.extension:
        raise ValueError('扩展属性类型不受支持')
    if rule.options and (not control.options or len(set(rule.options)) != len(rule.options)):
        raise ValueError(f'{rule.label} 选项重复或不适用')
    choices = spec.get('values', ())
    if kind == 'Enum' and choices and set(rule.options) - set(choices):
        raise ValueError(f'{rule.label} 枚举选项无效')
    low, high = spec.get('min'), spec.get('max')
    if (low is not None and rule.min is not None and rule.min < low or
            high is not None and rule.max is not None and rule.max > high):
        raise ValueError(f'{rule.label} 不能扩大属性范围')
    rule = rule.model_copy(update={'type': kind, 'options': rule.options or list(choices),
                                   'min': low if rule.min is None else rule.min,
                                   'max': high if rule.max is None else rule.max})
    bounded = rule.min is not None and rule.max is not None
    if ((rule.min is not None or rule.max is not None) and control.encoding not in ('integer', 'decimal')
            or bounded and rule.min > rule.max):
        raise ValueError(f'{rule.label} 数值范围无效')
    if rule.mode == 'random' and not (rule.options or (kind == 'Integer' and bounded)):
        raise ValueError('随机字段需要选项或整数范围')
    if rule.default is not None:
        checked(rule, rule.default, definitions)
    if rule.mode == 'derived':
        for value in rule.mapping.values():
            checked(rule, value, definitions)
    return rule


def checked(rule, value, definitions):
    control = CONTROLS[rule.type]
    try:
        value = TypeAdapter(control.annotation).validate_python(value, strict=True)
        if rule.field.startswith('components.'):
            _, spec, _ = component_target(definitions, rule.field)
            validate_value(spec, value)
        elif rule.type == 'Decimal':
            validate_value(resolve_value(definitions, 'core.Decimal'), value)
    except ValueError as exc:
        raise ValueError(f'{rule.label} 需要 {rule.type}：{exc}') from exc
    choices = value if isinstance(value, list) else [value]
    if any(isinstance(v, str) and not v.strip() for v in choices) or (rule.mode == 'required' and value == []):
        raise ValueError(f'{rule.label} 需要 {rule.type}')
    if rule.options and any(v not in rule.options for v in choices):
        raise ValueError(f'{rule.label} 超出可选范围')
    if rule.min is not None or rule.max is not None:
        number = Decimal(value)
        if (rule.min is not None and number < rule.min) or (rule.max is not None and number > rule.max):
            raise ValueError(f'{rule.label} 超出数值范围')
    return value
