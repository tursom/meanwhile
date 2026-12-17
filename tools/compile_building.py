"""Expand a building draft and run its opening against the v2 RPG blueprints.

.venv/bin/python tools/compile_building.py content/kitchen/story.yaml --preview --slot brewer --slot cup
.venv/bin/python tools/compile_building.py home.yaml -o home/package.yaml

The minimal input is preset + places. id defaults to home; the first place is
the default start. Keep the generated package_id in the source for subsequent
editions, and bump version when changing definitions. The default output is
the reproducible authoring manifest. --preview also emits the v2 bootstrap
blueprint, initial nodes and typed command batches. No saves are created.

The adapter reads the checked-in reality.Basic definitions as data. Facility
anchors and modeling hints stay in the authoring output. V2 uses room-level
placement, preallocated item slots and host-scheduled minute deadlines.
Wardrobe measurements require both shoe limits. Other garment dimensions,
turn-based expiry, scoped deletion and summarization are unsupported.
"""

import argparse
from pathlib import Path
from typing import Annotated, Literal, TypedDict
from uuid import UUID, uuid4, uuid5

import meanwhile_v2
import msgpack
import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import BlueprintLoader
from meanwhile.apps.core.native import NativeEngine
from meanwhile.contracts import ApplyRequest, AuthorityToken, CommandBatch, CommandCall, ScopeGrant, StoreOptions, Value
from meanwhile.contracts import packaging
from meanwhile.sdk import Blueprint, field, statement

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / 'content'
Key = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
Namespace = Annotated[packaging.PackageId, Field(max_length=32)]
Detail = Annotated[str, Field(pattern=r'^[^\r\n\t]*\S[^\r\n\t]*$', max_length=160)]
Amount = Annotated[int, Field(ge=0, le=1_000_000)]
Grade = Literal['minimal', 'standard', 'detailed']


class Strict(BaseModel, strict=True, extra='forbid', hide_input_in_errors=True):
    pass


class Modeling(TypedDict, total=False):
    __pydantic_config__ = ConfigDict(strict=True, extra='forbid')
    preset: Literal['daily', 'survival', 'minimal', 'detailed', 'custom']
    domains: dict[Namespace, Grade]


class Override(Strict):
    domains: dict[Namespace, Grade]


class Source(Strict):
    name: Detail
    template: Key
    water_ml: Amount | None = None
    capacity_ml: Amount | None = None
    ambiguous: bool = False

    @model_validator(mode='after')
    def balance(self):
        if self.model_fields_set & {'water_ml', 'capacity_ml'}:
            if self.water_ml is None or self.capacity_ml is None or self.water_ml > self.capacity_ml:
                raise ValueError('须同时声明水量和容量，水量不得超过容量')
        return self


class Policy(Strict):
    completion: Literal['commonsense', 'listed', 'forbidden'] = 'forbidden'
    catalog: list[Key] = Field(default_factory=list, max_length=128)
    strict: bool = False
    sources: dict[Key, Source] = Field(default_factory=dict, max_length=24)


class Place(Policy):
    name: Detail
    facilities: dict[Key, Detail] = Field(default_factory=dict, max_length=64)
    details: dict[Key, Detail] = Field(default_factory=dict, max_length=24)


class Passage(Strict):
    a: Key
    b: Key
    door: Literal['open', 'closed', 'locked']


class Material(Strict):
    kind: Detail
    portions: Amount


class Residue(Strict):
    scene: Key
    key: Key
    text: Detail


class Lifecycle(Strict):
    # std.building.Demote takes an absolute deadline and an ordinary detail.
    policy: Literal['idle', 'temporary']
    minutes: int = Field(gt=0, lt=2**63)
    action: Literal['demote']
    detail: Residue


class Permanent(Strict):
    policy: Literal['permanent']


