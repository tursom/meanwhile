"""One-time, offline package.yaml migration (Python + PyYAML, no engine imports).

    python tools/migrate_package_v2.py old_packages new_packages --dependencies content
    # Review the preview. Reuse its namespace only for this same legacy collection:
    python tools/migrate_package_v2.py old_packages new_packages --dependencies content --namespace UUID --write

Input is a directory of <id>/package.yaml files or one <id> directory. Output is
a new collection of manifests only. Dependencies are explicit, read-only v2 roots.
Obsolete group declarations become comments. Runtime names are not rewritten
for installation in a player workspace. Keep the resulting manifests: their IDs,
not their names, are authoritative.
"""

import argparse
from graphlib import TopologicalSorter
import json
from pathlib import Path
import re
import stat
from uuid import UUID, uuid4, uuid5

import yaml


FORMAT = 'meanwhile.package/2'
CONTENT = Path(__file__).resolve().parents[1] / 'content'
# Frozen v1 mapping: UUID5(namespace, runtime key), then UUID5(package UUID, qualified id).
BUILTIN_NAMESPACE = UUID('32cf8f04-8c09-440e-9807-15fc14698177')
VERSION = re.compile(r'(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}')
QUALIFIED = re.compile(r'[a-z][a-z0-9_]*\.[A-Za-z][A-Za-z0-9_]*')
IDENTITY = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


class Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, 'tag', None) is not None:
            raise ValueError('YAML aliases and explicit tags are not supported')
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key, value in node.value:
            name = self.construct_object(key, deep=deep)
            if not isinstance(name, str) or name in result:
                raise ValueError(f'line {key.start_mark.line + 1}: duplicate or non-string key {name!r}')
            result[name] = self.construct_object(value, deep=deep)
        return result


def parse(text):
    loader = Loader(text)
    try:
        node = loader.get_single_node()
        if not isinstance(node, yaml.MappingNode):
            raise ValueError('expected one YAML mapping')
        data = loader.construct_document(node)
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode('utf-8')
        return data, node
    finally:
        loader.dispose()


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value)


def validate(data, name):
    if not re.fullmatch(r'[a-z][a-z0-9_]*', name) or name == 'core' or data.get('id') != name:
        raise ValueError(f'invalid or mismatched package id: {data.get("id")!r}')
    requires = data.get('requires', {})
    if not matches(VERSION, data.get('version')) or not isinstance(requires, dict):
        raise ValueError('expected exact version and requires mapping')
    for dep, version in requires.items():
        if not re.fullmatch(r'[a-z][a-z0-9_]*', dep) or not matches(VERSION, version):
            raise ValueError(f'invalid dependency {dep}: {version}')
    if not isinstance(data.get('resources'), list):
        raise ValueError('resources must be a list')
    if 'format' in data and data['format'] != FORMAT:
        raise ValueError(f'unknown format: {data["format"]}')
    legacy = 'format' not in data
    if 'group' in data and (not legacy or not isinstance(data['group'], str)):
        raise ValueError('group is only supported as a legacy string')
    if legacy and {'package_id', 'dependency_ids'} & data.keys():
        raise ValueError('partial v2 package identity')
    seen = set()
    for resource in data['resources']:
        if not isinstance(resource, dict):
            raise ValueError('expected resource mapping')
        rid = resource.get('id')
        if not matches(QUALIFIED, rid) or not rid.startswith(name + '.') or rid in seen:
            raise ValueError(f'invalid or duplicate resource id: {rid}')
        seen.add(rid)
        if not matches(QUALIFIED, resource.get('type')) or not isinstance(resource.get('data'), dict):
            raise ValueError(f'{rid}: invalid type or data')
        if legacy and {'resource_id', 'resource_version'} & resource.keys():
            raise ValueError(f'{rid}: partial v2 resource identity')
        if not legacy and not matches(VERSION, resource.get('resource_version')):
            raise ValueError(f'{rid}: invalid resource_version')


def check_path(path):
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise ValueError(f'links are not allowed: {part}')


def manifests(root):
    check_path(root)
    single = root / 'package.yaml'
    check_path(single)
    folders = [root] if single.exists() else sorted(root.iterdir())
    for folder in folders:
        check_path(folder)
        if not folder.is_dir():
            continue
        path = folder / 'package.yaml'
        check_path(path)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f'expected regular unlinked file: {path}')
        try:
            text = path.read_bytes().decode('utf-8')
            data, node = parse(text)
            validate(data, folder.name)
        except (ValueError, TypeError, yaml.YAMLError, RecursionError) as exc:
            raise ValueError(f'{path}: {exc}') from exc
        yield folder.name, (data, node, text)


