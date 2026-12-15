"""Resolve local aliases and pin a closed dependency graph, never remote locations."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field

from .remote import MAX_PACKAGES, Digest, Name, PackagePin, Registry, coordinate_parts


class Conflict(ValueError):
    pass


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def serialize(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def registry(alias):
    remote = Registry.sources().get(alias)
    if not remote:
        raise ValueError('请选择已配置的资源源')
    return remote


def registries(lock):
    if lock['format'] == 1:
        return {lock['source']: lock['registry']}
    return lock['registries']


def entries(lock):
    # Present v1 as single-source without changing its serialized bytes or lock ID.
    for package in lock['packages']:
        yield {'source': lock['source'], 'kind': 'package', **package}


def split_root(root, default):
    alias, sep, coordinate = root.rpartition(':')
    coordinate_parts(coordinate)
    return (alias if sep else default), coordinate


class SharedPackage(PackagePin):
    source: Name


class SharedLock(BaseModel, strict=True):
    format: Literal['workshop.lock/1']
    source: Name
    registries: dict[Name, Digest] = Field(max_length=MAX_PACKAGES + 1)
    roots: list[str] = Field(min_length=1, max_length=MAX_PACKAGES)
    overrides: dict[Name, Name] = Field(max_length=MAX_PACKAGES)
    packages: list[SharedPackage] = Field(min_length=1, max_length=MAX_PACKAGES)


def fingerprints(sites):
    return {alias: digest(serialize(identity).encode()) for alias, identity in sites.items()}


def share(lock):
    # Use an allowlist: no local paths, free text, credentials, or manifest bytes.
    return SharedLock(format='workshop.lock/1', source=lock['source'], registries=fingerprints(registries(lock)),
                      roots=lock['roots'], overrides=lock.get('overrides', {}),
                      packages=[SharedPackage.model_validate(p) for p in entries(lock)])


def connect(aliases, expected):
    configured = Registry.sources()
    if not aliases <= configured.keys():
        raise ValueError('组合使用了未配置的源别名')
    remotes = {alias: configured[alias] for alias in sorted(aliases)}
    for alias, remote in remotes.items():
        if alias in expected and remote.url != expected[alias]['url']:
            raise Conflict(f'源 {alias} 地址已变化')
    sites = {alias: remote.identity() for alias, remote in remotes.items()}
    for alias in sites.keys() & expected.keys():
        if sites[alias] != expected[alias]:
            raise Conflict(f'源 {alias} 站点身份已变化')
    return remotes, sites


def reconnect(lock):
    sites = registries(lock)
    return connect(set(sites), sites)[0]


def resolve(source, roots, overrides, previous=None, shared=None):
    if not roots:
        raise ValueError('请选择根包')
    targets = [split_root(root, source) for root in sorted(roots)]
    source = source or targets[0][0]
    if len(set(targets)) != len(targets):
        raise ValueError('请选择不重复的根包')
    aliases = {source, *overrides.values(), *(alias for alias, _ in targets)}
    if shared and (aliases != shared.registries.keys() or any(p.source not in aliases for p in shared.packages)):
        raise Conflict('分享锁的源列表不一致')
    remotes, sites = connect(aliases, registries(previous) if previous else {})
    if previous and sites[source] != registries(previous)[previous['source']]:
        raise Conflict('组合已绑定其他默认站点，请另建组合')
    if shared and fingerprints(sites) != shared.registries:
        raise Conflict('分享锁与本机配置的站点身份不符')

    packages, paths, visiting, dependencies = {}, {}, set(), set()
    total = 0

    def visit(alias, coordinate, via=(), expected=None):
        nonlocal total
        key = f'{alias}:{coordinate}'
        path = (*via, key)
        if key in visiting:
            raise ValueError('循环依赖：' + ' → '.join(path))
        if key not in packages and len(packages) >= MAX_PACKAGES:
            raise ValueError('组合不能超过 64 个包')
        release = packages[key][1] if key in packages else remotes[alias].release(coordinate)
        if expected and release.sha256 != expected:
            raise Conflict('依赖摘要不符：' + ' → '.join(path))
        if key in packages:
            return
        if release.id in paths:
            raise Conflict('同名包冲突：' + ' → '.join(paths[release.id]) + '；' + ' → '.join(path))
        paths[release.id] = path
        total += release.size
        if total > 16 * 1024 * 1024:
            raise ValueError('组合不能超过 16 MiB')
        packages[key] = alias, release
        visiting.add(key)
        for name, dep in sorted(release.requires.items()):
            dependencies.add(name)
            visit(overrides.get(name, alias), f'{dep.namespace}/{name}@{dep.version}', path, dep.sha256)
        visiting.remove(key)

    for target in targets:
        visit(*target)
    if overrides.keys() - dependencies:
        raise ValueError('存在未使用的依赖源覆盖，请核对包 ID')
    pinned = [dict(source=alias, **release.model_dump()) for alias, release in packages.values()]
    lock = dict(format=2, source=source, registries=sites, roots=sorted(roots), overrides=overrides,
                packages=sorted(pinned, key=lambda p: p['id']))
    if shared and share(lock) != shared:
        raise Conflict('分享锁与重新解析的包或依赖不符')
    return lock