STYLES = {
    'wardrobe.ButtonShirt': ('衬衫', 'top', True), 'wardrobe.Overshirt': ('宽松衬衫', 'top', True),
    'wardrobe.TShirt': ('短袖 T 恤', 'top', False), 'wardrobe.CrewSweater': ('套头毛衣', 'top', True),
    'wardrobe.Hoodie': ('连帽衫', 'top', True), 'wardrobe.ZipJacket': ('拉链夹克', 'coat', True),
    'wardrobe.Jeans': ('牛仔裤', 'bottom', False), 'wardrobe.FloorSocks': ('地板袜', 'socks', False),
    'wardrobe.AnkleSocks': ('短袜', 'socks', False), 'wardrobe.HouseSlippers': ('居家拖鞋', 'shoes', False),
    'wardrobe.Sneakers': ('运动鞋', 'shoes', False), 'wardrobe.AnkleBoots': ('短靴', 'shoes', False),
    'wardrobe.Scarf': ('围巾', 'accessory', False),
}
FIT = {'oversized': '宽大', 'loose': '宽松', 'fitted': '修身', 'regular': '', None: ''}
Text = Annotated[str, Field(pattern=r'\S', max_length=120)]
Length = Annotated[int, Field(ge=1, le=10000)]


class Clothing(Strict):
    key: Key | None = None
    type: Text
    color: Text = ''
    side: Literal['left', 'right', 'either'] = 'either'
    fit: Literal['oversized', 'loose', 'fitted', 'regular'] | None = None
    size: Text | None = None
    material: Text | None = None
    min_mm: Length | None = None
    max_mm: Length | None = None
    fastening: Literal['open', 'closed', 'locked', 'none'] = 'none'

    @model_validator(mode='after')
    def check(self):
        if self.type not in STYLES:
            raise ValueError(f'未知衣物模板：{self.type}')
        name, slot, _ = STYLES[self.type]
        if len(self.color + FIT[self.fit] + name) > 120:
            raise ValueError('衣物名称过长')
        if ((slot == 'shoes' and self.key) or
                (slot != 'shoes' and (self.side != 'either' or self.min_mm or self.max_mm))):
            raise ValueError('左右脚和脚长只适用于鞋，鞋位按左右脚确定')
        if (self.min_mm is None) != (self.max_mm is None) or self.min_mm and self.min_mm > self.max_mm:
            raise ValueError('v2 ShoeLimits 需要完整且有序的脚长区间')
        return self


class Item(Strict):
    name: Detail
    clothing: Clothing | None = None
    modeling: Override | None = None
    carried: bool = False
    scene: Key | None = None
    anchor: Key | None = None
    material: Material | None = None
    lifecycle: Lifecycle | Permanent | None = None


class Draft(Strict):
    id: Namespace = 'home'
    package_id: packaging.PermanentId = Field(default_factory=lambda: str(uuid4()))
    version: Annotated[packaging.Version, Field(max_length=32)] = '1.0.0'
    name: Detail = '日常生活'
    player: Detail = '住户'
    clothing: (Annotated[str, Field(pattern=r'\S', max_length=400)]
               | Annotated[list[Clothing], Field(min_length=1, max_length=32)] | None) = None
    modeling: Modeling = Field(default_factory=dict)
    preset: packaging.ResourceId
    places: dict[Key, Place] = Field(min_length=1, max_length=128)
    passages: dict[Key, Passage] = Field(default_factory=dict, max_length=256)
    start: Key | None = None
    items: dict[Key, Item] = Field(default_factory=dict, max_length=128)


def parse(raw):
    if len(raw) > 256 * 1024:
        raise ValueError('简写超过 256 Ki 字符')
    try:
        return Draft.model_validate(yaml.load(raw, Loader=packaging.ManifestLoader))
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError('简写格式错误或嵌套过深') from exc


def _start(draft):
    first = draft.start or next(iter(draft.places))
    inventory, items, components = [], {}, {}
    for key, item in draft.items.items():
        data = items[key] = item.model_dump(include={'name', 'lifecycle', 'clothing', 'modeling'},
                                            exclude_none=True, exclude_unset=True)
        if item.carried:
            if item.scene or item.anchor:
                raise ValueError(f'{key} 随身物品不能另设位置')
            inventory.append(key)
        else:
            location = data['location'] = dict(scene=item.scene or first, relation='at')
            if item.anchor:
                location.update(anchor=item.anchor, relation='on')
        if item.material:
            components['item:' + key] = {'reality.Material': item.material.model_dump()}
    player = {'inventory': inventory}
    if draft.clothing is not None:
        player.update(draft.model_dump(include={'clothing'}, exclude_unset=True))
    return dict(scene=first, clock='08:00', characters={'player': player},
                items=items, components=components)


