"""A portable transport descriptor. Its contents never configure a network destination."""

from typing import Literal

from pydantic import BaseModel, Field

from . import swarm
from .locks import Conflict, entries, registry, release_digest, split_root
from .remote import MAX_PACKAGES, Digest, Name, PackagePin, Rating, Release, coordinate_parts
from .storage import scope, standalone


class PortablePackage(PackagePin):
    license: str = Field(max_length=256)
    rating: Rating
    release_digest: Digest
    attestations: list[dict] = Field(default_factory=list, max_length=128)


class Transfer(BaseModel, strict=True, extra='forbid'):
    format: Literal['meanwhile.transfer/1']
    roots: list[Name] = Field(min_length=1, max_length=MAX_PACKAGES)
    packages: list[PortablePackage] = Field(min_length=1, max_length=MAX_PACKAGES)


def export(lock):
    if lock['source'] == '@local':
        raise Conflict('私人创作和离线组合不能直接生成公开传输清单')
    roots = lock['roots'] if lock['source'] == '@peer' else sorted({
        coordinate_parts(split_root(root, lock['source'])[1])[1] for root in lock['roots']})
    return Transfer(format='meanwhile.transfer/1', roots=roots,
                    packages=[PortablePackage.model_validate(p) for p in entries(lock)]).model_dump()


def validated_lock(document):
    transfer = Transfer.model_validate(document, extra='forbid')
    packages = {p.id: p for p in transfer.packages}
    if (len(packages) != len(transfer.packages) or len(set(transfer.roots)) != len(transfer.roots)
            or sum(p.size for p in transfer.packages) > 16 * 1024 * 1024):
        raise ValueError('传输清单含重复项或超过 16 MiB')
    visited, stack = set(), set()

    def check(name):
        if name in visited:
            return packages[name].release_digest
        if name not in packages or name in stack:
            raise ValueError(f'依赖缺失或循环：{name}')
        stack.add(name)
        p = packages[name]
        children = {k: check(k) for k in p.requires}
        for dep, pin in p.requires.items():
            if (pin.version, pin.sha256) != (packages[dep].version, packages[dep].sha256):
                raise Conflict(f'{name} → {dep} 的精确版本或原文摘要不符')
        if release_digest(p.model_dump(), children) != p.release_digest:
            raise Conflict(f'{name} 发行摘要与传输清单不符')
        visited.add(name)
        stack.remove(name)
        return p.release_digest

    for name in transfer.roots:
        check(name)
    if visited != packages.keys():
        raise ValueError('传输清单存在未引用的包')
    return dict(format=3, source='@peer', roots=sorted(transfer.roots), overrides={}, packages=[
        dict(packages[name].model_dump(), source='@peer', description='') for name in sorted(packages)])


def preview(manager, profile_id, document, mirror=None):
    personal = scope() is not None
    if personal and mirror is not None:
        raise PermissionError('个人工坊不支持镜像')
    profile = manager.profile(profile_id)
    if profile['current_id']:
        raise Conflict('请为便携清单选择新组合，不覆盖已有组合')
    lock = validated_lock(document)
    rows = manager.display_packages(lock)
    for row in rows:
        row['cached'] = manager.blob(row['sha256']) is not None
    if not all(row['cached'] for row in rows):
        if personal:
            raise Conflict('个人工坊缺少所需缓存')
        if not mirror and not swarm.configured():
            raise Conflict('缓存不全，请显式配置下载节点或指定镜像')
    data = dict(profile_id=profile_id, action='transfer', revision=profile['revision'], lock=lock,
                mirror=mirror, mirror_url=registry(mirror).url if mirror else None)
    return dict(plan_id=manager.remember('profile', data), profile_id=profile_id, action='transfer',
                source=mirror or '@peer', roots=lock['roots'], packages=rows)


def fetch(data, entry):
    standalone()
    if not data['mirror']:
        return swarm.fetch(entry)
    remote = registry(data['mirror'])
    if remote.url != data['mirror_url']:
        raise Conflict('指定镜像地址已变化，请重新预览')
    expected = Release.model_validate(entry)
    actual = remote.release(expected.coordinate)
    if (actual.release_digest != expected.release_digest or actual.sha256 != expected.sha256
            or actual.package_id != expected.package_id or actual.size != expected.size):
        raise Conflict('镜像没有提供指定的发行物')
    return remote.request(actual.path + '/manifest', binary=True)
