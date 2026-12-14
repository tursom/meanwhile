"""Resolve a story's local cast against the shared library and its world's overrides."""
from functools import cache
import json
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import Field, model_validator

import rule_ir
import stdlib
import view_ir
from action_contract import Rewrites
from contracts import Nonblank, Strict
from profiles import Card, CardLoader, load_card
from worldgraph import GraphData
from type_system.capabilities import fields_for
from type_system.registry import Archetype, Package, Qualified, TypeRegistry, Namespace
from type_modules import builtin_definitions


ROOT = Path(__file__).resolve().parents[1]
STORIES = ROOT / 'stories'
WORLDS = ROOT / 'worlds'
RULESETS = ROOT / 'rulesets'
TYPE_PACKAGES = ROOT / 'packages'
VIEW_PACKAGES = ROOT / 'views'
DEFAULT = 'old-town'
Identifier = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]


class Presentation(Strict):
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
    type_packages: list[Namespace] = Field(default_factory=list, max_length=16)
    definitions: dict[str, Any] = {}
    currency: Nonblank | None = None
    overrides: dict[Identifier, dict[str, Any]] = {}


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
    relationships: dict[str, dict[str, Any]] = {}
    creation: dict[Identifier, CreationField] = {}
    accounts: str = ''
    long_term: str = ''
    recent: str = ''
    next: str = ''


class Story(Presentation):
    name: Nonblank
    type_packages: list[Namespace] = Field(default_factory=list, max_length=16)
    definitions: dict[str, Any] = {}
    world: Identifier
    rulesets: list[Annotated[str, Field(pattern=rule_ir.ID, max_length=64)]] = Field(
        default_factory=list, max_length=rule_ir.MAX_PACKS)
    initial_control: Identifier
    cast: dict[Identifier, Identifier]
    cast_archetypes: dict[Identifier, Qualified] = {}
    creation: dict[Identifier, CreationField] = {}
    default_start: Nonblank
    starts: dict[Nonblank, Start]

    @model_validator(mode='after')
    def check_cast(self):
        if self.cast_archetypes.keys() - self.cast.keys():
            raise ValueError('原型指定了未知实例')
        if self.initial_control not in self.cast:
            raise ValueError('创角实例 initial_control 必须在 cast 中')
        for name, start in self.starts.items():
            for pair in start.relationships:
                parties = pair.split('->')
                if len(parties) != 2 or not set(parties) <= self.cast.keys():
                    raise ValueError(f'starts.{name}.relationships 端点无效：{pair}')
        return self


@cache
def view_package(name):
    path = VIEW_PACKAGES / f'{name}.ir.json'
    if not name.isidentifier() or not name.isascii() or path.is_symlink() or not path.is_file():
        raise ValueError(f'找不到视图包：{name}')
    with path.open('rb') as stream:
        raw = stream.read(rule_ir.MAX_BYTES + 1)
    if len(raw) > rule_ir.MAX_BYTES:
        raise ValueError(f'视图包过大：{name}')
    try:
        package = view_ir.Package.model_validate(json.loads(raw.decode('utf-8'), object_pairs_hook=rule_ir._unique))
    except RecursionError as exc:
        raise ValueError(f'视图包嵌套过深：{name}') from exc
    if package.id != name:
        raise ValueError('视图包文件名与 ID 不符')
    return package


def view_packages(config):
    ids = dict.fromkeys([*world(config.world).view_packages, *config.view_packages])
    return [view_package(key) for key in ids]


def load_type_packages(names, *, modules=None):
    packages = []
    for name in names:
        if name in stdlib.MODULES:
            raise ValueError(f'类型包使用了标准库命名空间：{name}')
        if not name.isidentifier() or not name.isascii():
            raise ValueError('类型包名无效')
        path = TYPE_PACKAGES / f'{name}.ir.json'
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'找不到类型包：{name}')
        with path.open('rb') as stream:
            raw = stream.read(rule_ir.MAX_BYTES + 1)
        if len(raw) > rule_ir.MAX_BYTES:
            raise ValueError(f'类型包过大：{name}')
        try:
            package = Package.model_validate(json.loads(raw.decode('utf-8'), object_pairs_hook=rule_ir._unique))
        except RecursionError as exc:
            raise ValueError('类型包嵌套过深') from exc
        if package.id != name:
            raise ValueError(f'类型包文件名与 ID 不符：{name}')
        packages.append(package)
    return TypeRegistry(builtin_definitions(stdlib=modules)).install(packages)


