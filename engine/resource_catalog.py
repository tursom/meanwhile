"""Load a closed, JSON-only catalog of declarative content packages."""

from copy import deepcopy
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter
from typing_extensions import NotRequired, TypedDict
import yaml


ROOT = Path(__file__).resolve().parents[1] / 'content'
BUILTINS = frozenset({'core.ResourceType', 'core.System', 'core.Action', 'core.Rule',
                      'core.Archetype', 'core.TypePackage', 'core.RuleSet', 'core.GraphProgram'})
_PACKAGE = r'[a-z][a-z0-9_]*'
PackageId = Annotated[str, Field(pattern=rf'^{_PACKAGE}$')]
ResourceId = Annotated[str, Field(pattern=rf'^{_PACKAGE}\.[A-Za-z][A-Za-z0-9_]*$')]
Version = Annotated[str, Field(pattern=r'^(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}$')]
FieldName = Annotated[str, Field(pattern=r'^[A-Za-z][A-Za-z0-9_]*$')]


class Metadata(TypedDict, total=False):
    name: str
    description: str
    tags: list[str]


class Resource(TypedDict):
    id: ResourceId
    type: ResourceId
    metadata: NotRequired[Metadata]
    extends: NotRequired[ResourceId]
    data: dict[str, JsonValue]


class Manifest(TypedDict):
    id: PackageId
    version: Version
    requires: NotRequired[dict[PackageId, Version]]
    resources: list[Resource]


class ResourceField(TypedDict):
    type: Literal['text', 'integer', 'boolean', 'texts', 'ref', 'refs', 'object', 'objects']
    required: NotRequired[bool]
    default: NotRequired[JsonValue]
    label: NotRequired[str]
    min: NotRequired[int]
    max: NotRequired[int]
    options: NotRequired[Annotated[list[JsonValue], Field(min_length=1)]]
    target: NotRequired[ResourceId]


class Projection(TypedDict):
    text: FieldName
    keywords: NotRequired[FieldName]
    priority: NotRequired[int]


class EditorGroup(TypedDict):
    title: str
    fields: Annotated[list[FieldName], Field(min_length=1)]


class ResourceType(TypedDict):
    fields: dict[FieldName, ResourceField]
    projection: NotRequired[Projection]
    editor: NotRequired[list[EditorGroup]]


_MANIFEST = TypeAdapter(Manifest)
_DECLARATION = TypeAdapter(ResourceType)
_FIELD_TYPES = {'text': str, 'integer': int, 'boolean': bool, 'texts': list, 'ref': str, 'refs': dict,
                'object': dict, 'objects': list}


class _Loader(yaml.SafeLoader):
    """Require a JSON tree, without YAML alias expansion or merge keys."""

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, 'tag', None) is not None:
            raise ValueError('资源清单不支持 YAML 别名或显式标签')
        node = super().compose_node(parent, index)
        if node.tag in ('tag:yaml.org,2002:merge', 'tag:yaml.org,2002:timestamp'):
            raise ValueError(f'第 {node.start_mark.line + 1} 行：请将合并键或日期作为带引号的字符串')
        return node

    def construct_mapping(self, node, deep=False):
        result = {}
        for key, value in node.value:
            name = self.construct_object(key, deep=deep)
            if not isinstance(name, str) or name in result:
                raise ValueError(f'第 {key.start_mark.line + 1} 行：键必须是字符串且不能重复：{name!r}')
            result[name] = self.construct_object(value, deep=deep)
        return result


def _package_id(name):
    if (not isinstance(name, str) or not re.fullmatch(_PACKAGE, name) or name == 'core'
            or (os.name == 'nt' and os.path.isreserved(name))):
        raise ValueError(f'非法或保留的资源包名：{name!r}')
    return name


def _linked(path):
    return path.is_symlink() or (os.name == 'nt' and path.is_junction())


def _discover(root):
    if not root.exists():
        return
    for folder in root.iterdir():
        if _linked(folder):
            raise ValueError(f'资源包不允许符号链接：{folder}')
        path = folder / 'package.yaml'
        if folder.is_dir() and (path.exists() or _linked(path)):
            yield _package_id(folder.name)


def parse_manifest(raw: str) -> dict:
    """Parse a standalone untrusted UTF-8 manifest without resolving references."""
    try:
        manifest = _MANIFEST.validate_python(yaml.load(raw, Loader=_Loader), strict=True, extra='forbid')
        _package_id(manifest['id'])
        for name in manifest.get('requires', {}):
            _package_id(name)
        _canonical(manifest).encode('utf-8')
        return manifest
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError('资源包清单格式错误或嵌套过深') from exc