# These data-only inputs include a pre-blueprint TypePackage and native/1
# contract. Bind the reviewed definitions, never evaluate an imported IR.
BUILTINS = {
    'building': 'b8094318a966b118556657ae49eed8bfad01d1940a964f16d614649fc3abf135',
    'narrative': 'ea9066ab5279da60d26291b2a87111e3d07f9cc5cf62f473bbccd65c3466e568',
    'reality': '45982d3a5b9442f0d2a833011c898369890f5d19f1561443fe453b2a48ec88d4',
}


def _catalog(root):
    packages, entries = {}, {}
    for name, digest in BUILTINS.items():
        path = root / name / 'package.yaml'
        if (path.parent.is_symlink() or path.is_symlink() or not path.is_file()
                or path.stat().st_nlink != 1 or path.stat().st_size > packaging.MAX_BYTES):
            raise ValueError(f'需要独立的依赖清单：{name}')
        pack = packaging.parse_manifest(path.read_text(encoding='utf-8'))
        if packaging.fingerprint(pack) != digest:
            raise ValueError(f'不支持的构建依赖修订：{name}')
        packages[name] = pack
        entries.update((item['id'], item['data']) for item in pack['resources'])
    return packages, entries


def _expand(draft, packages, entries):
    if draft.preset != 'reality.Basic':
        raise ValueError('v2 构建适配器只支持 reality.Basic')
    preset = entries[draft.preset]
    if draft.id in packages or '__' in draft.id or draft.package_id in {p['package_id'] for p in packages.values()}:
        raise ValueError(f'故事包名与依赖冲突：{draft.id}')
    layout, policies = {}, {}
    for key, place in draft.places.items():
        layout[key] = place.model_dump(include={'name', 'facilities', 'details'}, exclude_unset=True)
        policies[key] = place.model_dump(include=set(Policy.model_fields), exclude_unset=True)
    passages = {k: p.model_dump() for k, p in draft.passages.items()}
    seen = set()
    for key, link in draft.passages.items():
        pair = frozenset((link.a, link.b))
        if len(pair) != 2 or not pair <= layout.keys() or pair in seen:
            raise ValueError(f'无效或重复的通道：{key}')
        seen.add(pair)

    prefix = draft.id + '.'
    modules = list(preset['modules'])
    options = {'modeling': draft.modeling} if draft.modeling else {}
    if draft.clothing is not None or any(item.clothing is not None for item in draft.items.values()):
        # Add the requested ability only to this generated story, not the shared preset.
        actor = entries[preset['actor']]
        if 'equipment' not in modules:
            modules.append('equipment')
        if 'equipment.Wearable' not in actor['capabilities']:
            local = {**actor, 'capabilities': [*actor['capabilities'], 'equipment.Wearable']}
            options.update(archetypes={'story.DressedResident': local},
                           cast_archetypes={'player': 'story.DressedResident'})

    def entry(suffix, kind, **data):
        return dict(id=prefix + suffix, resource_id=str(uuid5(UUID(draft.package_id), suffix)),
                    resource_version=draft.version, type=kind, data=data)

    return dict(format=packaging.PACKAGE_FORMAT, id=draft.id, package_id=draft.package_id, version=draft.version,
                requires={k: p['version'] for k, p in packages.items()},
                dependency_ids={k: p['package_id'] for k, p in packages.items()}, resources=[
                    entry('Player', 'narrative.Character', identity={'name': draft.player}, archetype=preset['actor']),
                    entry('Map', 'narrative.Map', scenes=layout, passages=passages),
                    entry('World', 'narrative.World', slug=draft.id, name=draft.name, layout=prefix + 'Map',
                          lore={}, stdlib=modules),
                    entry('Story', 'narrative.Story', slug=draft.id, name=draft.name, world=prefix + 'World',
                          cast={'player': prefix + 'Player'}, initial_control='player', default_start='清晨',
                          starts={'清晨': _start(draft)}, **options),
                    entry('Policy', 'building.Policy', layout=prefix + 'Map', scenes=policies),
                    entry('Binding', 'building.Binding', story=prefix + 'Story', preset=draft.preset,
                          contract=preset['contract'], policy=prefix + 'Policy'),
                ])