def render(text, node, data):
    """Insert at mapping keys, never serialize existing fields or edit scalar contents."""
    newline = re.search(r'\r\n?|\n', text)
    eol = newline.group() if newline else '\n'
    edits = []

    def insert(mapping, additions, before=0):
        key = mapping.value[before][0]
        mark = key.start_mark
        if mapping.flow_style:
            # JSON is also YAML. Keep JSON manifests valid JSON.
            snippet = json.dumps(additions)[1:-1] + ', '
        else:
            lines = yaml.safe_dump(additions, sort_keys=False, width=1000).splitlines()
            snippet = (eol + ' ' * mark.column).join([*lines, ''])
        edits.append((mark.index, mark.index, snippet))

    header = {k: data[k] for k in ('format', 'package_id', 'dependency_ids') if k in data}
    if 'group' in data:
        # Reuse the field slot so even a flow mapping keeps its existing commas.
        key, value = next(pair for pair in node.value if pair[0].value == 'group')
        group = json.dumps(data.pop('group'), ensure_ascii=False)
        replacement = f'# group: {group}{eol}' + ' ' * key.start_mark.column
        replacement += f'format: {header.pop("format")}'
        edits.append((key.start_mark.index, value.end_mark.index, replacement))
        print(f'{data["id"]}: preserving obsolete group as a comment')
    insert(node, header)
    resources = next(value for key, value in node.value if key.value == 'resources')
    for mapping, resource in zip(resources.value, data['resources'], strict=True):
        # Keep the usual '- id: ...' and its trailing comment intact.
        after_id = mapping.value[0][0].value == 'id' and not mapping.flow_style
        insert(mapping, {k: resource[k] for k in ('resource_id', 'resource_version')}, int(after_id))

    for start, end, snippet in sorted(edits, reverse=True):
        text = text[:start] + snippet + text[end:]
    if parse(text)[0] != data:
        raise ValueError(f'{data["id"]}: insertion changed existing YAML data')
    return text


def claim(seen, identity, owner):
    if not matches(IDENTITY, identity):
        raise ValueError(f'{owner}: expected canonical UUID, got {identity!r}')
    if identity in seen:
        raise ValueError(f'UUID conflict: {owner} and {seen[identity]}: {identity}')
    seen[identity] = owner


def migrate(source, destination=None, *, dependencies=None, namespace=None, write=False):
    source = Path(source).absolute()
    roots = [source]
    if dependencies is not None:
        roots.append(Path(dependencies).absolute())
    if destination is not None:
        destination = Path(destination).absolute()
        check_path(destination)
        if destination.exists() or not destination.parent.is_dir():
            raise ValueError(f'expected a new destination in an existing directory: {destination}')
        if any(destination.resolve().is_relative_to(root.resolve()) for root in roots):
            raise ValueError('destination must be outside input directories')
    elif write:
        raise ValueError('--write requires a new destination')

    inputs = dict(manifests(source))
    if not inputs:
        raise ValueError(f'no packages in {source}')
    catalog = {name: data for name, (data, _, _) in inputs.items()}
    if dependencies is not None:
        for name, (data, _, _) in manifests(roots[1]):
            if name in catalog or 'format' not in data:
                raise ValueError(f'{name}: conflicting name or non-v2 dependency')
            catalog[name] = data

    legacy = {name for name, data in catalog.items() if 'format' not in data}
    if source.resolve() == CONTENT:
        if namespace is not None:
            raise ValueError('built-ins have a fixed migration namespace')
        namespace = BUILTIN_NAMESPACE
    elif legacy:
        if namespace == BUILTIN_NAMESPACE:
            raise ValueError('reserved built-in namespace')
        if namespace is None and write:
            raise ValueError('preview first, then supply its --namespace UUID with --write')
        namespace = namespace or uuid4()
        print(f'Legacy collection only: --namespace {namespace}')

    seen = {}
    for name, data in catalog.items():
        if name in legacy:
            data.update(format=FORMAT, package_id=str(uuid5(namespace, name)))
        claim(seen, data.get('package_id'), name)
        for resource in data['resources']:
            if name in legacy:
                identity = uuid5(UUID(data['package_id']), resource['id'])
                resource.update(resource_id=str(identity), resource_version='1.0.0')
            claim(seen, resource.get('resource_id'), resource['id'])

    edges = {}
    for name, data in catalog.items():
        edges[name] = data.get('requires', {})
        bindings = {}
        for dep, version in edges[name].items():
            if dep not in catalog or catalog[dep]['version'] != version:
                raise ValueError(f'{name}: missing or incompatible dependency {dep}@{version}')
            bindings[dep] = catalog[dep]['package_id']
        if name in legacy and bindings:
            data['dependency_ids'] = bindings
        if data.get('dependency_ids', {}) != bindings:
            raise ValueError(f'{name}: dependency_ids conflict, expected {bindings}')
    TopologicalSorter(edges).prepare()

    output = {}
    for name in sorted(catalog.keys() - inputs.keys()):
        print(f'dependency {name}@{catalog[name]["version"]} {catalog[name]["package_id"]}')
    for name, (data, node, text) in inputs.items():
        output[name] = render(text, node, data) if name in legacy else text
        action = 'upgrade' if name in legacy else 'keep'
        print(f'{action} {name}@{data["version"]} {data["package_id"]} ({len(data["resources"])} resources)')
    if write:
        check_path(destination)
        destination.mkdir(mode=0o700)
        for name, text in output.items():
            folder = destination / name
            folder.mkdir(mode=0o700)
            with (folder / 'package.yaml').open('xb') as stream:
                stream.write(text.encode('utf-8'))
        print(f'Wrote {len(output)} packages to {destination}')
    else:
        print(f'Preview only: {len(output)} packages; nothing written')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', nargs='?', type=Path)
    parser.add_argument('--dependencies', type=Path, help='additional v2 packages, not copied')
    parser.add_argument('--namespace', type=UUID, help='external legacy collection UUID from preview')
    parser.add_argument('--write', action='store_true', help='create destination (default: preview)')
    try:
        migrate(**vars(parser.parse_args()))
    except (ValueError, OSError, yaml.YAMLError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