def _manifest(root, name, overrides):
    if root is None:
        if name not in overrides:
            raise ValueError(f'资源组合缺少依赖：{name}')
        manifest = _MANIFEST.validate_python(overrides[name], strict=True, extra='forbid')
        if manifest['id'] != name:
            raise ValueError(f'资源包 id 与组合不符：{name}')
        return manifest
    path = root / name / 'package.yaml'
    if _linked(path.parent) or _linked(path):
        raise ValueError(f'资源包不允许符号链接：{path}')
    try:
        if name in overrides:
            raw = overrides[name]
        else:
            if not path.is_file():
                raise ValueError('资源包不存在')
            raw = yaml.load(path.read_text(encoding='utf-8'), Loader=_Loader)
        manifest = _MANIFEST.validate_python(raw, strict=True, extra='forbid')
        if manifest['id'] != name:
            raise ValueError('资源包 id 与目录名不符')
        return manifest
    except (yaml.YAMLError, ValueError, OverflowError) as exc:
        raise ValueError(f'{path}: {exc}') from exc


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _order(edges, kind):
    try:
        return list(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise ValueError(f'{kind}存在循环：{" -> ".join(exc.args[1])}') from exc


def _packages(names, root, overrides):
    pending = sorted(names)
    manifests = {}
    while pending:
        name = pending.pop()
        if name in manifests:
            continue
        manifest = manifests[name] = _manifest(root, name, overrides)
        pending.extend(_package_id(dep) for dep in manifest.get('requires', {}))

    edges = {name: sorted(m.get('requires', {})) for name, m in sorted(manifests.items())}
    packages, resources = {}, {}
    for name in _order(edges, '资源包依赖'):
        manifest = manifests[name]
        requires = manifest.get('requires', {})
        for dep, version in requires.items():
            actual = packages[dep]['version']
            if actual != version:
                raise ValueError(f'{name} 依赖 {dep} 版本 {version}，实际为 {actual}')
        packages[name] = {'version': manifest['version'], 'requires': requires,
                          'digest': hashlib.sha256(_canonical(manifest).encode()).hexdigest()}
        for resource in manifest['resources']:
            key = resource['id']
            if not key.startswith(name + '.') or key in resources:
                raise ValueError(f'{name} 资源 ID 越界或重复：{key}')
            resources[key] = resource
    return packages, resources


def _merge(base, changes):
    result = deepcopy(base)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            value = _merge(result[key], value)
        result[key] = value
    return result


class _Catalog:
    def __init__(self, packages, resources):
        self.packages = packages
        self.resources = resources
        self.refs = {key: set() for key in resources}

    def _link(self, source, dest, target=None):
        owner = source.partition('.')[0]
        package = dest.partition('.')[0]
        if package != owner and package not in self.packages[owner]['requires']:
            raise ValueError(f'{source} 未声明对 {package} 的直接依赖：{dest}')
        if dest not in self.resources:
            raise ValueError(f'{source} 引用不存在的资源：{dest}')
        if target is not None and self.resources[dest]['type'] != target:
            raise ValueError(f'{source} 引用 {dest} 类型不匹配，要求 {target}')
        self.refs[source].add(dest)

    def _type(self, source, name):
        if name not in BUILTINS:
            self._link(source, name, 'core.ResourceType')

    def _inherit(self):
        parents = {}
        for key, obj in self.resources.items():
            self._type(key, obj['type'])
            if 'extends' in obj:
                self._link(key, obj['extends'], obj['type'])
                parents[key] = [obj['extends']]
        for key in _order(parents, '资源继承'):
            if key in parents:
                obj = self.resources[key]
                base = self.resources[obj['extends']]
                obj['data'] = _merge(base['data'], obj['data'])

    def _value(self, source, name, spec, value, *, option=False):
        kind = spec['type']
        if type(value) is not _FIELD_TYPES[kind] or (kind == 'texts' and not all(isinstance(s, str) for s in value)):
            raise ValueError(f'{source}.{name} 必须是 {kind}')
        if kind == 'integer' and not spec.get('min', value) <= value <= spec.get('max', value):
            raise ValueError(f'{source}.{name} 超出整数范围')
        if kind == 'ref':
            self._link(source, value, spec.get('target'))
        if kind == 'refs':
            for dest in value.values():
                if not isinstance(dest, str):
                    raise ValueError(f'{source}.{name} 引用须为限定 ID')
                self._link(source, dest, spec.get('target'))
        if kind == 'objects' and not all(isinstance(v, dict) for v in value):
            raise ValueError(f'{source}.{name} 必须是对象列表')
        if not option and 'options' in spec:
            # Python considers {"x": True} and {"x": 1} equal, JSON does not.
            if _canonical(value) not in map(_canonical, spec['options']):
                raise ValueError(f'{source}.{name} 不在 options 内')

    def _declare(self, key, data):
        try:
            _DECLARATION.validate_python(data, strict=True, extra='forbid')
        except ValueError as exc:
            raise ValueError(f'{key}: {exc}') from exc
        fields = data['fields']
        for name, spec in fields.items():
            if 'min' in spec or 'max' in spec:
                if spec['type'] != 'integer' or ('min' in spec and 'max' in spec and spec['min'] > spec['max']):
                    raise ValueError(f'{key}.{name} 的 min/max 无效')
            if 'target' in spec:
                if spec['type'] not in ('ref', 'refs'):
                    raise ValueError(f'{key}.{name} 只有 ref 支持 target')
                self._type(key, spec['target'])
            seen = set()
            for value in spec.get('options', []):
                self._value(key, name, spec, value, option=True)
                encoded = _canonical(value)
                if encoded in seen:
                    raise ValueError(f'{key}.{name} 的 options 重复')
                seen.add(encoded)
            if 'default' in spec:
                self._value(key, name, spec, spec['default'])

        projection = data.get('projection', {})
        for attr, kind in [('text', 'text'), ('keywords', 'texts')]:
            if attr in projection and fields.get(projection[attr], {}).get('type') != kind:
                raise ValueError(f'{key}.projection.{attr} 必须指向 {kind} 字段')
        used = set()
        for group in data.get('editor', []):
            for name in group['fields']:
                if name not in fields or name in used:
                    raise ValueError(f'{key}.editor 引用未知或重复字段：{name}')
                used.add(name)

    def _instance(self, key, data, fields):
        unknown = data.keys() - fields.keys()
        if unknown:
            raise ValueError(f'{key} 含未声明字段：{sorted(unknown)}')
        for name, spec in fields.items():
            if name not in data and 'default' in spec:
                data[name] = deepcopy(spec['default'])
            if name in data:
                self._value(key, name, spec, data[name])
            elif spec.get('required'):
                raise ValueError(f'{key} 缺少必填字段：{name}')

    def compile(self):
        self._inherit()
        for key, obj in self.resources.items():
            if obj['type'] == 'core.ResourceType':
                self._declare(key, obj['data'])
        for key, obj in self.resources.items():
            if obj['type'] not in BUILTINS:
                schema = self.resources[obj['type']]['data']
                self._instance(key, obj['data'], schema['fields'])
        return {'packages': self.packages, 'resources': self.resources,
                'references': {key: sorted(ids) for key, ids in self.refs.items()}}


def load(names: list[str] | None = None, root: Path | None = None, *, overrides: dict | None = None) -> dict:
    """Load selected packages and dependencies. Overrides replace complete manifests in memory."""
    root = ROOT if root is None else Path(root)
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict) or (names is not None and not isinstance(names, list)):
        raise ValueError('names 必须是列表或 None，overrides 必须是字典')
    for name in overrides:
        _package_id(name)
    try:
        if names != [] and _linked(root):
            raise ValueError(f'资源根目录不允许符号链接：{root}')
        if names is None:
            selected = set(_discover(root)) | overrides.keys()
        else:
            selected = {_package_id(name) for name in names}
        return _Catalog(*_packages(selected, root, overrides)).compile()
    except (OSError, RecursionError) as exc:
        raise ValueError(f'无法加载资源包：{exc}') from exc


def load_closed(manifests: dict[str, dict], names: list[str] | None = None) -> dict:
    """Compile only the supplied manifests. Missing dependencies never fall back to ROOT."""
    selected = {_package_id(name) for name in (manifests if names is None else names)}
    try:
        return _Catalog(*_packages(selected, None, manifests)).compile()
    except (RecursionError, OverflowError) as exc:
        raise ValueError('资源组合嵌套过深') from exc


def referrers(catalog: dict, resource_id: str) -> list[str]:
    """Return the direct users of a resource in this catalog, not its transitive users."""
    return sorted(key for key, refs in catalog['references'].items() if resource_id in refs)
