"""Server-side snapshots for the local conflict editor. Never accept a client-supplied release."""

import json

from .locks import Conflict, SharedLock, digest, entries, reconnect, resolve, serialize, split_root
from .remote import MAX_PACKAGES, Release, coordinate_parts


def _releases(lock):
    return [*entries(lock), *lock.get('mirrors', [])]


def _download(lock, sources, *, checking=False):
    from .manager import decode

    remotes = reconnect(lock)
    packages = {p['id']: p for p in entries(lock)}
    for entry in _releases(lock):
        release = Release.model_validate(entry)
        remote = remotes[entry['source']]
        if checking and remote.release(release.coordinate) != release:
            raise Conflict(f'{release.coordinate} 远程版本信息已变化，请重新预取')
        # Check the bytes at each origin, even when the same SHA is already cached locally.
        raw = remote.request(release.path + '/manifest', binary=True)
        manifest = decode(release, raw)
        for name, dep in release.requires.items():
            provider = packages.get(name)
            if (not provider or provider['sha256'] != dep.sha256
                    or provider['package_id'] != manifest['dependency_ids'][name]):
                raise Conflict(f'{release.coordinate} 的精确依赖 {name} 与清单不符')
        if checking:
            if sources.get(release.sha256) != raw.decode():
                raise Conflict(f'{release.coordinate} 预取原文已变化')
        else:
            sources[release.sha256] = raw.decode()


def prefetch(manager, remote_roots, shared_locks, prefetch_id):
    request = digest(serialize([remote_roots, shared_locks]).encode())
    if prefetch_id:
        row = manager.operation(prefetch_id)
        if row['kind'] != 'prefetch' or not row['data']:
            raise ValueError('不是远程预取记录')
        data = json.loads(row['data'])
        if data['request'] != request:
            raise Conflict('远程输入已变化，请重新预取')
        return data['locks'], data['sources'], prefetch_id
    if not remote_roots and not shared_locks:
        return [], {}, None

    targets = [split_root(root, None) for root in remote_roots]
    if any(not alias for alias, _ in targets):
        raise ValueError('请指定工坊源：源别名:作者/包名@版本')
    documents = [SharedLock.model_validate(doc, extra='forbid') for doc in shared_locks]
    if len(targets) + sum(len(doc.roots) for doc in documents) > MAX_PACKAGES:
        raise ValueError('远程根包最多 64 个')

    # Root-to-root collisions belong in local._select, not in the registry resolver.
    # A shared document, on the other hand, must verify as one complete closed graph.
    locks, sources = [], {}
    size = count = 0
    for alias, roots, overrides, shared in [
        *((alias, [coordinate], {}, None) for alias, coordinate in dict.fromkeys(targets)),
        *((doc.source, doc.roots, doc.overrides, doc) for doc in documents),
    ]:
        lock = resolve(alias, roots, overrides, shared=shared)
        releases = _releases(lock)
        count += len(releases)
        size += sum(p['size'] for p in releases)
        if count > MAX_PACKAGES or size > 16 * 1024 * 1024:
            raise ValueError('远程预取最多 64 包、16 MiB')
        _download(lock, sources)
        locks.append(lock)
    key = manager.remember('prefetch', dict(request=request, locks=locks, sources=sources))
    return locks, sources, key


def root_names(lock):
    return {coordinate_parts(split_root(root, lock['source'])[1])[1] for root in lock['roots']}


def origin(entry):
    return f"{entry['source']}:{entry['namespace']}/{entry['id']}@{entry['version']}"


def _subset(lock, names):
    """Retain exactly the adopted closed subgraph, including its original signed mirrors."""
    if len(names) == len(lock['packages']):
        return lock
    packages = [p for p in entries(lock) if p['id'] in names]
    dependencies = {dep for p in packages for dep in p['requires']}
    roots = [root for root in lock['roots'] if coordinate_parts(split_root(root, lock['source'])[1])[1] in names]
    # A remote dependency may still be needed by a local file after its root was dropped.
    for p in packages:
        if p['id'] not in dependencies and p['id'] not in root_names(lock):
            roots.append(f"{p['source']}:{Release.model_validate(p).coordinate}")
    mirrors = [p for p in lock.get('mirrors', []) if p['id'] in names]
    aliases = {lock['source'], *(p['source'] for p in packages + mirrors)}
    return dict(lock, roots=sorted(roots), packages=packages,
                registries={k: v for k, v in lock['registries'].items() if k in aliases},
                overrides={k: v for k, v in lock['overrides'].items() if k in dependencies},
                **({'mirrors': mirrors} if 'mirrors' in lock else {}))


def adopted(graphs, selected, roots):
    """Keep provenance for selected roots first, then any providers used only by local consumers."""
    remaining = {c.key for c in selected.values()}
    result = []
    for primary in (True, False):
        for lock, graph in graphs:
            names = {name for name, c in graph.items() if selected.get(name) is c}
            if primary:
                todo = list(names & root_names(lock) & set(roots))
            else:
                todo = [name for name in names if graph[name].key in remaining]
            used = set()
            while todo:
                name = todo.pop()
                if name not in used:
                    used.add(name)
                    todo.extend(graph[name].manifest.get('requires', {}))
            if used:
                part = _subset(lock, used)
                if part not in result:
                    result.append(part)
                remaining.difference_update(graph[name].key for name in used)
    return result


def recheck(data):
    """Revalidate selected origins before Manager.apply stages a local plan."""
    locks = data.get('remote_locks', [])
    if locks != data['lock'].get('remote_locks', []):
        raise Conflict('预取来源与组合锁不一致')
    for lock in locks:
        _download(lock, data['sources'], checking=True)
