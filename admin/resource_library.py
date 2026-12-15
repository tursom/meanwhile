"""Admin bridge for source manifests and the resolved resource catalog."""

from __future__ import annotations

from contextlib import contextmanager, ExitStack, suppress
from dataclasses import dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat
from typing import NamedTuple
from uuid import uuid4

import yaml

import engine_bridge as bridge
import local_files as files
import resource_catalog


CONTENT = bridge.ROOT / 'content'
MANIFEST = 'package.yaml'


class RevisionConflict(ValueError):
    pass


class _Source(NamedTuple):
    raw: str
    namespace: str | None


@dataclass
class _Snapshot:
    sources: dict[str, _Source] = field(default_factory=dict)
    # Compare physical identities within a write, never expose them in the public revision.
    identities: dict[Path, tuple[int, ...]] = field(default_factory=dict)

    def check_revision(self, revision: str) -> None:
        if _revision(self.sources) != revision:
            raise RevisionConflict('资源库版本已变化，请保留草稿并刷新后重试')


def _identity(info: os.stat_result) -> tuple[int, ...]:
    if stat.S_ISDIR(info.st_mode):
        return info.st_dev, info.st_ino
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_nlink


@contextmanager
def _directory(name: Path | str, parent: int | Path | None = None):
    with ExitStack() as stack:
        try:
            folder = stack.enter_context(files.directory(name, parent))
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise ValueError(f'资源目录不可用或为符号链接：{name}') from exc
        yield folder


def _read(root: int | Path, path: Path, snapshot: _Snapshot, *, player: bool) -> None:
    snapshot.identities[path] = _identity(files.info(root))
    for name in sorted(os.listdir(root)):
        info = files.info(root, name)
        if files.linked(info):
            raise ValueError(f'资源目录不允许符号链接：{name}')
        if not stat.S_ISDIR(info.st_mode):
            continue
        with _directory(name, root) as folder:
            try:
                manifest_info = files.info(folder, MANIFEST)
                if not stat.S_ISREG(manifest_info.st_mode):
                    raise ValueError(f'{name}/{MANIFEST} 必须是普通文件')
                fd = files.open_file(folder, MANIFEST, os.O_RDONLY)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ValueError(f'{name}/{MANIFEST} 不可读取或为符号链接') from exc
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(fd)
                if not os.path.samestat(manifest_info, info):
                    raise RevisionConflict('读取期间清单已被替换，请刷新后重试')
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f'{name}/{MANIFEST} 必须是独立的普通文件')
                namespace = resource_catalog.workspace_namespace(name, player=player)
                if name in snapshot.sources:
                    raise ValueError(f'重复的资源包：{name}')
                snapshot.sources[name] = _Source(stream.read().decode('utf-8'), namespace)
                snapshot.identities[path / name] = _identity(files.info(folder))
                # Compare lstat with lstat: Windows fstat may report different timestamp precision.
                snapshot.identities[path / name / MANIFEST] = _identity(manifest_info)


def _snapshot(parent: int | Path) -> _Snapshot:
    result = _Snapshot()
    for path, player in ((CONTENT, False), (resource_catalog.player_root(CONTENT), True)):
        with ExitStack() as stack:
            try:
                root = stack.enter_context(_directory(path.name, parent))
            except FileNotFoundError:
                continue
            _read(root, path, result, player=player)
    return result


