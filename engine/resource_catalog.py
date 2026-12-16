"""Load a closed, JSON-only catalog of declarative content packages."""

from base64 import b32encode
from copy import deepcopy
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, TypeAdapter
from typing_extensions import NotRequired, TypedDict
import yaml

import user_scope


ROOT = Path(__file__).resolve().parents[1] / 'content'
BUILTINS = frozenset({'core.ResourceType', 'core.System', 'core.Action', 'core.Rule',
                      'core.Archetype', 'core.TypePackage', 'core.RuleSet', 'core.GraphProgram',
                      'core.StudioViews'})
_PACKAGE = r'[a-z][a-z0-9_]*'
FORMAT = 'meanwhile.package/2'
_PLAYER = re.compile(r'p[a-z2-7]{26}')
PermanentId = Annotated[str, Field(pattern=r'^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$')]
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
    resource_id: PermanentId
    resource_version: Version
    coexistence: NotRequired[Literal['parallel', 'singleton']]
    accepts: NotRequired[Annotated[list[Version], Field(max_length=64)]]
    type: ResourceId
    metadata: NotRequired[Metadata]
    extends: NotRequired[ResourceId]
    data: dict[str, JsonValue]


class Manifest(TypedDict):
    format: Literal['meanwhile.package/2']
    package_id: PermanentId
    id: PackageId
    name: NotRequired[Annotated[str, Field(min_length=1, max_length=64)]]
    version: Version
    requires: NotRequired[dict[PackageId, Version]]
    dependency_ids: NotRequired[dict[PackageId, PermanentId]]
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


def player_root(content: Path) -> Path:
    storage = user_scope.current()
    return storage.private if storage is not None else content.parent / 'player_content'


def is_player(name: str) -> bool:
    return bool(_PLAYER.fullmatch(_package_id(name)))


def player_id(package_id: str) -> str:
    """Lossless runtime spelling, also short enough for type namespaces."""
    if not isinstance(package_id, str) or str(UUID(package_id)) != package_id:
        raise ValueError('玩家包需要小写标准 UUID')
    return 'p' + b32encode(UUID(package_id).bytes).decode('ascii').lower().rstrip('=')


def workspace_namespace(name: str, *, player: bool) -> str | None:
    _package_id(name)
    if player:
        if not _PLAYER.fullmatch(name):
            raise ValueError(f'player_content/{name} 必须使用包 UUID 对应的运行名，不能覆盖内置包')
        return name
    if _PLAYER.fullmatch(name):
        raise ValueError(f'content/{name} 不能使用玩家命名空间，请移至 player_content/')
    return None


def package_dependencies(manifest: dict) -> set[str]:
    """Type IR has its own dependency graph in addition to manifest references."""
    deps = set(manifest.get('requires', {}))
    for item in manifest['resources']:
        if item['type'] == 'core.TypePackage':
            required = item['data'].get('requires', {})
            if isinstance(required, dict):
                deps.update(required)
    return deps


def validate_workspace(catalog: dict) -> None:
    """Workspace-only invariants; never reinterpret a pinned or workshop catalog."""
    for key, package in catalog['packages'].items():
        if not _PLAYER.fullmatch(key):
            for dep in package['requires']:
                if _PLAYER.fullmatch(dep):
                    raise ValueError(f'内置包 {key} 不能依赖玩家包 {dep}')
    slugs = {}
    for rid, resource in catalog['resources'].items():
        kind = resource['type']
        package = rid.partition('.')[0]
        if kind == 'core.TypePackage' and not _PLAYER.fullmatch(package):
            for dep in package_dependencies({'resources': [resource]}):
                if _PLAYER.fullmatch(dep):
                    raise ValueError(f'内置包 {package} 不能依赖玩家包 {dep}')
        if kind not in ('narrative.Story', 'narrative.World'):
            continue
        slug = resource['data'].get('slug')
        if not isinstance(slug, str) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', slug):
            raise ValueError(f'{rid} 短名无效：{slug!r}')
        if _PLAYER.fullmatch(package):
            if slug != package and not re.fullmatch(package + r'__[a-z][a-z0-9_-]*', slug):
                raise ValueError(f'{rid} 的短名须为 {package} 或 {package}__子名')
        elif '__' in slug:
            raise ValueError(f'内置资源 {rid} 的短名不能使用玩家命名空间：{slug}')
        if (kind, slug) in slugs:
            raise ValueError(f'重复的 {kind} 短名：{slug}（{slugs[kind, slug]}、{rid}）')
        slugs[kind, slug] = rid


