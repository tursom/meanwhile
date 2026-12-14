"""Offline, one-way conversion of the original project into an empty content tree."""
import argparse
import json
from pathlib import Path

import yaml

import resource_catalog
import resource_runtime


def read(path):
    raw = path.read_text(encoding='utf-8')
    return json.loads(raw) if path.suffix == '.json' else yaml.safe_load(raw)


def convert(source, output):
    output.mkdir(exist_ok=False)
    packages = {p.parent.name: read(p) for p in (source / 'content').glob('*/package.yaml')}

    def package(name, *dependencies):
        pack = packages.setdefault(name, dict(id=name, version='1.0.0', resources=[], requires={}))
        pack.setdefault('requires', {}).update({dep: '1.0.0' for dep in dependencies if dep != name})
        return pack

    def add(pack, name, kind, data, title):
        key = pack['id'] + '.' + name
        pack['resources'].append(dict(id=key, type=kind, data=data, metadata={'name': title}))
        return key

    def declare(kind, label, required=(), **fields):
        schema = {k: {'type': t} for k, t in fields.items()}
        for field in required:
            schema[field]['required'] = True
        add(package('narrative'), kind, 'core.ResourceType', {'fields': schema}, label)
        return schema

    declare('Character', '人物', ['identity'], identity='object', tags='texts', appearance='object',
            background='object', personality='object', languages='object', portrayal='object', speech='objects',
            intimacy='object', by_origin='object', supplement='text', archetype='text')
    declare('Map', '场景与通道', scenes='object', passages='object')
    declare('Lore', '世界书条目', ['content', 'comment', 'key', 'constant', 'order', 'disable'],
            content='text', comment='text', key='texts', constant='boolean', order='integer', disable='boolean',
            uid='integer', selective='boolean', keysecondary='texts', position='integer')
    common = dict(views='object', stdlib='texts', archetypes='object', default_archetype='text',
                  definitions='object', rewrites='object', view_packages='texts')
    world = declare('World', '世界', ['slug', 'name', 'layout', 'lore'], slug='text', name='text',
                    layout='ref', lore='refs', overrides='object', currency='text', **common)
    world['layout']['target'] = 'narrative.Map'
    world['lore']['target'] = 'narrative.Lore'
    story = declare('Story', '故事', ['slug', 'world', 'name', 'cast', 'initial_control', 'default_start', 'starts'],
                    slug='text', world='ref', name='text', cast='refs', initial_control='text', default_start='text',
                    cast_archetypes='object', creation='object', starts='object', **common)
    story['world']['target'] = 'narrative.World'
    declare('Views', '展示包', ir='text', id='text', version='text', requires_types='object', definitions='object')
    cards = {}
    for folder in ['characters', 'presets']:
        for path in sorted((source / folder).glob('*.yaml')):
            data = read(path)
            name = data.pop('id')
            assert data.pop('schema_version') == 1 and name == path.stem and name not in cards
            namespace = ('coast' if name in ('civic', 'station') else 'shared' if name in ('anna', 'tursom')
                         else 'residents')
            cards[name] = add(package(namespace, 'narrative'), name, 'narrative.Character', data, data['identity']['name'])
    for path in sorted((source / 'packages').glob('*.ir.json')):
        data = read(path)
        add(package(data['id']), 'Types', 'core.TypePackage', data, data['id'])
    for path in (source / 'rulesets').glob('*.ir.json'):
        data = read(path)
        name, key = data['id'].split('.')
        add(package(name), key, 'core.RuleSet', data, data['id'])
    for path in (source / 'views').glob('*.ir.json'):
        data = read(path)
        add(package(data['id'], 'narrative', *data['requires_types']), 'Views', 'narrative.Views', data, data['id'])
    worlds = {}
    for folder in sorted((source / 'worlds').iterdir()):
        slug = folder.name
        namespace = slug.replace('-', '_')
        data = read(folder / 'world.yaml')
        deps = data.pop('type_packages', [])
        if 'human' in deps:
            deps.append('life')
        pack = package(namespace, 'narrative', *deps, *data.pop('content', []))
        if 'overrides' in data:
            data['overrides'] = {cards[k]: v for k, v in data['overrides'].items()}
            package(namespace, *(k.partition('.')[0] for k in data['overrides']))
        data['slug'] = slug
        data['layout'] = add(pack, 'Map', 'narrative.Map', read(folder / 'scenes.yaml'), data['name'] + '地图')
        data['lore'] = {k: add(pack, 'Lore' + k, 'narrative.Lore', v, v['comment'])
                        for k, v in read(folder / 'lorebook.json')['entries'].items()}
        worlds[slug] = add(pack, 'World', 'narrative.World', data, data['name'])
    for path in sorted((source / 'stories').glob('*.yaml')):
        data = read(path)
        data['slug'] = path.stem
        data['world'] = worlds[data['world']]
        data['cast'] = {k: cards.get(v, v) for k, v in data['cast'].items()}
        pack = package(data['world'].partition('.')[0], *(v.partition('.')[0] for v in data['cast'].values()))
        add(pack, 'Story', 'narrative.Story', data, data['name'])
    for name, manifest in packages.items():
        dst = output / name
        dst.mkdir()
        (dst / 'package.yaml').write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False, width=110))
    catalog = resource_catalog.load(root=output)
    resource_runtime.validate(catalog)
    print(len(packages), 'packages', len(catalog['resources']), 'resources', len(cards), 'converted characters')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    convert(args.source, args.output)
