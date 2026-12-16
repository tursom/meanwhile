"""Compile WORLD_BUILDING §2 YAML into an ordinary meanwhile.package/2 story.

engine/.venv/bin/python tools/compile_building.py content/kitchen/story.yaml --preview
engine/.venv/bin/python tools/compile_building.py home.yaml -o content/home/package.yaml

The minimal input is preset + places. id defaults to home; the first place is
the default start. Keep the generated package_id in the source for subsequent
editions, and bump version when changing definitions. No saves are created.
"""

import argparse
from pathlib import Path
import sys
from typing import Literal
from uuid import UUID, uuid4, uuid5

import yaml
from pydantic import Field

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))

import building_catalog as building
import clothing as clothes
import modeling as detail
from domains.lifecycle import Detail, Details, EntityLife, Key
import resource_catalog as resources
import scenes
import setting
import state
from type_system.registry import Namespace, Qualified, Strict, Version


class Place(building.ScenePolicy):
    name: Detail
    facilities: dict[Key, Detail] = Field(default_factory=dict, max_length=64)
    details: Details = {}


class Passage(Strict):
    a: Key
    b: Key
    door: Literal['open', 'closed', 'locked']


class Material(Strict):
    kind: Detail
    portions: building.Amount


class Item(Strict):
    name: Detail
    clothing: clothes.Template | None = None
    modeling: detail.Override | None = None
    carried: bool = False
    scene: Key | None = None
    anchor: Key | None = None
    material: Material | None = None
    lifecycle: EntityLife | None = None


class Draft(Strict):
    id: Namespace = 'home'
    package_id: resources.PermanentId = Field(default_factory=lambda: str(uuid4()))
    version: Version = '1.0.0'
    name: Detail = '日常生活'
    player: Detail = '住户'
    clothing: str | list[clothes.Template] | None = None
    modeling: detail.Options = Field(default_factory=dict)
    preset: Qualified
    places: dict[Key, Place] = Field(min_length=1, max_length=building.MAX_SCENES)
    passages: dict[Key, Passage] = Field(default_factory=dict, max_length=256)
    start: Key | None = None
    items: dict[Key, Item] = Field(default_factory=dict, max_length=128)


def parse(raw):
    if len(raw) > 256 * 1024:
        raise ValueError('简写超过 256 Ki 字符')
    try:
        return Draft.model_validate(yaml.load(raw, Loader=resources._Loader))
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


def _expand(draft, catalog):
    preset = building.Preset.model_validate(building.resource(catalog['resources'], draft.preset, 'building.Preset'))
    refs = (draft.preset, preset.actor, preset.contract)
    deps = sorted({'narrative', 'building', 'reality'} | {ref.partition('.')[0] for ref in refs})
    packages = catalog['packages']
    if draft.id in packages:
        raise ValueError(f'故事包名与依赖冲突：{draft.id}')
    layout, policies = {}, {}
    for key, place in draft.places.items():
        layout[key] = place.model_dump(include={'name', 'facilities', 'details'}, exclude_unset=True)
        policies[key] = place.model_dump(include=set(building.ScenePolicy.model_fields), exclude_unset=True)
    passages = {k: p.model_dump() for k, p in draft.passages.items()}
    scenes.graph(dict(scenes=layout, passages=passages))

    prefix = draft.id + '.'
    modules = list(preset.modules)
    options = {'modeling': draft.modeling} if draft.modeling else {}
    if draft.clothing is not None or any(item.clothing is not None for item in draft.items.values()):
        # Add the requested ability only to this generated story, not the shared preset.
        actor = building.resource(catalog['resources'], preset.actor, 'core.Archetype')
        if 'equipment' not in modules:
            modules.append('equipment')
        if 'equipment.Wearable' not in actor['capabilities']:
            local = {**actor, 'capabilities': [*actor['capabilities'], 'equipment.Wearable']}
            options.update(archetypes={'story.DressedResident': local},
                           cast_archetypes={'player': 'story.DressedResident'})

    def entry(suffix, kind, **data):
        return dict(id=prefix + suffix, resource_id=str(uuid5(UUID(draft.package_id), suffix)),
                    resource_version=draft.version, type=kind, data=data)

    return dict(format=resources.FORMAT, id=draft.id, package_id=draft.package_id, version=draft.version,
                requires={k: packages[k]['version'] for k in deps},
                dependency_ids={k: packages[k]['package_id'] for k in deps}, resources=[
                    entry('Player', 'narrative.Character', identity={'name': draft.player}, archetype=preset.actor),
                    entry('Map', 'narrative.Map', scenes=layout, passages=passages),
                    entry('World', 'narrative.World', slug=draft.id, name=draft.name, layout=prefix + 'Map',
                          lore={}, stdlib=modules),
                    entry('Story', 'narrative.Story', slug=draft.id, name=draft.name, world=prefix + 'World',
                          cast={'player': prefix + 'Player'}, initial_control='player', default_start='清晨',
                          starts={'清晨': _start(draft)}, **options),
                    entry('Policy', 'building.Policy', layout=prefix + 'Map', scenes=policies),
                    entry('Binding', 'building.Binding', story=prefix + 'Story', preset=draft.preset,
                          contract=preset.contract, policy=prefix + 'Policy'),
                ])


def preview(raw, *, root=None):
    """Validate the actual expansion and opening, without installing the package."""
    draft = parse(raw)
    root = resources.ROOT if root is None else Path(root)
    catalog = resources.load(['reality', draft.preset.partition('.')[0]], root=root)
    manifest = _expand(draft, catalog)
    closed = {name: resources._manifest(root, name, {}) for name in catalog['packages']}
    closed[draft.id] = manifest
    with setting.use_manifests(closed):
        resources.validate_workspace(setting.library())
        opening = state.initial(story_id=draft.id, seed=0)
        return {'manifest': manifest, 'building': opening['resources']['building'],
                'modeling': opening['resources']['modeling'], 'modules': sorted(opening['definitions']['stdlib'])}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path)
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--preview', action='store_true', help='同时展示开局解析的绑定')
    output.add_argument('-o', '--output', type=Path, help='新建 package.yaml，默认打印至标准输出')
    args = parser.parse_args()
    try:
        result = preview(args.source.read_text(encoding='utf-8'))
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