def _linked(path):
    return path.is_symlink() or (os.name == 'nt' and path.is_junction())


def _validate_manifest(raw):
    if not isinstance(raw, dict) or raw.get('format') != FORMAT:
        raise ValueError(f'需要 {FORMAT} 清单，请先升级旧格式')
    manifest = _MANIFEST.validate_python(raw, strict=True, extra='forbid')
    name = _package_id(manifest['id'])
    if _PLAYER.fullmatch(name) and player_id(manifest['package_id']) != name:
        raise ValueError(f'{name} 与 package_id 不匹配')
    deps = manifest.get('requires', {})
    if deps.keys() != manifest.get('dependency_ids', {}).keys():
        raise ValueError(f'{name} 的 dependency_ids 必须逐一绑定 requires 中的依赖')
    for dep in deps:
        _package_id(dep)
    names, identities = set(), set()
    for item in manifest['resources']:
        if (not item['id'].startswith(name + '.') or item['id'] in names
                or item['resource_id'] in identities):
            raise ValueError(f"{name} 资源 ID 越界或重复：{item['id']}")
        names.add(item['id'])
        identities.add(item['resource_id'])
    _canonical(manifest).encode('utf-8')
    return manifest


def _discover(root):
    if not root.exists():
        return
    for folder in root.iterdir():
        if _linked(folder):
            raise ValueError(f'资源包不允许符号链接：{folder.name}')
        path = folder / 'package.yaml'
        if folder.is_dir() and (path.exists() or _linked(path)):
            yield _package_id(folder.name)


def parse_manifest(raw: str) -> dict:
    """Parse a standalone untrusted UTF-8 manifest without resolving references."""
    try:
        return _validate_manifest(yaml.load(raw, Loader=_Loader))
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError('资源包清单格式错误或嵌套过深') from exc


def _manifest(root, name, overrides):
    if root is None:
        if name not in overrides:
            raise ValueError(f'资源组合缺少依赖：{name}')
        manifest = _validate_manifest(overrides[name])
        if manifest['id'] != name:
            raise ValueError(f'资源包 id 与组合不符：{name}')
        return manifest
    path = root / name / 'package.yaml'
    if _linked(path.parent) or _linked(path):
        raise ValueError(f'资源包不允许符号链接：{name}/package.yaml')
    try:
        if name in overrides:
            raw = overrides[name]
        else:
            if not path.is_file():
                raise ValueError('资源包不存在')
            if path.stat().st_nlink != 1:
                raise ValueError('资源包清单必须是独立的普通文件')
            raw = yaml.load(path.read_text(encoding='utf-8'), Loader=_Loader)
        manifest = _validate_manifest(raw)
        if manifest['id'] != name:
            raise ValueError('资源包 id 与目录名不符')
        return manifest
    except (yaml.YAMLError, ValueError, OverflowError) as exc:
        raise ValueError(f'{name}/package.yaml: {exc}') from exc


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def provides(manifest):
    """The local label and metadata do not define a resource's behavior."""
    result = []
    for item in sorted(manifest['resources'], key=lambda x: x['id']):
        definition = {key: item[key] for key in ('type', 'extends', 'data') if key in item}
        definition['coexistence'] = item.get('coexistence', 'singleton')
        result.append(dict(id=item['id'], resource_id=item['resource_id'], resource_version=item['resource_version'],
                           coexistence=definition['coexistence'],
                           definition_digest=hashlib.sha256(_canonical(definition).encode()).hexdigest()))
    return result


def can_isolate(item):
    # These resources use global registrations or can schedule effects without an explicit caller.
    return item['type'] not in (BUILTINS - {'core.Action'}) and item['type'] not in {
        'narrative.World', 'narrative.Story', 'narrative.Views', 'narrative.Lore'}


