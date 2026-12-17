"""Convert original data files into a new, validated meanwhile.package/2 tree.

Run .venv/bin/python tools/convert_content.py SOURCE NEW_DIRECTORY. The source
is read only. Existing v2 IDs survive. New packages get new identities. In
packages/, rulesets/ and views/, replace old *.ir.json programs with complete
meanwhile.blueprint/2 documents (*.blueprint.json) before converting.
"""
import argparse
import json
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import yaml

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)

from meanwhile.contracts.packaging import MAX_BYTES, PACKAGE_FORMAT, ManifestLoader, parse_manifest, serialize
from registry.backend import worker


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('duplicate JSON key')
    return data


def read(path):
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError(f'{path}: expected a regular input file of at most 2 MiB')
    raw = path.read_text(encoding='utf-8')
    try:
        data = json.loads(raw, object_pairs_hook=_unique) if path.suffix == '.json' else yaml.load(raw, Loader=ManifestLoader)
        if not isinstance(data, dict):
            raise ValueError(f'{path}: expected a mapping')
        serialize(data).encode()
        return data
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError(f'{path}: malformed or deeply nested data') from exc


def _finish(packages):
    """Bind the entire collection before compiling any cross-package references."""
    for name, pack in packages.items():
        if pack.get('id') != name:
            raise ValueError(f'package directory and id disagree: {name}')
        if 'format' not in pack:
            if 'package_id' in pack or 'dependency_ids' in pack:
                raise ValueError(f'{name}: partial package identity')
            pack['package_id'] = str(uuid4())
    result = {}
    for name, pack in packages.items():
        deps = pack.get('requires', {})
        if missing := deps.keys() - packages.keys():
            raise ValueError(f'{name}: missing dependencies {sorted(missing)}')
        # Existing v2 inputs were parsed before conversion. Only new edges
        # can lack bindings here. Preserve every original pin for validation.
        for dep in deps:
            pack.setdefault('dependency_ids', {}).setdefault(dep, packages[dep]['package_id'])
        if 'format' not in pack:
            pack['format'] = PACKAGE_FORMAT
            for item in pack['resources']:
                if 'resource_id' in item or 'resource_version' in item:
                    raise ValueError(f'{name}: partial resource identity')
                item.update(resource_id=str(uuid5(UUID(pack['package_id']), item['id'])),
                            resource_version=pack['version'])
        result[name] = worker.manifest(serialize(pack))
    # Same data declarations, typed references, wire checks and Rust compiler
    # as registry admission. No import or execution of source-side programs.
    worker.compile_packages(result)
    return result


def convert(source, output):
    source, output = Path(source), Path(output)
    if not source.is_dir() or output.exists() or output.is_symlink():
        raise ValueError('expected an input directory and a new destination')
    for folder in ('content', 'characters', 'presets', 'packages', 'rulesets', 'views', 'worlds', 'stories'):
        if (source / folder).is_symlink():
            raise ValueError(f'{folder}: linked input directory')
    packages = {p.parent.name: read(p) for p in sorted((source / 'content').glob('*/package.yaml'))}
    for name, pack in packages.items():
        if 'format' in pack:
            packages[name] = parse_manifest(serialize(pack))
    if 'narrative' not in packages:
        schema = ROOT / 'content/narrative/package.yaml'
        packages['narrative'] = parse_manifest(schema.read_text(encoding='utf-8'))

    def package(name, *dependencies):
        pack = packages.setdefault(name, dict(id=name, version='1.0.0', resources=[], requires={}))
        for dep in dependencies:
            if dep != name:
                version = packages.get(dep, {}).get('version', '1.0.0')
                pack.setdefault('requires', {}).setdefault(dep, version)
        return pack

    def add(pack, name, kind, data, title):
        key = pack['id'] + '.' + name
        item = dict(id=key, type=kind, data=data, metadata={'name': title})
        if 'format' in pack:
            item.update(resource_id=str(uuid5(UUID(pack['package_id']), key)), resource_version=pack['version'])
        pack['resources'].append(item)
        return key

    for folder in ('packages', 'rulesets', 'views'):
        if path := next((source / folder).glob('*.ir.json'), None):
            raise ValueError(f'{path}: legacy IR unsupported, provide a *.blueprint.json document')
        for path in sorted((source / folder).glob('*.blueprint.json')):
            doc = read(path)
            name = doc['pack']['id']
            if name in packages:
                raise ValueError(f'duplicate blueprint package: {name}')
            pack = package(name)
            pack['version'] = f"{doc['pack']['version']}.0.0"
            # Standalone blueprints carry majors. Bind the full SemVer when
            # the dependency is an existing package. Rust checks the major.
            pack['requires'] = {dep['id']: packages.get(dep['id'], {}).get('version', f"{dep['version']}.0.0")
                                for dep in doc.get('requires', [])}
            add(pack, 'Blueprint', 'core.Blueprint', doc, name)

    cards = {}
    for folder in ('characters', 'presets'):
        for path in sorted((source / folder).glob('*.yaml')):
            data = read(path)
            name = data.pop('id')
            version = data.pop('schema_version')
            if type(version) is not int or version != 1 or name != path.stem or name in cards:
                raise ValueError(f'{path}: invalid or duplicate character identity')
            namespace = ('coast' if name in ('civic', 'station') else 'shared' if name in ('anna', 'tursom')
                         else 'residents')
            cards[name] = add(package(namespace, 'narrative'), name, 'narrative.Character', data, data['identity']['name'])
    worlds = {}
    for folder in sorted((source / 'worlds').glob('*')):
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

    packages = _finish(packages)
    rendered = {}
    for name, manifest in packages.items():
        raw = yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False, width=110)
        if worker.manifest(raw) != manifest:
            raise ValueError(f'{name}: YAML output changed the manifest')
        rendered[name] = raw
    output.mkdir(exist_ok=False)
    for name, raw in rendered.items():
        dst = output / name
        dst.mkdir()
        with (dst / 'package.yaml').open('x', encoding='utf-8') as stream:
            stream.write(raw)
    print(len(packages), 'packages', sum(len(p['resources']) for p in packages.values()),
          'resources', len(cards), 'converted characters')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        convert(args.source, args.output)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
