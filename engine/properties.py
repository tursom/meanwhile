"""Read bound properties from one validated snapshot (unfiltered narrator API)."""

from dataclasses import asdict, dataclass

import composition
import clothing
from property_types import GROUPS, Audience, Importance
from type_modules import extension_field
from type_system.expressions import unwrap_optional


@dataclass(frozen=True)
class Property:
    owner: str
    key: str
    type: str
    value: str | int | bool
    label: str
    audience: Audience
    importance: Importance
    unit: str = ''
    minimum: int | None = None
    maximum: int | None = None
    remaining_minutes: int | None = None

    def record(self):
        return asdict(self)


def _struct(definitions, name, obj, prefix=''):
    spec = definitions['structs'][name]
    for alias, ref in spec.get('properties', {}).items():
        join = spec.get('joins', {}).get(alias)
        if join:
            source = obj.get(join['source'])
            if not source:
                continue
            value = join['separator'].join(source[k] for k in join['keys'] if source.get(k))
        else:
            value = obj.get(alias)
            if value is None:
                continue
        yield prefix + alias, definitions['properties'][ref], value, None
    for key, declaration in spec['fields'].items():
        value = obj.get(key)
        if value is None:
            continue
        kind = unwrap_optional(declaration)
        if kind == 'core.Extensions':
            for alias, entry in value.items():
                yield prefix + alias, extension_field(definitions, entry), entry['value'], entry['remaining_minutes']
        elif kind in definitions['structs']:
            yield from _struct(definitions, kind, value, prefix + key + '.')


def _bindings(state, owner):
    definitions = state['definitions']
    kind, _, key = owner.partition(':')
    if kind in ('node', 'edge'):
        graph = state['graph']
        obj = graph[kind + 's'].get(key)
        if obj is None:
            raise ValueError(f'无效属性主体：{owner}')
        if kind == 'edge' and obj['type'] == composition.HAS_PART:
            yield 'slot', composition.SLOT_FIELD, obj['properties']['slot'], None
            return
        fields = graph[kind + '_types'][obj['type']]['fields']
        for name, field in fields.items():
            yield name, field, obj['properties'][name], None
    elif kind in ('facility', 'local', 'detail', 'event', 'status'):
        from authoring import exists
        if not exists(state, owner):
            raise ValueError(f'无效属性主体：{owner}')
    elif owner == 'world':
        yield from _struct(definitions, GROUPS[kind], state['world'])
    elif kind in GROUPS and kind != 'world' and key in state[kind + 's']:
        obj = state[kind + 's'][key]
        yield from _struct(definitions, GROUPS[kind], obj)
        if kind == 'character' and 'attire' in obj:
            text = clothing.summary(state, key)
            if text:
                yield 'outerwear', definitions['properties']['core.outerwear'], text, None
    else:
        raise ValueError(f'无效属性主体：{owner}')
    for component, values in state['components'].get(owner, {}).items():
        fields = definitions['components'][component]['properties']
        for alias, value in values.items():
            yield f'{component}.{alias}', definitions['properties'][fields[alias]], value, None


def status_property(state, owner, key, row):
    kind = {str: 'core.Text', int: 'core.Integer', bool: 'core.Boolean'}[type(row['value'])]
    remaining = row['until_minute'] - state['world']['elapsed_minutes'] if row['until_minute'] else None
    label = row['label'] + (f" ×{row['stacks']}" if row['stacks'] > 1 else '')
    return Property(owner, 'status:' + key, kind, row['value'], label, row['audience'], row['importance'],
                    minimum=row['min'], maximum=row['max'], remaining_minutes=remaining)


def properties(state, owner):
    types = state['definitions']['types']
    for key, field, value, remaining in _bindings(state, owner):
        kind = field['type']
        # Inline extensions may supply their own range or a split resource capacity.
        spec = types.get(kind, field)
        low, high = field.get('min', spec.get('min')), field.get('max', spec.get('max'))
        if spec['type'] == 'Resource' and value is not None:
            if isinstance(value, dict):
                value, high = value['current'], value['capacity']
            else:
                high = field['capacity']
        if value is not None and value != '':
            yield Property(owner, key, kind, value, field['label'], field['audience'], field['importance'],
                           field.get('unit') or spec.get('unit') or '', low, high, remaining)
    for key, row in state.get('author', {}).get('statuses', {}).items():
        if row['target'] == owner:
            yield status_property(state, owner, key, row)