def revision_groups(manifests):
    groups = {}
    for name, manifest in sorted(manifests.items()):
        declarations = {r['id']: r for r in manifest['resources']}
        for info in provides(manifest):
            key = info['id']
            groups.setdefault(info['resource_id'], []).append((info, declarations[key]))
    return groups


def _check_revisions(manifests):
    for uid, group in revision_groups(manifests).items():
        if len(group) == 1:
            continue
        versions = {}
        for info, _ in group:
            version = info['resource_version']
            if versions.setdefault(version, info['definition_digest']) != info['definition_digest']:
                raise ValueError(f'资源 {uid} {version} 同版本定义摘要冲突')
        if len(versions) > 1 and not all(info['coexistence'] == 'parallel' and can_isolate(item)
                                          for info, item in group):
            raise ValueError(f'资源 {uid} 含不可并存的版本，请在工坊解决冲突')


def _order(edges, kind):
    try:
        return list(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise ValueError(f'{kind}存在循环：{" -> ".join(exc.args[1])}') from exc


def _packages(names, root, overrides, *, private_root=None):
    pending = sorted(names)
    manifests = {}
    while pending:
        name = pending.pop()
        if name in manifests:
            continue
        source = root
        if private_root is not None and _PLAYER.fullmatch(name):
            workspace_namespace(name, player=True)
            source = private_root
        manifest = manifests[name] = _manifest(source, name, overrides)
        pending.extend(_package_id(dep) for dep in manifest.get('requires', {}))

    _check_revisions(manifests)
    edges = {name: sorted(m.get('requires', {})) for name, m in sorted(manifests.items())}
    packages, resources, owners = {}, {}, {}
    for name in _order(edges, '资源包依赖'):
        manifest = manifests[name]
        uid = manifest['package_id']
        if uid in owners:
            raise ValueError(f'重复的包身份 {uid}：{name}、{owners[uid]}')
        owners[uid] = name
        requires = manifest.get('requires', {})
        for dep, version in requires.items():
            if manifest['dependency_ids'][dep] != packages[dep]['package_id']:
                raise ValueError(f'{name} 依赖 {dep} 的包身份不符，请核对 dependency_ids')
            actual = packages[dep]['version']
            if actual != version:
                raise ValueError(f'{name} 依赖 {dep} 版本 {version}，实际为 {actual}')
        packages[name] = {'package_id': uid, 'version': manifest['version'], 'requires': requires,
                          'dependency_ids': manifest.get('dependency_ids', {}),
                          'digest': hashlib.sha256(_canonical(manifest).encode()).hexdigest()}
        if 'name' in manifest:
            packages[name]['name'] = manifest['name']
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


def load(names: list[str] | None = None, root: Path | None = None, *, overrides: dict | None = None,
         private_root: Path | None = None) -> dict:
    """An explicit root alone is a standalone library. A workspace has two independent roots."""
    if root is None:
        root = ROOT
        if private_root is None:
            private_root = player_root(root)
    root = Path(root)
    workspace = private_root is not None
    if workspace:
        private_root = Path(private_root)
        storage = user_scope.current()
        if storage is not None and private_root != storage.private:
            raise ValueError('私有资源目录不属于当前用户')
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict) or (names is not None and not isinstance(names, list)):
        raise ValueError('names 必须是列表或 None，overrides 必须是字典')
    for name in overrides:
        _package_id(name)
    try:
        selected = set(overrides) if names is None else set()
        for item in names or []:
            selected.add(_package_id(item))
        roots = (root, private_root) if workspace else (root,)
        for directory in roots:
            if names != [] and _linked(directory):
                raise ValueError(f'资源根目录不允许符号链接：{directory.name}')
            if names is None:
                for name in _discover(directory):
                    if workspace:
                        workspace_namespace(name, player=directory != root)
                    selected.add(name)
        catalog = _Catalog(*_packages(selected, root, overrides, private_root=private_root)).compile()
        if workspace:
            validate_workspace(catalog)
        return catalog
    except (OSError, RecursionError) as exc:
        raise ValueError('无法加载资源包') from exc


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