def _modeling(draft):
    preset = draft.modeling.get('preset', 'daily')
    daily = ('clothing', 'footwear', 'inventory', 'relationships', 'needs')
    survival = ('environment', 'equipment_wear', 'supplies', 'body_load')
    domains = dict.fromkeys((*daily, *survival, 'physiology'), 'detailed' if preset == 'detailed' else 'minimal')
    if preset in ('daily', 'survival'):
        domains.update(dict.fromkeys(daily, 'standard'))
    if preset == 'survival':
        domains.update(dict.fromkeys(survival, 'detailed'))
    domains.update(draft.modeling.get('domains', {}))
    return dict(preset=preset, domains=domains, overrides={
        'item:' + key: item.modeling.domains for key, item in draft.items.items() if item.modeling})


def ref(key):
    return Value(t='ref', v=dict(origin='persistent', scope='world', id=dict(kind='node', id=key)))


def _garment(piece, side):
    _, slot, sleeves = STYLES[piece.type]
    parts = {'std.clothing.Garment': dict(slot=slot, sleeves=sleeves, side=side, fastening=piece.fastening)}
    if piece.min_mm is not None:
        parts['std.clothing.ShoeLimits'] = dict(min_mm=piece.min_mm, max_mm=piece.max_mm)
    if piece.size or piece.fit or piece.material:
        parts['std.clothing.Fit'] = dict(size=piece.size or '', cut=piece.fit or '', material=piece.material or '')
    return parts


def _dress(nodes, clothing):
    actor = ref('player')
    slots = dict.fromkeys(('inner', 'top', 'coat', 'bottom', 'socks', 'left', 'right'), actor)
    worn = set()
    for index, piece in enumerate(clothing if isinstance(clothing, list) else []):
        name, slot, _ = STYLES[piece.type]
        shoes = slot == 'shoes'
        sides = ('left', 'right') if shoes and piece.side == 'either' else (piece.side,)
        for side in sides:
            key = side + '_shoe' if shoes else piece.key or f'wear_{index + 1}'
            position = side if shoes else slot
            if (key in worn or len(worn) >= 32 or not shoes and key in ('left_shoe', 'right_shoe')
                    or position in slots and slots[position] != actor):
                raise ValueError(f'重复、无效或过多的穿戴位置：{key}')
            worn.add(key)
            node = 'worn:' + key
            if position in slots:
                slots[position] = ref(node)
            nodes[node] = {
                'std.inventory.Item': {'name': piece.color + FIT[piece.fit] + name},
                'std.inventory.Placement': dict(at=actor, relation='carried', worn=True),
                **_garment(piece, side),
            }
    nodes['player']['std.clothing.Attire'] = dict(
        description=clothing if isinstance(clothing, str) else '', slot='', remaining='', remaining_slot='',
        count=len(worn), **slots)


def _opening(draft, building, equipped):
    first = draft.start or next(iter(draft.places))
    if first not in draft.places:
        raise ValueError('起点不存在')
    scene = ref('scene:' + first)
    nodes = {'player': {'std.inventory.Carrier': dict(scene=scene), 'std.spatial.Spatial': dict(scene=scene),
                        'std.inventory.Hands': dict(left=ref('player'), right=ref('player'))}}
    if equipped:
        _dress(nodes, draft.clothing)
    templates = building['templates']
    for key, place in draft.places.items():
        if place.catalog and place.completion != 'listed' or len(set(place.catalog)) != len(place.catalog):
            raise ValueError(f'{key} 清单只能用于 listed，且不能重复')
        scene = ref('scene:' + key)
        nodes['scene:' + key] = {
            'std.spatial.Scene': dict(name=place.name),
            'std.building.Catalog': dict(policy=place.completion, strict=place.strict, high_water=0),
        }
        for mode, keys in [('listed', place.catalog), ('detail', place.sources),
                           ('commonsense', templates if place.completion == 'commonsense' else ())]:
            for local in keys:
                source = place.sources[local] if mode == 'detail' else None
                template = source.template if source else local
                if template not in templates or source and local not in place.details:
                    raise ValueError(f'{key}.{local} 缺少模板或对应背景')
                device = templates[template]['kind'] == 'device'
                if mode == 'commonsense' and device:
                    continue
                parts = nodes[f'{mode}:{key}.{local}'] = {'std.building.Source': dict(
                    scene=scene, mode=mode, template=template, device=device, count=1, revision=0,
                    name=source.name if source else templates[template]['name'],
                    ambiguous=source.ambiguous if source else False)}
                if source and source.water_ml is not None:
                    if not device:
                        raise ValueError(f'{key}.{local} 普通物品不能储水')
                    parts['std.building.SourceTank'] = dict(water_ml=source.water_ml, capacity_ml=source.capacity_ml)
    for key, route in draft.passages.items():
        nodes['passage:' + key] = {'opening.Passage': dict(
            a=ref('scene:' + route.a), b=ref('scene:' + route.b), door=route.door)}
    for key, recipe in building['recipes'].items():
        nodes['recipe:' + key] = {'std.building.Recipe': recipe}
    for key, item in draft.items.items():
        room = item.scene or first
        if room not in draft.places or item.anchor and item.anchor not in draft.places[room].facilities:
            raise ValueError(f'{key} 引用了未知场景或设施')
        # Inventory has no facility anchors. Preserve the exact placement in
        # the map and use its containing room for reachability and demotion.
        parts = nodes['item:' + key] = {
            'std.inventory.Item': dict(name=item.name),
            'std.inventory.Placement': dict(at=ref('player' if item.carried else 'scene:' + room),
                                            relation='carried' if item.carried else 'at', worn=False),
        }
        if item.material:
            parts['std.building.Material'] = item.material.model_dump()
        if item.clothing:
            if item.clothing.key:
                raise ValueError('独立物品不能指定穿戴键')
            parts.update(_garment(item.clothing, item.clothing.side))
        if isinstance(item.lifecycle, Lifecycle):
            life = item.lifecycle
            detail = life.detail
            source = f'detail:{room}.{detail.key}'
            if (item.carried or item.material or item.clothing or room != detail.scene or source in nodes
                    or detail.key in draft.places[room].details):
                raise ValueError('v2 仅支持原场景内无冲突的普通物品降级')
            nodes[source] = {'std.building.Source': dict(scene=ref('scene:' + room), mode='detail',
                template='ordinary', name=item.name, device=False, ambiguous=False, count=0, revision=0)}
            parts['std.building.Lifecycle'] = dict(source=ref(source), state='scheduled', due=life.minutes)
    return nodes


