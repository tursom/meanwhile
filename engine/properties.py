"""Read typed node and edge properties from one validated snapshot."""

from dataclasses import asdict, dataclass

from contracts import RULES
from property_types import Audience, Importance
from type_system.values import resolve_value


@dataclass(frozen=True)
class Property:
    owner: str
    key: str
    type: str
    value: str | int | bool | None
    label: str
    audience: Audience
    importance: Importance = 'normal'
    unit: str = ''
    minimum: int | None = None
    maximum: int | None = None
    remaining_minutes: int | None = None

    def record(self):
        return asdict(self)


GROUPS = {'character': 'Character', 'relationship': 'Relationship', 'scene': 'Scene',
          'item': 'Item', 'passage': 'Passage', 'world': 'World'}

# Native vocabulary only. Selection, ordering and rendering never depend on these labels.
LABELS = {'pose': '姿势', 'cash': '资金', 'satiety': '饱食度', 'stamina': '体力', 'mood': '心情',
          'hydration': '水分', 'sleepiness': '困倦', 'hygiene': '卫生', 'health': '健康',
          'thermal_comfort': '冷热舒适度', 'stress': '压力', 'loneliness': '孤独感',
          'social_anxiety': '社交焦虑', 'security': '安全感', 'tension': '紧张度',
          'physical_comfort': '身体舒适度', 'willingness': '意愿', 'affection': '好感',
          'trust': '信任', 'familiarity': '熟悉度', 'dependence': '依赖', 'vigilance': '警惕'}


def _native(owner, name, obj, prefix=''):
    for key, declaration in RULES.types[name].fields.items():
        path = prefix + key
        value = obj.get(key)
        if value is None:
            continue
        kind = declaration.removeprefix('Optional<').removesuffix('>') if declaration.startswith('Optional<') else declaration
        spec = RULES.types.get(kind)
        if kind == 'Extensions':
            for field, entry in value.items():
                yield _dynamic(owner, prefix + field, entry['value'], entry)
        elif spec and spec.type == 'Struct':
            yield from _native(owner, kind, value, path + '.')
        elif not isinstance(value, (list, dict)) or (spec and spec.type == 'Resource'):
            audience, importance = 'hidden', 'normal'
            if name == 'Character' and key == 'pose':
                audience, importance = 'observable', 'high'
            elif name == 'Intimacy' or kind == 'Money':
                audience = 'self'
            elif spec and spec.type in ('Bounded', 'Resource'):
                if name in ('Body', 'Mind'):
                    audience = 'self'
                elif name == 'Relationship':
                    audience = 'source'
            high = spec.max if spec else None
            if spec and spec.type == 'Resource':
                value, high = value['current'], value['capacity']
            if value is not None and value != '':
                yield Property(owner, path, kind, value, LABELS.get(key, key), audience, importance,
                               spec.unit if spec else '', spec.min if spec else None, high)


def _dynamic(owner, key, value, field, definitions=None):
    kind = field['type']
    spec = resolve_value(definitions, kind) if definitions is not None else field
    low, high = spec.get('min'), spec.get('max')
    if spec['type'] == 'Resource' and isinstance(value, dict):
        low, high, value = low or 0, value['capacity'], value['current']
    elif kind == 'Resource':
        low, high = 0, field['capacity']
    elif kind == 'Percentage':
        low, high = 0, 100
    return Property(owner, key, kind, value, field['label'], field['audience'], field['importance'],
                    field.get('unit') or spec.get('unit') or '', low, high, field.get('remaining_minutes'))


def properties(state, owner):
    """Unfiltered narrator API. The qualified key is unique within an owner."""
    kind, _, key = owner.partition(':')
    if kind in ('node', 'edge'):
        graph = state['graph']
        obj = graph[kind + 's'].get(key)
        if obj is None:
            raise ValueError(f'无效属性主体：{owner}')
        fields = graph[kind + '_types'][obj['type']]['fields']
        for name, field in fields.items():
            yield _dynamic(owner, name, obj['properties'][name], field, state['definitions'])
    elif owner == 'world':
        yield from _native(owner, 'World', state['world'])
    elif kind in GROUPS and kind != 'world' and key in state[kind + 's']:
        yield from _native(owner, GROUPS[kind], state[kind + 's'][key])
    else:
        raise ValueError(f'无效属性主体：{owner}')
    definitions = state['definitions']
    for component, values in state['components'].get(owner, {}).items():
        fields = definitions['components'][component]['properties']
        for alias, value in values.items():
            field = definitions['properties'][fields[alias]]
            yield _dynamic(owner, f'{component}.{alias}', value, field, definitions)
