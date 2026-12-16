"""Author declarations and pinned detail levels. No module selection or rule activation."""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, model_validator
from typing_extensions import TypedDict

from type_system.registry import Namespace, Strict


Grade = Literal['minimal', 'standard', 'detailed']
Preset = Literal['minimal', 'daily', 'survival', 'detailed', 'custom']
PartRef = Annotated[str, Field(pattern=r'^node:[a-z][a-z0-9_-]{0,47}$')]


class Options(TypedDict, total=False):
    __pydantic_config__ = Strict.model_config
    preset: Preset
    domains: dict[Namespace, Grade]


class Override(TypedDict):
    __pydantic_config__ = Strict.model_config
    domains: dict[Namespace, Grade]


Length = Annotated[int, Field(ge=1, le=10000)]


class LengthRange(Strict):
    low: Length
    high: Length

    @model_validator(mode='after')
    def ordered(self):
        if self.low > self.high:
            raise ValueError('测量范围上下界颠倒')
        return self


def compare_length(value, lower, upper):
    """Compare like measurements to inclusive limits without inventing a midpoint."""
    if lower is not None and upper is not None and lower > upper:
        raise ValueError('尺寸限制上下界颠倒')
    if value is None or (lower is None and upper is None):
        return 'unknown'
    low, high = (value['low'], value['high']) if isinstance(value, dict) else (value, value)
    if lower is not None and high < lower:
        return 'too_large'
    if upper is not None and low > upper:
        return 'too_small'
    if (lower is not None and low < lower) or (upper is not None and high > upper):
        return 'uncertain'
    return 'within_known_limits'


_OVERRIDE = TypeAdapter(Override)
_GRADE = TypeAdapter(Grade)
_DAILY = ('clothing', 'footwear', 'inventory', 'relationships', 'needs')
_SURVIVAL = ('environment', 'equipment_wear', 'supplies', 'body_load')


class _FrozenDict(dict):
    """Keep JSON and snapshot deepcopy support without exposing writable policy maps."""
    __slots__ = ()

    def _readonly(self, *args, **kwargs):
        raise TypeError('modeling policy is read-only')

    __setitem__ = __delitem__ = __ior__ = clear = pop = popitem = setdefault = update = _readonly

    def __deepcopy__(self, memo):
        return self


def overrides(start):
    """Validate inline declarations without stripping or normalizing other start fields."""
    result = {}
    for kind, entries in (('character', start.characters), ('item', start.items)):
        for key, data in entries.items():
            if 'modeling' in data:
                try:
                    spec = _OVERRIDE.validate_python(data['modeling'])
                except ValueError as exc:
                    raise ValueError(f'{kind}s.{key}.modeling: {exc}') from exc
                result[f'{kind}:{key}'] = _FrozenDict(spec['domains'])
    for ref, spec in start.modeling.items():
        if ref.removeprefix('node:') not in start.graph.nodes:
            raise ValueError(f'modeling 引用了不存在的部位节点：{ref}')
        result[ref] = _FrozenDict(spec['domains'])
    return _FrozenDict(result)


def policy(world, story, start) -> dict:
    """Resolve setting.World, Story and Start into a detached JSON snapshot."""
    base = {} if 'preset' in story.modeling else world.modeling
    preset = story.modeling.get('preset', base.get('preset', 'daily'))
    default = 'detailed' if preset == 'detailed' else 'minimal'
    domains = dict.fromkeys((*_DAILY, *_SURVIVAL, 'physiology'), default)
    if preset in ('daily', 'survival'):
        domains.update(dict.fromkeys(_DAILY, 'standard'))
    if preset == 'survival':
        domains.update(dict.fromkeys(_SURVIVAL, 'detailed'))
    domains.update(base.get('domains', {}))
    domains.update(story.modeling.get('domains', {}))
    return _FrozenDict(preset=preset, domains=_FrozenDict(domains), overrides=overrides(start))


def level(state, domain: str, *refs: str, grade: Grade | None = None) -> Grade:
    """Read one domain, most specific owner first. A caller's grade lasts only this read."""
    if grade is not None:
        return _GRADE.validate_python(grade, strict=True)
    pinned = state.get('resources', {}).get('modeling')
    if not pinned:
        return 'standard' if domain in _DAILY else 'minimal'
    local = pinned['overrides']
    for ref in refs:
        domains = local.get(ref)
        if domains and domain in domains:
            return domains[domain]
    return pinned['domains'].get(domain, 'detailed' if pinned['preset'] == 'detailed' else 'minimal')
