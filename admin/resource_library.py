"""Admin bridge for source manifests and the resolved resource catalog."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
from tempfile import TemporaryDirectory

import yaml

import engine_bridge as bridge
import resource_catalog


CONTENT = bridge.ROOT / 'content'
MANIFEST = 'package.yaml'


class RevisionConflict(ValueError):
    pass


def _check_name(name: str) -> None:
    if not re.fullmatch('[a-z][a-z0-9_]*', name) or name == 'core':
        raise ValueError(f'非法或保留的资源包名：{name!r}')


@contextmanager
def _directory(name: Path | str, parent: int | None = None):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ValueError(f'资源目录不可用或为符号链接：{name}') from exc
    try:
        yield fd
    finally:
        os.close(fd)


def _read(root: int) -> dict[str, str]:
    sources = {}
    for name in sorted(os.listdir(root)):
        info = os.stat(name, dir_fd=root, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f'资源目录不允许符号链接：{name}')
        if not stat.S_ISDIR(info.st_mode):
            continue
        with _directory(name, root) as folder:
            try:
                fd = os.open(MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ValueError(f'{name}/{MANIFEST} 不可读取或为符号链接') from exc
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f'{name}/{MANIFEST} 必须是独立的普通文件')
                _check_name(name)
                sources[name] = stream.read().decode('utf-8')
    return sources


def _revision(sources: dict[str, str]) -> str:
    # Include comments, formatting and dependencies, not just semantic versions.
    return sha256(json.dumps(sources, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source_snapshot() -> tuple[dict[str, str], str]:
    with _directory(CONTENT) as root:
        sources = _read(root)
    return sources, _revision(sources)


def _replace(root: int, name: str, raw: str, revision: str) -> None:
    with _directory(name, root) as folder:
        tmp = f'.manifest-{secrets.token_hex(16)}'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(raw.encode('utf-8'))
                mode = os.stat(MANIFEST, dir_fd=folder, follow_symlinks=False).st_mode
                os.fchmod(fd, mode & 0o777)
            if (_revision(_read(root)) != revision
                    or not os.path.samestat(os.fstat(root), CONTENT.lstat())
                    or not os.path.samestat(os.fstat(folder), os.stat(name, dir_fd=root, follow_symlinks=False))):
                raise RevisionConflict('资源库在校验期间已变化，请刷新后重试')
            os.replace(tmp, MANIFEST, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            os.unlink(tmp, dir_fd=folder)
            raise


class _ManifestLoader(resource_catalog._Loader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent) or getattr(self.peek_event(), 'tag', None) is not None:
            raise ValueError('清单不支持 YAML 别名或显式标签')
        node = super().compose_node(parent, index)
        if node.tag == 'tag:yaml.org,2002:merge':
            raise ValueError('清单不支持 YAML 合并键')
        return node

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if not all(isinstance(key, str) for key in result):
            raise ValueError('清单中的键必须是字符串')
        return result


def _parse(name: str, raw: str) -> dict:
    try:
        data = yaml.load(raw, Loader=_ManifestLoader)
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
    except (yaml.YAMLError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError(f'{name}/{MANIFEST} 解析失败：{exc}') from exc
    if not isinstance(data, dict) or data.get('id') != name:
        raise ValueError(f'清单 id 必须与包目录 {name} 一致')
    if not isinstance(data.get('resources'), list) or not all(isinstance(r, dict) for r in data['resources']):
        raise ValueError(f'{name}.resources 必须是对象列表')
    return data


def _catalog(manifests: dict) -> dict:
    import resource_catalog
    import resource_runtime

    # Use the complete in-memory snapshot. Even missing dependencies must not
    # trigger a second, potentially raced traversal of the live content tree.
    with TemporaryDirectory() as tmp:
        overrides = {name: source['data'] for name, source in manifests.items()}
        catalog = resource_catalog.load(root=Path(tmp), overrides=overrides)
        resource_runtime.validate(catalog)
        return catalog


def _view(sources: dict[str, str], changed: str | None = None) -> dict:
    manifests = {name: {'raw': raw, 'data': None} for name, raw in sources.items()}
    errors = []
    for name, raw in sources.items():
        try:
            manifests[name]['data'] = _parse(name, raw)
        except ValueError as exc:
            errors.append(str(exc))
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
    if not os.path.lexists(CONTENT):
        return _view({})
    with _directory(CONTENT) as root:
        return _view(_read(root))


def _edit_resource(name: str, raw: str, resource: dict, create: bool) -> str:
    manifest = _parse(name, raw)
    rid = resource.get('id')
    if not isinstance(rid, str) or not rid.startswith(name + '.'):
        raise ValueError(f'资源 ID 必须以 {name}. 开头')
    items = manifest['resources']
    for index, item in enumerate(items):
        if isinstance(item, dict) and item.get('id') == rid:
            if create:
                raise ValueError(f'资源已存在：{rid}')
            items[index] = resource
            break
    else:
        if not create:
            raise ValueError(f'资源不存在：{rid}')
        items.append(resource)
    return bridge._dump_yaml(manifest)


def edit_package(name: str, revision: str, *, raw: str | None = None, resource: dict | None = None,
                 create: bool = False, save: bool = False) -> dict:
    _check_name(name)
    if (raw is None) == (resource is None) or (create and resource is None):
        raise ValueError('请提交整份 raw 清单或单个 resource；新建资源需提供 resource')
    with _directory(CONTENT) as root:
        # Also serialize writers in different service processes.
        fcntl.flock(root, fcntl.LOCK_EX)
        sources = _read(root)
        if _revision(sources) != revision:
            raise RevisionConflict('资源库版本已变化，请保留草稿并刷新后重试')
        if name not in sources:
            raise FileNotFoundError(f'未知资源包：{name}')
        if resource is not None:
            raw = _edit_resource(name, sources[name], resource, create)
        assert raw is not None
        sources[name] = raw
        view = _view(sources, changed=name)
        if save:
            _replace(root, name, raw, revision)
            return view
        return view['validation']