def _passages(blueprint):
    # StoreOptions only seeds nodes. Represent declared passages as immutable
    # endpoint pairs and publish the same arrival events as std.spatial.Move.
    blueprint.component('Passage', target='node', fields={
        'a': field('ref(node)'), 'b': field('ref(node)'), 'door': field('str')})
    blueprint.action('Traverse', required_perm='write',
        params={'actor': 'ref(node)', 'via': 'ref(node)', 'destination': 'ref(node)'}, guards=[
            "has(via, Passage) and get(via, Passage.door) == 'open' and has(destination, std.spatial.Scene)",
            'has(actor, std.spatial.Spatial) and has(actor, std.inventory.Carrier)',
            'get(actor, std.spatial.Spatial.scene) == get(actor, std.inventory.Carrier.scene)',
            '(get(actor, std.spatial.Spatial.scene) == get(via, Passage.a) and destination == get(via, Passage.b))'
            ' or (get(actor, std.spatial.Spatial.scene) == get(via, Passage.b) and destination == get(via, Passage.a))',
        ], body=[
            statement('patch', target='actor', component='std.spatial.Spatial', fields={
                'scene': 'destination', 'anchor': "''", 'facing': "''", 'covered_by': "''"}),
            statement('emit', occurrence='std.spatial.Arrived', fields={'actor': 'actor', 'scene': 'destination'}),
        ])
    blueprint.reaction('std.spatial.Arrived', body=[statement('emit', occurrence='std.inventory.Arrived',
        fields={'actor': 'event.actor', 'scene': 'event.scene'})])


def _bootstrap(nodes, equipped):
    # StoreOptions creates empty nodes. Use author-only actions with typed
    # parameters. Component and field names come exclusively from this adapter.
    blueprint = Blueprint('opening').require('std.inventory').require('std.spatial').require('std.building')
    if equipped:
        blueprint.require('std.clothing')
    if any('opening.Passage' in parts for parts in nodes.values()):
        _passages(blueprint)
    commands, fittings, declared = [], [], set()
    for key, components in nodes.items():
        for component, fields in components.items():
            action = 'Init' + component.rpartition('.')[2]
            args = {'entity': ref(key)}
            for name, value in fields.items():
                args['v_' + name] = value if isinstance(value, Value) else Value(t=type(value).__name__, v=value)
            if action not in declared:
                declared.add(action)
                params = {k: 'ref(node)' if v.t == 'ref' else v.t for k, v in args.items()}
                blueprint.action(action, required_perm='author', params=params,
                                 guards=[f'not has(entity, {component})'], body=[statement(
                                     'patch', target='entity', component=component,
                                     fields={name: 'v_' + name for name in fields})])
            # The store checks requires on each component patch in ID order.
            # Fit sorts before Garment, so attach measurements after garments.
            batch = fittings if component in ('std.clothing.Fit', 'std.clothing.ShoeLimits') else commands
            batch.append(CommandCall(action='opening.' + action, scope='world', args=args))
    return dict(blueprint=blueprint.document(), initial_nodes={'world': list(nodes)},
                batches=[CommandBatch(request_id=name, commands=rows).model_dump()
                         for name, rows in [('opening', commands), ('fit', fittings)] if rows])


