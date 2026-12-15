"""Resolve an opt-in building binding once, from the opening's pinned resources."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from domains.lifecycle import DETAIL_LIMIT, Detail, Key
from type_system.registry import Qualified, Strict


Amount = Annotated[int, Field(ge=0, le=1_000_000)]
Cost = Annotated[int, Field(gt=0, le=1_000_000)]
MAX_SCENES = 128


class Contract(Strict):
    # This host understands exactly one read-only judgement. No path expressions,
    # arbitrary validators or component writes from package data.
    executor: Literal['native/1']
    projection: Literal['public_detail']
    trigger: Literal['ambiguous_or_strict']
    reply: Literal['source_matches']
    validator: Literal['match_source']
    diagnostic: Literal['source_mismatch']
    guidance: Detail


class Template(Strict):
    kind: Literal['device', 'ordinary']
    name: Detail


class Recipe(Strict):
    water_ml: Cost
    ingredient: Detail
    portions: Cost
    product: Detail


class Preset(Strict):
    modules: list[Literal['spatial', 'perception', 'inventory', 'anatomy']] = Field(max_length=4)
    actor: Qualified
    contract: Qualified
    templates: dict[Key, Template] = Field(max_length=128)
    recipes: dict[Key, Recipe] = Field(max_length=64)

    @model_validator(mode='after')
    def check_modules(self):
        if len(set(self.modules)) != len(self.modules) or not {'spatial', 'perception', 'inventory'} <= set(self.modules):
            raise ValueError('原生构建预设需要 spatial、perception 和 inventory')
        return self


class Source(Strict):
    name: Detail
    template: Key
    water_ml: Amount | None = None
    capacity_ml: Amount | None = None
    ambiguous: bool = False

    @model_validator(mode='after')
    def check_balance(self):
        if self.model_fields_set & {'water_ml', 'capacity_ml'}:
            if self.water_ml is None or self.capacity_ml is None or self.water_ml > self.capacity_ml:
                raise ValueError('来源须同时声明水量和容量，且水量不得超过容量')
        return self


class ScenePolicy(Strict):
    completion: Literal['commonsense', 'listed', 'forbidden'] = 'forbidden'
    catalog: list[Key] = Field(default_factory=list, max_length=128)
    strict: bool = False
    sources: dict[Key, Source] = Field(default_factory=dict, max_length=DETAIL_LIMIT)

    @model_validator(mode='after')
    def check_catalog(self):
        if self.catalog and self.completion != 'listed':
            raise ValueError('仅 listed 场景可声明清单')
        if len(set(self.catalog)) != len(self.catalog):
            raise ValueError('同一场景的清单条目不能重复')
        return self


class Policy(Strict):
    layout: Qualified
    scenes: dict[Key, ScenePolicy] = Field(max_length=MAX_SCENES)


class Binding(Strict):
    story: Qualified
    preset: Qualified
    policy: Qualified
    contract: Qualified


def resource(entries, key, expected):
    entry = entries.get(key)
    if not entry or entry['type'] != expected:
        raise ValueError(f'{key} 不是已装配的 {expected}')
    return entry['data']


def _check_native(state, preset):
    if rt := state.get('evolution'):
        from domains.evolution import layer
        if layer(rt)['space'] != 'native':
            raise ValueError('native/1 不能绑定非原生活动域')
    definitions = state['definitions']
    if not set(preset.modules) <= definitions['stdlib'].keys():
        raise ValueError('故事缺少预设所需的标准库模块')
    for name, fields in {
        'reality.Device': {'kind': 'core.Text'},
        'reality.Material': {'kind': 'core.Text', 'portions': 'std.Count'},
        'reality.Reservoir': {'water_ml': 'std.Count', 'capacity_ml': 'std.Count'},
    }.items():
        refs = definitions['components'].get(name, {}).get('properties', {})
        if {k: definitions['properties'][v]['type'] for k, v in refs.items()} != fields:
            raise ValueError(f'native/1 缺少兼容组件：{name}')


def _assemble(state, entries, binding):
    story = resource(entries, binding.story, 'narrative.Story')
    world = resource(entries, story['world'], 'narrative.World')
    policy = Policy.model_validate(resource(entries, binding.policy, 'building.Policy'))
    preset = Preset.model_validate(resource(entries, binding.preset, 'building.Preset'))
    contract = Contract.model_validate(resource(entries, binding.contract, 'building.Contract'))
    _check_native(state, preset)
    if world['slug'] != state['world_id'] or world['layout'] != policy.layout:
        raise ValueError(f'{binding.policy} 的地图与故事不符')
    rooms = resource(entries, policy.layout, 'narrative.Map').get('scenes', {})
    if len(rooms) > MAX_SCENES or not policy.scenes.keys() <= rooms.keys() <= state['scenes'].keys():
        raise ValueError(f'{binding.policy} 场景越界或超限')

    sources, policies, catalog, strict = {}, {}, {}, []
    for scene in sorted(rooms):
        rule = policy.scenes.get(scene) or ScenePolicy()
        policies[scene] = rule.completion
        catalog[scene] = rule.catalog
        if rule.strict:
            strict.append(scene)
        if unknown := set(rule.catalog) - preset.templates.keys():
            raise ValueError(f'{scene} 清单包含未知模板：{sorted(unknown)}')
        for key, source in rule.sources.items():
            path = f'{scene}.{key}'
            detail = rooms[scene].get('details', {}).get(key)
            if not detail or state['scenes'][scene].get('details', {}).get(key) != detail:
                raise ValueError(f'{path} 缺少对应背景')
            template = preset.templates.get(source.template)
            if not template or (source.water_ml is not None and template.kind != 'device'):
                raise ValueError(f'{path} 来源模板无效或不支持储水')
            sources[path] = source.model_dump(exclude_unset=True)
    return dict(enabled=True, policies=policies, sources=sources, used=[], groups={}, catalog=catalog,
                guidance=contract.guidance, strict_scenes=strict,
                **preset.model_dump(include={'templates', 'recipes'}))


def initialize(state):
    """No disk lookups, partial installation, or resetting an existing branch ledger."""
    runtime = state.get('resources')
    if not runtime or 'building' in runtime:
        return
    entries = runtime.get('catalog', {}).get('resources', {})
    selected = None
    for entry in entries.values():
        if entry['type'] != 'building.Binding':
            continue
        story = resource(entries, entry['data']['story'], 'narrative.Story')
        if story['slug'] != state['story_id']:
            continue
        binding = Binding.model_validate(entry['data'])
        if selected is not None:
            raise ValueError(f'{binding.story} 重复绑定世界构建契约')
        selected = binding
    if selected:
        runtime['building'] = _assemble(state, entries, selected)