def selected_modules(config):
    base = world(config.world)
    return stdlib.select(config.stdlib if config.stdlib is not None else base.stdlib)


def type_definitions(config):
    base = world(config.world)
    packages = list(dict.fromkeys([*base.type_packages, *config.type_packages]))
    modules = selected_modules(config)
    registry = TypeRegistry(load_type_packages(packages, modules=modules))
    for source, namespace in ((base, 'world'), (config, 'story')):
        registry.declare(source.definitions, namespace)
        registry.install_archetypes(source.archetypes, namespace)
    for spec in registry.data['archetypes'].values():
        fields_for(spec['capabilities'], modules)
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


def load_rulesets(names):
    packs = []
    for name in names:
        path = RULESETS / f'{rule_ir.identifier(name)}.ir.json'
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'找不到规则包普通文件：{path.name}')
        try:
            with path.open('rb') as source:
                pack = rule_ir.parse(source.read(rule_ir.MAX_BYTES + 1))
        except (OSError, ValueError) as exc:
            raise ValueError(f'{path.name}: {exc}') from exc
        if pack['id'] != name:
            raise ValueError(f'规则包 ID 和文件名不符：{name}')
        packs.append(pack)
    return rule_ir.validate_bundle(packs)


def read_config(path, model):
    try:
        return model.model_validate(yaml.load(path.read_text(encoding='utf-8'), Loader=CardLoader))
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(f'{path.name}: {exc}') from exc


@cache
def world(world_id):
    return read_config(WORLDS / world_id / 'world.yaml', World)


@cache
def lore(world_id):
    path = WORLDS / world_id / 'lorebook.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('entries'), dict):
        raise ValueError(f'{path} 缺少 entries 对象')
    entries = data['entries']
    for key, entry in entries.items():
        if not (isinstance(entry, dict) and type(entry.get('order')) is int
                and isinstance(entry.get('key'), list) and all(isinstance(k, str) for k in entry['key'])
                and all(isinstance(entry.get(k), bool) for k in ('constant', 'disable'))
                and all(isinstance(entry.get(k), str) for k in ('comment', 'content'))):
            raise ValueError(f'{path} 条目 {key} 格式错误')
    return sorted(entries.values(), key=lambda e: -e['order'])


def overlay(base, edits):
    for key, value in edits.items():
        if key != 'languages' and isinstance(base.get(key), dict) and isinstance(value, dict):
            overlay(base[key], value)
        else:
            base[key] = value


@cache
def local_card(world_id, card_id, *, preset=False):
    card = load_card(card_id, preset=preset)
    edits = world(world_id).overrides.get(card_id, {})
    if {'id', 'schema_version'} & edits.keys():
        raise ValueError('世界不能覆盖人物 ID 或版本')
    data = card.model_dump(exclude_unset=True)
    overlay(data, edits)
    return Card.model_validate(data)


@cache
def story(story_id):
    if story_id not in {path.stem for path in STORIES.glob('*.yaml')}:
        raise ValueError(f'未知故事：{story_id}')
    config = read_config(STORIES / f'{story_id}.yaml', Story)
    if 'external' in config.cast:
        raise ValueError('external 是保留的实例 ID')
    if config.default_start not in config.starts:
        raise ValueError('默认起点不存在')
    lore(config.world)
    return config


def player_template(config, template=None):
    return local_card(config.world, template or config.cast[config.initial_control], preset=True)


def origin_key(story_id, origin):
    return f'{story_id}:{origin}'


def freeze_profile(card, story_id, origin):
    data = card.model_dump(exclude_unset=True)
    key = origin_key(story_id, origin)
    if 'by_origin' in data:
        data['by_origin'] = {key: data['by_origin'][key]} if key in data['by_origin'] else {}
    return data


def profiles(state):
    config = story(state['story_id'])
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
