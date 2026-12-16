"""Resolve a story's local cast against the shared library and its world's overrides."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from functools import cache, wraps
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, model_validator

from domains import rulebook
import modeling as detail
import resource_catalog
import resource_runtime
import stdlib
import user_scope
import view_ir
from action_contract import Rewrites
from contracts import Nonblank, ShortText, Strict
from profiles import Card
from worldgraph import GraphData
from type_system.capabilities import fields_for
from type_system.registry import Archetype, Qualified, TypeRegistry, Namespace
from type_modules import builtin_definitions


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = 'old-town'
Identifier = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
_SLUG = TypeAdapter(Identifier)


class Presentation(Strict):
    modeling: detail.Options = Field(default_factory=dict, exclude_if=lambda value: not value)
    domains: dict[str, Any] = Field(default_factory=dict)
    bindings: dict[Qualified, Qualified] = Field(default_factory=dict)
    content: list[Namespace] = Field(default_factory=list, max_length=64)
    rewrites: Rewrites = Field(default_factory=Rewrites)
    stdlib: list[Namespace] | None = Field(default=None, max_length=64)
    archetypes: dict[Qualified, Archetype] = Field(default_factory=dict, max_length=64)
    default_archetype: Qualified | None = None
    view_packages: list[Namespace] = Field(default_factory=list, max_length=16)
    views: view_ir.Views = Field(default_factory=view_ir.Views)


def rewrite_library(config):
    library = stdlib.rewrites(selected_modules(config))
    for owner, source in ((world(config.world), '世界'), (config, '故事')):
        for group, entries in owner.rewrites.model_dump().items():
            overlap = set(library[group]) & set(entries)
            if overlap:
                raise ValueError(f'标准库、世界和故事的 {group} 重名：{sorted(overlap)}')
            if group == 'scheduled':
                library[group].extend(entries)
            else:
                library[group].update(entries)
    return Rewrites.model_validate(library).model_dump()


class World(Presentation):
    name: Nonblank
    layout: Qualified | None = None
    lore: dict[str, Qualified] = {}
    definitions: dict[str, Any] = {}
    currency: Nonblank | None = None
    overrides: dict[Qualified, dict[str, Any]] = {}


class CreationField(Strict):
    field: Nonblank
    label: Nonblank
    type: Nonblank | None = None
    mode: Literal['required', 'optional', 'default', 'fixed', 'hidden', 'random', 'derived', 'generated'] = 'optional'
    detail: str = ''
    default: str | int | bool | list[str] | None = None
    options: list[Nonblank] = []
    min: int | None = None
    max: int | None = None
    source: Identifier | None = None
    mapping: dict[str, str | int | bool | list[str]] = {}

    @model_validator(mode='after')
    def check(self):
        from creation_forms import CONTROLS

        component = self.field.startswith('components.')
        if self.type not in CONTROLS and not (component and self.type is None):
            raise ValueError(f'缺少或未知创角控件：{self.type}')
        inferred_choices = component or self.field.startswith('languages.')
        if self.type == 'Enum' and not self.options and not inferred_choices:
            raise ValueError('枚举字段需要选项')
        if self.mode == 'random' and not inferred_choices and not self.options and (
                self.type != 'Integer' or self.min is None or self.max is None):
            raise ValueError('随机字段需要选项或整数范围')
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError('数值范围无效')
        if self.mode == 'derived' and not self.source:
            raise ValueError('派生字段需要 source')
        if self.mode in ('fixed', 'hidden', 'default') and self.default is None:
            raise ValueError('固定、隐藏或默认字段必须声明 default')
        return self


class Start(Strict):
    scene: Identifier | None = None
    components: dict[str, Any] = {}
    graph: GraphData = Field(default_factory=GraphData)
    day: int = 1
    weekday: str | None = None
    occasion: str | None = None
    weather: str | None = None
    clock: str | None = None
    items: dict[Identifier, dict[str, Any]] = {}
    characters: dict[Identifier, dict[str, Any]] = {}
    modeling: dict[detail.PartRef, detail.Override] = Field(default_factory=dict, exclude_if=lambda value: not value)
    relationships: dict[str, dict[str, Any]] = {}
    creation: dict[Identifier, CreationField] = {}
    accounts: str = ''
    long_term: str = ''
    recent: str = ''
    next: str = ''

    @model_validator(mode='after')
    def check_modeling(self):
        detail.overrides(self)
        return self


class CastRule(Strict):
    optional: bool = False
    min_age: int | None = Field(default=None, ge=1)
    max_age: int | None = Field(default=None, ge=1)


class Recognition(Strict):
    version: Literal['visual/1']
    attribution: Literal['reader', 'subject'] = 'reader'
    marks: dict[Qualified, ShortText] = {}
    surroundings: bool = False
    topics: list[ShortText] = Field(default_factory=list, max_length=64)
    actions: list[Literal['inventory.Give', 'spatial.SetDoor']] = Field(default_factory=list, max_length=2)


class Story(Presentation):
    recognition: Recognition | None = Field(default=None, exclude_if=lambda value: value is None)
    name: Nonblank
    definitions: dict[str, Any] = {}
    world: Identifier
    rulesets: list[Annotated[str, Field(pattern=rulebook.ID, max_length=64)]] = Field(
        default_factory=list, max_length=rulebook.MAX_PACKS)
    initial_control: Identifier
    cast: dict[Identifier, Identifier | Qualified]
    cast_archetypes: dict[Identifier, Qualified] = {}
    cast_rules: dict[Identifier, CastRule] = {}
    creation: dict[Identifier, CreationField] = {}
    default_start: Nonblank
    starts: dict[Nonblank, Start]

    @model_validator(mode='after')
    def check_cast(self):
        if self.cast_archetypes.keys() - self.cast.keys():
            raise ValueError('原型指定了未知实例')
        if self.initial_control not in self.cast:
            raise ValueError('创角实例 initial_control 必须在 cast 中')
        for who, rule in self.cast_rules.items():
            if who not in self.cast or who == self.initial_control:
                raise ValueError(f'无效的 NPC 选角位：{who}')
            if rule.min_age and rule.max_age and rule.min_age > rule.max_age:
                raise ValueError(f'选角年龄范围无效：{who}')
        for name, start in self.starts.items():
            for pair in start.relationships:
                parties = pair.split('->')
                if len(parties) != 2 or not set(parties) <= self.cast.keys():
                    raise ValueError(f'starts.{name}.relationships 端点无效：{pair}')
        return self


@dataclass(frozen=True)
class _Library:
    manifests: dict[str, dict]
    catalog: dict
    owner: tuple[str, str] | None


_active: ContextVar[_Library | None] = ContextVar('setting.library', default=None)


def _owner():
    storage = user_scope.current()
    return None if storage is None else (storage.deployment_id, storage.user_id)


def _current_library():
    active = _active.get()
    if active is None and user_scope.current() is not None:
        # Direct engine reads outside the management bridge still need a closed user snapshot.
        from resource_library import scoped_manifests
        with scoped_manifests():
            return _active.get()
    if active is not None and active.owner != _owner():
        raise ValueError('当前用户缺少授权的资源清单')
    return active


def has_library():
    return _active.get() is not None


def _local_cache(fn):
    """Only unscoped, non-request lookups can share the legacy process cache."""
    local = cache(fn)

    @wraps(fn)
    def lookup(*args, **kwargs):
        return (local if not has_library() and user_scope.current() is None else fn)(*args, **kwargs)

    lookup.cache_clear = local.cache_clear
    lookup.cache_info = local.cache_info
    return lookup


def load_catalog(names=None):
    """Fresh assembly: casting may annotate this catalog, never the candidate library."""
    active = _current_library()
    catalog = (resource_catalog.load(names) if active is None else
               resource_catalog.load_closed(active.manifests, names))
    resource_runtime.validate(catalog)
    return catalog


@_local_cache
def library():
    active = _current_library()
    return load_catalog() if active is None else active.catalog


def _index(kind, catalog, *, strict=False):
    result = {}
    for key, data in resource_runtime._entries(catalog, 'narrative.' + kind):
        slug = data.get('slug')
        if not isinstance(slug, str):
            raise ValueError(f'{key} 的{kind}短名无效：{slug!r}')
        if strict:
            try:
                _SLUG.validate_python(slug, strict=True)
            except ValueError as exc:
                raise ValueError(f'{key} 的{kind}短名无效：{slug!r}') from exc
        if slug in result:
            raise ValueError(f'重复的{kind}短名：{slug}（{result[slug]}、{key}）')
        result[slug] = key
    return result


def story_ids():
    return sorted(_index('Story', library()))


def resolve_story(story_id, catalog):
    key = _index('Story', catalog).get(story_id)
    if not key:
        raise ValueError(f'未知故事：{story_id}')
    data = dict(catalog['resources'][key]['data'])
    data.pop('slug')
    ref = data.get('world')
    target = catalog['resources'].get(ref) if isinstance(ref, str) else None
    if not target or target['type'] != 'narrative.World':
        raise ValueError(f'{key} 的世界引用无效：{ref}')
    data['world'] = target['data'].get('slug')
    config = Story.model_validate({**data, 'content': [key.partition('.')[0]]})
    if 'external' in config.cast or config.default_start not in config.starts:
        raise ValueError('故事使用保留实例名或缺少默认起点')
    return config


def resolve_world(world_id, catalog):
    key = _index('World', catalog).get(world_id)
    if not key:
        raise ValueError(f'未知世界：{world_id}')
    data = dict(catalog['resources'][key]['data'])
    data.pop('slug')
    return World.model_validate({**data, 'content': [key.partition('.')[0]]})


@_local_cache
def story(story_id):
    return resolve_story(story_id, library())


@_local_cache
def world(world_id):
    return resolve_world(world_id, library())


def pinned_story(state):
    catalog = state.get('resources', {}).get('catalog')
    if isinstance(catalog, dict) and 'casting' in catalog:
        return Story.model_validate(catalog['casting']['story'])
    if isinstance(catalog, dict) and 'resources' in catalog and _index('Story', catalog):
        return resolve_story(state['story_id'], catalog)
    return story(state['story_id'])


def pinned_world(state):
    catalog = state.get('resources', {}).get('catalog')
    if isinstance(catalog, dict) and 'resources' in catalog and _index('World', catalog):
        return resolve_world(state['world_id'], catalog)
    return world(state['world_id'])


def lore(world_id, catalog=None):
    catalog = catalog or library()
    refs = resolve_world(world_id, catalog).lore
    return sorted((catalog['resources'][key]['data'] for key in refs.values()), key=lambda e: -e['order'])


def view_packages(config, catalog=None):
    catalog = catalog or content(config)
    return [view_ir.Package.model_validate(data) for _, data in resource_runtime._entries(catalog, 'narrative.Views')]


def load_rulesets(names, *, catalog=None):
    if catalog is None:
        catalog = load_catalog([rulebook.identifier(name).partition('.')[0] for name in names])
    packs = resource_runtime.rulesets(catalog)
    if set(names) - {p['id'] for p in packs}:
        raise ValueError('引用了未装配的规则包')
    return rulebook.validate_bundle(packs)


def selected_modules(config):
    base = world(config.world)
    return stdlib.select(config.stdlib if config.stdlib is not None else base.stdlib)


def content(config):
    names = [*world(config.world).content, *config.content]
    return load_catalog(names)


def _check_story(config):
    import creation
    import scenes

    catalog = content(config)
    definitions = type_definitions(config, catalog=catalog)
    load_rulesets(config.rulesets, catalog=catalog)
    rewrite_library(config)
    view_packages(config, catalog)
    for who, key in config.cast.items():
        archetype(config, who, cast_card(config, key, catalog=catalog), definitions)
    base = world(config.world)
    for origin, start in config.starts.items():
        if not start.characters.keys() <= config.cast.keys():
            raise ValueError(f'起点 {origin} 和故事的出场人物不一致')
        scenes.start_layout(start, base, catalog, definitions)
        creation.fields(config, origin, definitions=definitions)


def prepare_library(manifests: dict[str, dict], *, workspace=False):
    if not isinstance(manifests, dict):
        raise ValueError('资源组合必须是字典')
    manifests = deepcopy(manifests)
    catalog = resource_catalog.load_closed(manifests)
    if workspace:
        resource_catalog.validate_workspace(catalog)
    resource_runtime.validate(catalog)
    return _Library(manifests, catalog, _owner())


@contextmanager
def use_library(prepared: _Library):
    if prepared.owner != _owner():
        raise ValueError('资源清单不属于当前用户')
    token = _active.set(prepared)
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def use_manifests(manifests: dict[str, dict]):
    """Scope all opening lookups to one validated, closed snapshot of a combination."""
    prepared = prepare_library(manifests)
    with use_library(prepared):
        catalog = prepared.catalog
        for slug, key in _index('World', catalog, strict=True).items():
            try:
                stdlib.select(world(slug).stdlib)
            except ValueError as exc:
                raise ValueError(f'{key}: {exc}') from exc
        for slug, key in _index('Story', catalog, strict=True).items():
            try:
                _check_story(story(slug))
            except ValueError as exc:
                raise ValueError(f'{key}: {exc}') from exc
        yield


def type_definitions(config, *, catalog=None):
    base = world(config.world)
    modules = selected_modules(config)
    embedded = resource_runtime.type_packages(catalog if catalog is not None else content(config))
    registry = TypeRegistry(builtin_definitions(stdlib=modules))
    registry.install(embedded)
    for source, namespace in ((base, 'world'), (config, 'story')):
        registry.declare(source.definitions, namespace)
        registry.install_archetypes(source.archetypes, namespace)
    for spec in registry.data['archetypes'].values():
        fields_for(spec['capabilities'], modules)
    for origin, start in config.starts.items():
        for ref in start.modeling:
            node = start.graph.nodes[ref.removeprefix('node:')]
            if registry.data['nodes'].get(node.type, {}).get('role') != 'part':
                raise ValueError(f'starts.{origin}.modeling 需要部位节点：{ref}')
    return registry.data


def archetype(config, instance, card, definitions):
    base = world(config.world)
    name = (config.cast_archetypes.get(instance) or card.archetype or config.default_archetype
            or base.default_archetype or 'core.Entity')
    spec = definitions['archetypes'].get(name)
    if spec is None:
        raise ValueError(f'{instance} 的原型未定义：{name}')
    return name, Archetype.model_validate(spec)


def native_fields(config, instance, card, definitions=None):
    _, spec = archetype(config, instance, card, definitions if definitions is not None else type_definitions(config))
    return fields_for(spec.capabilities) | {'extensions'}


def overlay(base, edits):
    for key, value in edits.items():
        if key != 'languages' and isinstance(base.get(key), dict) and isinstance(value, dict):
            overlay(base[key], value)
        else:
            base[key] = value


def card_ids(catalog):
    return sorted(key for key, entry in catalog['resources'].items()
                  if not entry['type'].startswith('core.') and 'identity' in entry['data'])


def load_card(card_id, catalog=None):
    catalog = catalog or library()
    if card_id not in card_ids(catalog):
        raise ValueError(f'未装配的人物资源：{card_id}')
    data = catalog['resources'][card_id]['data']
    return Card.model_validate({**data, 'id': card_id, 'schema_version': 1})


def cast_card(config, card_id, *, catalog=None):
    catalog = catalog if catalog is not None else content(config)
    card = load_card(card_id, catalog)
    edits = world(config.world).overrides.get(card_id, {})
    if {'id', 'schema_version'} & edits.keys():
        raise ValueError('世界不能覆盖人物 ID 或版本')
    data = card.model_dump(exclude_unset=True)
    overlay(data, edits)
    return Card.model_validate(data)


def player_template(config, template=None, *, catalog=None):
    return cast_card(config, template or config.cast[config.initial_control], catalog=catalog)


def origin_key(story_id, origin):
    return f'{story_id}:{origin}'


def freeze_profile(card, story_id, origin):
    data = card.model_dump(exclude_unset=True)
    key = origin_key(story_id, origin)
    if 'by_origin' in data:
        data['by_origin'] = {key: data['by_origin'][key]} if key in data['by_origin'] else {}
    return data


def profiles(state):
    config = pinned_story(state)
    # The scenario's {{user}} refers to the original participant, even after a switch.
    original = state['characters'][config.initial_control]['profile']['identity']['name']
    # Same-named starts in different stories do not inherit one another's memories.
    origin = origin_key(state['story_id'], state['origin'])
    for who, person in state['characters'].items():
        card = Card.model_validate(person['profile'])
        data = card.context(origin, original, who)
        data['archetype'] = person['archetype']
        if 'intimacy' not in person:
            data.pop('intimacy_state', None)
        data['controller'] = 'player' if who == state['controlled_id'] else 'narrator'
        if who in state['visitors']:
            data.get('portrayal', {}).pop('scenario', None)
            data.get('portrayal', {}).pop('examples', None)
            data['origin_memories'] = state['visitors'][who]['memories']
        yield data
