"""Bounded, read-only discovery of UI assets, independent of blueprint compilation."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from pydantic import TypeAdapter, ValidationError
import yaml

from meanwhile.contracts.studio import (
    MAX_SOURCE_BYTES, MAX_SOURCE_DEPTH, MAX_SOURCE_NODES, MAX_VIEW_HTML_BYTES, MAX_VIEW_MANIFEST_BYTES,
    StudioConfig, StudioViewBundle, StudioViewManifest, StudioViewSummary,
)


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


def _read_regular(path: Path, limit: int) -> bytes:
    if not path.is_file(follow_symlinks=False):
        raise ValueError('not a regular file')
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('asset too large')
    return raw


def _discover_views(root: Path, packages: set[str], warnings: list[str]) -> list[tuple[StudioViewSummary, Path]]:
    found: list[tuple[StudioViewSummary, Path]] = []
    for manifest_path in sorted(root.glob('*/*/views/*/manifest.json')):
        view_dir = manifest_path.parent
        views_dir = view_dir.parent
        pack_dir = views_dir.parent
        group_dir = pack_dir.parent
        if any(p.is_symlink() for p in (group_dir, pack_dir, views_dir, view_dir)):
            continue
        if not any((pack_dir / name).is_file(follow_symlinks=False) for name in ('blueprint.mw', 'blueprint.yaml')):
            continue
        html_path = view_dir / 'index.html'
        try:
            manifest_raw = _read_regular(manifest_path, MAX_VIEW_MANIFEST_BYTES)
            manifest = StudioViewManifest.model_validate(json.loads(manifest_raw.decode('utf8')))
            if manifest.id != view_dir.name:
                raise ValueError('view directory name must match manifest id')
            html_raw = _read_regular(html_path, MAX_VIEW_HTML_BYTES)
            html_raw.decode('utf8')
        except (ValidationError, ValueError, OSError, UnicodeDecodeError):
            warnings.append(f'{manifest_path.relative_to(root)}: invalid or oversized studio view bundle')
            continue
        if packages.issuperset(manifest.match_packs):
            summary = StudioViewSummary(
                id=manifest.id, title=manifest.title, description=manifest.description,
                match_packs=manifest.match_packs, allowed_queries=manifest.allowed_queries,
                allowed_actions=manifest.allowed_actions, height=manifest.height,
                sha256=sha256(html_raw).hexdigest(), size_bytes=len(html_raw),
            )
            found.append((summary, html_path))
    counts = Counter(summary.id for summary, _ in found)
    for name, count in counts.items():
        if count > 1:
            warnings.append(f'duplicate studio view id: {name}')
    return sorted(((s, p) for s, p in found if counts[s.id] == 1), key=lambda item: item[0].id)


def views(root: Path, packages: set[str], warnings: list[str]) -> list[StudioViewSummary]:
    return [summary for summary, _ in _discover_views(root, packages, warnings)]


def read_view(root: Path, packages: set[str], view_id: str) -> StudioViewBundle | None:
    for summary, html_path in _discover_views(root, packages, []):
        if summary.id == view_id:
            html_raw = _read_regular(html_path, MAX_VIEW_HTML_BYTES)
            digest = sha256(html_raw).hexdigest()
            updated = summary.model_copy(update={'sha256': digest, 'size_bytes': len(html_raw)})
            return StudioViewBundle(manifest=updated, html=html_raw.decode('utf8'))
    return None
