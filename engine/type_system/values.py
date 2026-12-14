"""Value semantics shared by the graph, components and rule interpreter."""

from decimal import Decimal
import re


MUTABLE = ('set', 'increase', 'decrease')
REFERENCE_TARGETS = ('items', 'characters', 'scenes')
PRIMITIVES = {
    'core.Integer': {'type': 'Integer', 'operations': list(MUTABLE)},
    'core.Text': {'type': 'Text'}, 'core.Boolean': {'type': 'Boolean'},
    'core.Decimal': {'type': 'Decimal', 'places': 2},
    'core.Enum': {'type': 'Enum'},
    'std.Resource': {'type': 'Resource', 'min': 0, 'capacity': 100, 'operations': list(MUTABLE)},
}


def reference_target(definitions, type_id):
    """Compiled subtypes inherit target. Inline-only types need not be registered."""
    spec = definitions['types'].get(type_id)
    if spec and spec['type'] == 'Reference' and spec.get('target') in REFERENCE_TARGETS:
        return spec['target']
    return None


def resolve_value(definitions, name):
    if type(name) is not str or len(name) > 81 or not re.fullmatch(r'[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*', name):
        raise ValueError(f'值类型需要限定名：{name}')
    spec = PRIMITIVES.get(name) or definitions['types'].get(name)
    if not spec or spec['type'] in ('Struct', 'Flags'):
        raise ValueError(f'未知或非值类型：{name}')
    if spec['type'] == 'Reference' and spec.get('target') not in REFERENCE_TARGETS:
        raise ValueError(f'引用目标集合无效：{name}')
    return spec


def capabilities(spec):
    kind = spec['type']
    operations = spec.get('operations', ('set',))
    if kind == 'Reference':
        return frozenset({'reference'} | ({'set'} & set(operations)))
    result = set(operations)
    if kind in ('Integer', 'Bounded', 'Resource'):
        result.update(('numeric', 'comparable'))
        if 'increase' in operations and 'decrease' in operations:
            result.add('additive')
    if kind == 'Decimal':
        result.add('comparable')
    if kind in ('Resource', 'Bounded') or spec.get('max') is not None:
        result.add('bounded')
    if kind == 'Resource':
        result.add('consumable')
    return frozenset(result)


def validate_value(spec, value, *, state=None):
    kind = spec['type']
    if kind == 'Reference':
        target = spec.get('target')
        if target not in REFERENCE_TARGETS or type(value) is not str or not value.strip():
            raise ValueError('引用需要有效的目标集合和非空 ID')
        if state is not None and value not in state[target]:
            raise ValueError(f'{target} 中不存在 {value}')
        return
    low, high = spec.get('min'), spec.get('max')
    if kind == 'Resource':
        if type(value) is not dict or value.keys() != {'current', 'capacity'}:
            raise ValueError('资源须有 current、capacity')
        low = low or 0
        value, high = value['current'], value['capacity']
        if type(high) is not int or high <= low:
            raise ValueError('资源容量无效')
    if kind in ('Integer', 'Bounded', 'Resource'):
        if type(value) is not int:
            raise ValueError(f'{kind} 要求整数')
    elif kind == 'Decimal':
        places = spec.get('places', 2)
        if type(value) is not str or not re.fullmatch(rf'-?(0|[1-9]\d*)(\.\d{{1,{places}}})?', value):
            raise ValueError('Decimal 要求精确的十进制字符串')
        value = Decimal(value)
    elif kind == 'Text' and type(value) is str and value.strip() and len(value) <= 256:
        return
    elif kind == 'Boolean' and type(value) is bool:
        return
    elif kind == 'Enum' and type(value) is str and value in spec.get('values', ()):
        return
    else:
        raise ValueError(f'不是有效的 {kind} 值')
    if (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f'{kind} 超出范围')


def adjust_value(spec, before, delta, *, clamp):
    validate_value(spec, before)
    if spec['type'] == 'Resource':
        scalar = {**spec, 'type': 'Bounded', 'min': spec.get('min', 0), 'max': before['capacity']}
        return {**before, 'current': adjust_value(scalar, before['current'], delta, clamp=clamp)}
    caps = capabilities(spec)
    if type(delta) is not int or 'numeric' not in caps or ('increase' if delta >= 0 else 'decrease') not in caps:
        raise ValueError('类型不支持该增减操作')
    value = before + delta
    if clamp:
        if spec.get('min') is not None:
            value = max(spec['min'], value)
        if spec.get('max') is not None:
            value = min(spec['max'], value)
    validate_value(spec, value)
    return value
