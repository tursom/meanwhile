"""Resolve local aliases and pin a closed dependency graph, never remote locations."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from .remote import MAX_PACKAGES, Digest, Name, PackagePin, Registry, coordinate_parts


class Conflict(ValueError):
    pass


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def serialize(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def release_digest(document, requires):
    identity = {k: document[k] for k in ('format', 'package_id', 'version', 'provides', 'size', 'sha256', 'license')}
    identity['requires'] = requires
    return digest(serialize(identity).encode())


def registry(alias):
    remote = Registry.sources().get(alias)
    if not remote:
        raise ValueError('请选择已配置的资源源')
    return remote


def check_format(lock):
    if lock.get('format') != 3:
        raise Conflict('不支持旧版组合锁，不能自动升级，请重新安装组合')


def registries(lock):
    check_format(lock)
    if lock['source'] in ('@local', '@peer'):
        raise Conflict('本地组合或便携组合没有绑定资源站')
    return lock['registries']


def entries(lock):
    check_format(lock)
    names, ids = set(), set()
    for package in lock['packages']:
        if package['id'] in names or package['package_id'] in ids:
            raise Conflict('组合锁中存在重复的运行名或 package_id')
        names.add(package['id'])
        ids.add(package['package_id'])
    return iter(lock['packages'])


def split_root(root, default):
    alias, sep, coordinate = root.rpartition(':')
    coordinate_parts(coordinate)
    return (alias if sep else default), coordinate


class SharedPackage(PackagePin):
    source: Name


class SharedLock(BaseModel, strict=True):
    format: Literal['meanwhile.lock/2']
    source: Name
    registries: dict[Name, Digest] = Field(max_length=MAX_PACKAGES + 1)
    roots: list[str] = Field(min_length=1, max_length=MAX_PACKAGES)
    overrides: dict[Name, Name] = Field(max_length=MAX_PACKAGES)
    packages: list[SharedPackage] = Field(min_length=1, max_length=MAX_PACKAGES)

    @model_validator(mode='before')
    @classmethod
    def check_format(cls, data):
        if isinstance(data, dict) and data.get('format') != 'meanwhile.lock/2':
            raise ValueError('仅支持 meanwhile.lock/2，旧版分享锁不能自动升级，请重新导出')
        return data


def fingerprints(sites):
    return {alias: digest(serialize(identity).encode()) for alias, identity in sites.items()}


def share(lock):
    # Use an allowlist: no local paths, free text, credentials, or manifest bytes.
    return SharedLock(format='meanwhile.lock/2', source=lock['source'], registries=fingerprints(registries(lock)),
                      roots=lock['roots'], overrides=lock['overrides'],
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

    previous_pins = {(p['package_id'], p['version']): p for p in entries(previous)} if previous else {}
    packages, paths, identities, visiting, dependencies = {}, {}, {}, set(), set()
    mirrors = {}
    total = 0

    def visit(alias, coordinate, via=(), expected=None):
        nonlocal total
        key = f'{alias}:{coordinate}'
        path = (*via, key)
        if key in visiting:
            raise ValueError('循环依赖：' + ' → '.join(path))
        if key in mirrors:
            release = mirrors[key][1]
            if expected and release.sha256 != expected:
                raise Conflict('依赖摘要不符：' + ' → '.join(path))
            return release.release_digest
        if key not in packages and len(packages) + len(mirrors) >= MAX_PACKAGES:
            raise ValueError('组合不能超过 64 个包')
        release = packages[key][1] if key in packages else remotes[alias].release(coordinate)
        if expected and release.sha256 != expected:
            raise Conflict('依赖摘要不符：' + ' → '.join(path))
        if key in packages:
            return release.release_digest
        if release.id in paths:
            primary = packages[paths[release.id][-1]][1]
            if (not release.release_digest or release.release_digest != primary.release_digest
                    or release.digest != primary.digest or release.package_id != primary.package_id):
                raise Conflict('同名包冲突：' + ' → '.join(paths[release.id]) + '；' + ' → '.join(path))
            mirrors[key] = alias, release
        elif release.package_id in identities:
            other = identities[release.package_id]
            raise Conflict(f'包身份冲突（package_id={release.package_id}）：' + ' → '.join(other) + '；' + ' → '.join(path))
        old = previous_pins.get((release.package_id, release.version))
        if old and (old['sha256'] != release.sha256 or old['digest'] != release.digest
                    or 'release_digest' in old and old['release_digest'] != release.release_digest):
            raise Conflict(f'{release.coordinate} 同一 package_id 和版本的摘要已变化')
        if key not in mirrors:
            paths[release.id] = path
            identities[release.package_id] = path
            total += release.size
            if total > 16 * 1024 * 1024:
                raise ValueError('组合不能超过 16 MiB')
            packages[key] = alias, release
        visiting.add(key)
        children = {}
        for name, dep in sorted(release.requires.items()):
            dependencies.add(name)
            children[name] = visit(overrides.get(name, alias), f'{dep.namespace}/{name}@{dep.version}', path, dep.sha256)
        visiting.remove(key)
        if release.release_digest != release_digest(release.model_dump(), children):
            raise Conflict('发行摘要与原文或依赖不符：' + ' → '.join(path))
        return release.release_digest

    for target in targets:
        visit(*target)
    if overrides.keys() - dependencies:
        raise ValueError('存在未使用的依赖源覆盖，请核对包 ID')
    pinned = [dict(source=alias, **release.model_dump()) for alias, release in packages.values()]
    lock = dict(format=3, source=source, registries=sites, roots=sorted(roots), overrides=overrides,
                packages=sorted(pinned, key=lambda p: p['id']))
    if mirrors:
        lock['mirrors'] = [dict(source=alias, **release.model_dump()) for alias, release in mirrors.values()]
    if shared and share(lock) != shared:
        raise Conflict('分享锁与重新解析的包或依赖不符')
    return lock
