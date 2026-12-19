"""Bounded, read-only discovery of UI assets, independent of blueprint compilation."""
from collections import Counter
from pathlib import Path
import re

from pydantic import TypeAdapter, ValidationError
import yaml

from meanwhile.contracts.studio import MAX_SOURCE_BYTES, MAX_SOURCE_DEPTH, MAX_SOURCE_NODES, StudioConfig


class _StudioLoader(yaml.SafeLoader):
    # Use JSON scalars, not YAML 1.1 dates, octal, sexagesimal numbers or yes/no booleans.
    yaml_implicit_resolvers = {}
    depth = nodes = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if event.anchor is not None or event.tag is not None:
            raise ValueError('anchors, aliases and explicit tags are not supported')
        self.nodes += 1
        if self.nodes > MAX_SOURCE_NODES or self.depth > MAX_SOURCE_DEPTH:
            raise ValueError('source too large or deeply nested')
        self.depth += 1
        node = super().compose_node(parent, index)
        self.depth -= 1
        return node

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node)
            if not isinstance(key, str) or key in result or key == '<<':
                raise ValueError('invalid or duplicate mapping key')
            result[key] = self.construct_object(value_node, deep=deep)
        return result


for _kind, _pattern in {
    'null': r'^(?:null|Null|NULL|~|)$',
    'bool': r'^(?:true|True|TRUE|false|False|FALSE)$',
    'int': r'^-?(?:0|[1-9][0-9]*)$',
    'float': r'^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?$',
}.items():
    _StudioLoader.add_implicit_resolver('tag:yaml.org,2002:' + _kind, re.compile(_pattern), None)


_source = TypeAdapter(StudioConfig)


def _load(path: Path) -> StudioConfig:
    if not path.is_file(follow_symlinks=False):
        raise ValueError('not a regular file')
    with path.open('rb') as stream:
        raw = stream.read(MAX_SOURCE_BYTES + 1)
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError('source too large')
    return _source.validate_python(yaml.load(raw.decode('utf8'), Loader=_StudioLoader))


def presets(root: Path, packages: set[str], warnings: list[str]) -> list[StudioConfig]:
    selected = []
    for path in sorted(root.glob('*/*/studio.yaml')):
        directory = path.parent
        if directory.is_symlink() or directory.parent.is_symlink() or not any(
                (directory / name).is_file(follow_symlinks=False) for name in ('blueprint.mw', 'blueprint.yaml')):
            continue
        try:
            source = _load(path)
        except ValidationError as exc:
            field = '.'.join(map(str, exc.errors(include_input=False)[0]['loc']))
            warnings.append(f'{path.relative_to(root)}: invalid studio configuration ({field[:120]})')
            continue
        except (yaml.YAMLError, ValueError, OSError, OverflowError, RecursionError):
            warnings.append(f'{path.relative_to(root)}: unreadable, unsafe or oversized studio YAML')
            continue
        match = source.get('match_packs')
        if match and packages.issuperset(match):
            selected.append(source)

    counts = Counter(source['id'] for source in selected)
    for name, count in counts.items():
        if count > 1:
            warnings.append(f'duplicate studio configuration id: {name}')
    return sorted((source for source in selected if counts[source['id']] == 1),
                  key=lambda source: (source.get('order', 0), source['id']))