def open_preview(opening):
    """Compile and initialize a fresh in-memory store. No draft-supplied file paths."""
    paths = ('inventory', 'spatial', 'building', 'clothing')
    requires = {r['id'] for r in opening['blueprint']['requires']}
    docs = [yaml.load((ROOT / 'packs/rpg' / name / 'blueprint.yaml').read_text(encoding='utf-8'),
                      Loader=BlueprintLoader) for name in paths if 'std.' + name in requires]
    options = StoreOptions(docs=[*docs, opening['blueprint']], initial_nodes=opening['initial_nodes'])
    token = AuthorityToken(principal='preview', purpose='user_write', auth_epoch=1,
                           scope_grants={'world': ScopeGrant(perms=['read', 'write', 'author'])})
    runtime = NativeEngine(meanwhile_v2, msgpack)
    try:
        runtime.open('preview', 'memory:', options)
        for revision, batch in enumerate(opening['batches'], 1):
            request = ApplyRequest(expected_rev=revision, token=token, batch=CommandBatch.model_validate(batch))
            receipt = runtime.apply('preview', request.model_dump())
            if receipt['status'] != 'committed':
                raise ValueError('开局未完成')
    except MeanwhileError as exc:
        raise ValueError(f'{exc.code} {exc.detail}') from exc
    return runtime


def preview(raw, *, root=None, slots=()):
    """Optionally reserve empty building item slots for subsequent v2 actions."""
    draft = parse(raw)
    packages, entries = _catalog(CONTENT if root is None else Path(root))
    manifest = packaging.parse_manifest(packaging.serialize(_expand(draft, packages, entries)))
    preset = entries[draft.preset]
    modules = next(r['data']['stdlib'] for r in manifest['resources'] if r['type'] == 'narrative.World')
    building = dict(enabled=True, templates=preset['templates'], recipes=preset['recipes'],
                    guidance=entries[preset['contract']]['guidance'], used=[], groups={},
                    policies={k: p.completion for k, p in draft.places.items()},
                    catalog={k: p.catalog for k, p in draft.places.items()},
                    strict_scenes=sorted(k for k, p in draft.places.items() if p.strict),
                    sources={f'{k}.{s}': entry.model_dump(exclude_unset=True)
                             for k, p in draft.places.items() for s, entry in p.sources.items()})
    equipped = 'equipment' in modules
    nodes = _opening(draft, building, equipped)
    for key in TypeAdapter(Annotated[list[Key], Field(max_length=128)]).validate_python(slots):
        if 'item:' + key in nodes:
            raise ValueError(f'物品位已占用：{key}')
        nodes['item:' + key] = {'std.inventory.ItemSlot': {'purpose': 'building'}}
    opening = _bootstrap(nodes, equipped)
    open_preview(opening).close('preview')
    return dict(manifest=manifest, building=building, modeling=_modeling(draft),
                modules=sorted(modules), opening=opening)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path)
    parser.add_argument('--slot', action='append', default=[], help='预演时预留空物品位，可重复指定')
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--preview', action='store_true', help='同时展示开局解析的绑定')
    output.add_argument('-o', '--output', type=Path, help='新建 package.yaml，默认打印至标准输出')
    args = parser.parse_args()
    try:
        if args.slot and not args.preview:
            parser.error('--slot 仅用于 --preview')
        with args.source.open(encoding='utf-8') as stream:
            result = preview(stream.read(256 * 1024 + 1), slots=args.slot)
        text = yaml.safe_dump(result if args.preview else result['manifest'], allow_unicode=True, sort_keys=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open('x', encoding='utf-8') as stream:
                stream.write(text)
        else:
            print(text, end='')
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