def _revision(sources: dict[str, _Source]) -> str:
    # Include comments, formatting and dependencies, not just semantic versions.
    return sha256(json.dumps(sources, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@contextmanager
def _workspace():
    # Both roots share a lock even before the first player package exists.
    with _directory(CONTENT.parent) as parent, files.locked(parent):
        yield parent, _snapshot(parent)


def source_snapshot() -> tuple[dict[str, str], str]:
    with _workspace() as (_, snapshot):
        return {name: src.raw for name, src in snapshot.sources.items()}, _revision(snapshot.sources)


@contextmanager
def _target(parent: int | Path, name: str, *, create: bool):
    info = None
    if create:
        files.mkdir(parent, name)
    try:
        with _directory(name, parent) as folder:
            info = files.info(folder)
            yield folder
    except BaseException:
        if create and info is not None:
            # Remove only our own empty directory, never a replacement or a competing file.
            with suppress(OSError):
                if os.path.samestat(info, files.info(parent, name)):
                    files.rmdir(parent, name)
        raise


@contextmanager
def _stage(folder: int | Path, raw: str, *, create: bool):
    tmp = f'.manifest-{secrets.token_hex(16)}'
    fd = files.open_file(folder, tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    opened = os.fstat(fd)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw.encode('utf-8'))
            if not create and os.name != 'nt':
                os.fchmod(fd, files.info(folder, MANIFEST).st_mode & 0o777)
            stream.flush()
            os.fsync(fd)
        staged = files.info(folder, tmp)
        if not os.path.samestat(opened, staged) or staged.st_nlink != 1:
            raise RevisionConflict('暂存文件已变化，请刷新后重试')
        yield tmp, _identity(staged)
    except BaseException:
        with suppress(FileNotFoundError):
            if os.path.samestat(opened, files.info(folder, tmp)):
                files.unlink(folder, tmp)
        raise


def _store(parent: int | Path, snapshot: _Snapshot, name: str, source: _Source) -> None:
    path = CONTENT if source.namespace is None else resource_catalog.player_root(CONTENT)
    create = name not in snapshot.sources
    conflict = '资源库在校验期间已变化，请刷新后重试'
    try:
        with ExitStack() as stack:
            root = stack.enter_context(_target(parent, path.name, create=path not in snapshot.identities))
            root_id = _identity(files.info(root))
            if snapshot.identities.setdefault(path, root_id) != root_id:
                raise RevisionConflict(conflict)
            folder = stack.enter_context(_target(root, name, create=create))
            if not create and _identity(files.info(folder)) != snapshot.identities[path / name]:
                raise RevisionConflict(conflict)
            tmp, staged = stack.enter_context(_stage(folder, source.raw, create=create))
            if (_snapshot(parent) != snapshot
                    or not os.path.samestat(files.info(parent), CONTENT.parent.lstat())
                    or not os.path.samestat(files.info(root), files.info(parent, path.name))
                    or not os.path.samestat(files.info(folder), files.info(root, name))
                    or _identity(files.info(folder, tmp)) != staged):
                raise RevisionConflict(conflict)
            if create:
                files.publish_new(folder, tmp, MANIFEST)
            else:
                if _identity(files.info(folder, MANIFEST)) != snapshot.identities[path / name / MANIFEST]:
                    raise RevisionConflict(conflict)
                files.replace(folder, tmp, MANIFEST)
    except (FileExistsError, FileNotFoundError) as exc:
        raise RevisionConflict(f'资源包目录已存在或已变更：{name}') from exc


def _draft(name: str, raw: str) -> dict:
    # Use the engine's safe YAML subset before filling fields required by parse_manifest.
    try:
        data = yaml.load(raw, Loader=resource_catalog._Loader)
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
    except (yaml.YAMLError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError(f'{name}/{MANIFEST} 解析失败：{exc}') from exc
    if not isinstance(data, dict):
        raise ValueError(f'{name}/{MANIFEST} 必须是对象')
    return data


def _catalog(manifests: dict) -> dict:
    import resource_runtime

    # Use the complete in-memory snapshot. Even missing dependencies must not
    # trigger a second, potentially raced traversal of the live content tree.
    catalog = resource_catalog.load_closed({name: source['data'] for name, source in manifests.items()})
    resource_catalog.validate_workspace(catalog)
    resource_runtime.validate(catalog)
    return catalog


def _view(sources: dict[str, _Source], changed: str | None = None) -> dict:
    manifests = {}
    errors = []
    for name, (raw, namespace) in sources.items():
        manifests[name] = {'raw': raw, 'data': None, 'namespace': namespace,
                           'origin': 'builtin' if namespace is None else 'player'}
        try:
            data = resource_catalog.parse_manifest(raw)
            if data['id'] != name:
                raise ValueError('清单 id 必须与包目录一致')
            manifests[name]['data'] = data
        except ValueError as exc:
            errors.extend(f'{name}/{MANIFEST}: {error}' for error in bridge._format_errors(exc))
    catalog = {'packages': {}, 'resources': {}, 'references': {}}
    if sources and not errors:
        try:
            catalog = _catalog(manifests)
        except (ValueError, yaml.YAMLError, FileNotFoundError) as exc:
            errors.extend(bridge._format_errors(exc))
    if errors and changed:
        raise ValueError('；'.join(errors))
    # Keep source editing available even when a broken manifest prevents loading.
    reverse = {rid: [] for rid in catalog['resources']}
    for rid, targets in sorted(catalog['references'].items()):
        for target in targets:
            reverse.setdefault(target, []).append(rid)
    return {**catalog, 'referenced_by': reverse, 'manifests': manifests, 'revision': _revision(sources),
            'validation': {'valid': not errors, 'errors': errors}}


def list_resources() -> dict:
    with _workspace() as (_, snapshot):
        return _view(snapshot.sources)


def create_package(revision: str, name: str) -> dict:
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 64 or not name.isprintable():
        raise ValueError('资源包名称须为 1 到 64 个可见字符')
    with _workspace() as (parent, snapshot):
        snapshot.check_revision(revision)
        package_id = str(uuid4())
        key = resource_catalog.player_id(package_id)
        if key in snapshot.sources:
            raise RevisionConflict(f'资源包已存在：{key}')
        raw = bridge._dump_yaml({'format': resource_catalog.FORMAT, 'package_id': package_id, 'id': key,
                                 'name': name.strip(), 'version': '1.0.0', 'requires': {},
                                 'dependency_ids': {}, 'resources': []})
        source = _Source(raw, resource_catalog.workspace_namespace(key, player=True))
        view = _view({**snapshot.sources, key: source}, changed=key)
        _store(parent, snapshot, key, source)
        return {**view, 'created_package': key}


def _edit_resource(name: str, manifest: dict, resource: dict, create: bool) -> dict:
    rid = resource.get('id')
    if not isinstance(rid, str) or not rid.startswith(name + '.'):
        raise ValueError(f'资源 ID 必须以 {name}. 开头')
    items = manifest['resources'].copy()
    for index, item in enumerate(items):
        if item['id'] == rid:
            if create:
                raise ValueError(f'资源已存在：{rid}')
            items[index] = resource.copy()
            if 'coexistence' in item:
                items[index].setdefault('coexistence', item['coexistence'])
            break
    else:
        if not create:
            raise ValueError(f'资源不存在：{rid}')
        if 'resource_id' in resource:
            raise ValueError('新建资源表单的 resource_id 由服务端分配')
        items.append(resource.copy())
    return {**manifest, 'resources': items}


def _complete(manifest: dict, previous: dict, sources: dict[str, _Source]) -> bool:
    """Fill omissions only; never replace a supplied identity to make a draft validate."""
    if 'package_id' in previous and manifest.get('package_id') != previous['package_id']:
        raise ValueError('已有资源包的 package_id 不可修改或删除')
    changed = False
    requires = manifest.get('requires', {})
    if requires:
        bindings = manifest.setdefault('dependency_ids', {})
        if not isinstance(requires, dict) or not isinstance(bindings, dict):
            raise ValueError('requires 和 dependency_ids 必须是对象')
        for dep in requires:
            if dep in bindings:
                continue
            if dep not in sources:
                raise ValueError(f'资源组合缺少依赖：{dep}')
            bindings[dep] = resource_catalog.parse_manifest(sources[dep].raw)['package_id']
            changed = True

    existing = {}
    old = previous.get('resources')
    if isinstance(old, list):
        existing = {r['id']: r for r in old if isinstance(r, dict) and isinstance(r.get('id'), str)}
    if not isinstance(manifest.get('resources'), list):
        raise ValueError('resources 必须是对象列表')
    for item in manifest['resources']:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            raise ValueError('每个资源须提供字符串 id')
        original = existing.get(item['id'], {})
        if 'resource_id' not in item:
            item['resource_id'] = original.get('resource_id') or str(uuid4())
            changed = True
        if 'resource_id' in original and item['resource_id'] != original['resource_id']:
            raise ValueError(f"已有资源 {item['id']} 的 resource_id 不可修改")
        if 'resource_version' not in item:
            item['resource_version'] = original.get('resource_version', '1.0.0')
            changed = True
    return changed


def edit_package(name: str, revision: str, *, raw: str | None = None, resource: dict | None = None,
                 create: bool = False, save: bool = False) -> dict:
    if (raw is None) == (resource is None) or (create and resource is None):
        raise ValueError('请提交整份 raw 清单或单个 resource；新建资源需提供 resource')
    with _workspace() as (parent, snapshot):
        snapshot.check_revision(revision)
        original = snapshot.sources.get(name)
        if original is None:
            # Existing keys were already checked against their physical root by _read.
            try:
                resource_catalog.workspace_namespace(name, player=False)
            except ValueError:
                resource_catalog.workspace_namespace(name, player=True)
            raise FileNotFoundError(f'未知资源包：{name}')
        if resource is not None:
            previous = resource_catalog.parse_manifest(original.raw)
            manifest = _edit_resource(name, previous, resource, create)
        else:
            assert raw is not None
            manifest = _draft(name, raw)
            # Keep raw repair available even if the old source is not parseable YAML.
            previous = {}
            with suppress(ValueError):
                previous = _draft(name, original.raw)
        if _complete(manifest, previous, snapshot.sources) or raw is None:
            raw = bridge._dump_yaml(manifest)
        source = _Source(raw, original.namespace)
        view = _view({**snapshot.sources, name: source}, changed=name)
        if save:
            _store(parent, snapshot, name, source)
            return view
        return view['validation']
