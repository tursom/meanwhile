"""Preview and replay offline package selections without editing source manifests."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter

from meanwhile.contracts.packaging import RELEASE_FORMAT, parse_manifest, provides
from registry.backend.worker import can_isolate, compile_packages
from . import imports, trust
from .locks import Conflict, digest, entries, serialize
from .remote import MAX_BYTES, MAX_PACKAGES
from .storage import scope


@dataclass
class Candidate:
    raw: str
    manifest: dict
    origin: str
    key: str
    sha: str
    pins: dict

    @property
    def label(self):
        m = self.manifest
        return f"{m.get('name', m['id'])} {m['version']} · {self.origin} · {self.sha[:12]}"

    def release(self, packages):
        m = self.manifest
        requires = {dep: dict(namespace='local', version=version, sha256=packages[dep].sha)
                    for dep, version in m.get('requires', {}).items()}
        return dict(source='@local', format=RELEASE_FORMAT, id=m['id'], package_id=m['package_id'],
                    version=m['version'], size=len(self.raw.encode()), sha256=self.sha, namespace='local',
                    digest=digest(serialize(m).encode()), requires=requires, provides=provides(m),
                    kind='package', license='', rating='general', description='')


def _option(key, label, disabled=None):
    return {'id': key, 'label': label, **({'disabled': disabled} if disabled else {})}


def _choice(conflicts, decisions, kind, identity, title, detail, paths, options):
    # A previously selected option must not transfer to a different set of candidates.
    key = digest(serialize([kind, identity, options]).encode())
    valid = {opt['id'] for opt in options if not opt.get('disabled')}
    selected = decisions.get(key)
    if selected not in valid:
        selected = None
    conflicts.append(dict(id=key, kind=kind, title=title, detail=detail, paths=paths,
                          options=options, selected=selected))
    return selected


def _revision_choices(manifests, paths, decisions, pins):
    """Select exact revisions. Only explicitly compatible inert data may be rebound."""
    resolved = deepcopy(manifests)
    conflicts, bindings = [], []
    simple_types = {item['id'] for m in manifests.values() for item in m['resources']
                    if item['type'] == 'core.ResourceType' and 'extends' not in item
                    and isinstance(fields := item['data'].get('fields'), dict)
                    and all(isinstance(f, dict) and f.get('type') in ('text', 'texts', 'integer', 'boolean')
                            for f in fields.values())}
    groups = defaultdict(list)
    for name in sorted(resolved):
        package = resolved[name]
        items = {item['id']: item for item in package['resources']}
        for info in provides(package):
            groups[info['resource_id']].append((info, items[info['id']]))
    for uid, group in sorted(groups.items()):
        variants = defaultdict(list)
        for info, item in group:
            variants[info['resource_version'], info['definition_digest']].append((info, item))
        if len(variants) > 1:
            same_version = len({version for version, _ in variants}) < len(variants)
            parallel = all(info['coexistence'] == 'parallel' and can_isolate(item)
                           for info, item in group)
            choices = [_option('parallel', '分别绑定各自版本', None if parallel and not same_version else
                               '同版本摘要冲突' if same_version else '存在单例或无法隔离的定义')]
            for (version, sha), holders in variants.items():
                target = holders[0][1]
                reason = None
                for info, item in group:
                    if info['resource_version'] == version and info['definition_digest'] == sha:
                        continue
                    if same_version:
                        reason = '同版本不同摘要，请排除冲突包或另建组合'
                    elif version not in item.get('accepts', []):
                        reason = f"{item['id']} 未声明接受 {version}"
                    elif (item['type'] != target['type'] or item['type'] not in simple_types
                          or not can_isolate(item) or 'extends' in item or 'extends' in target):
                        reason = '类型、引用、继承或系统行为不能直接改绑'
                    if reason:
                        break
                choices.append(_option(sha + '@' + version, f"统一使用 {target['id']} {version}", reason))
            labels = []
            for info, item in group:
                owner = item['id'].partition('.')[0]
                labels.append(f"{paths[owner]} → {item['id']} {info['resource_version']} · "
                              f"{info['definition_digest'][:12]} · {serialize(item['data'])[:240]}")
            providers = [(item['id'], pins[item['id'].partition('.')[0]]) for _, item in group]
            selection = _choice(conflicts, decisions, 'resource', [uid, sorted(variants), providers],
                                f"{group[0][0]['id']} · 资源修订冲突", uid, labels, choices)
            if not selection:
                continue
            if selection != 'parallel':
                sha, version = selection.split('@')
                holders = variants[version, sha]
                chosen = holders[0][1]
                for _, item in group:
                    for field in ('resource_version', 'data', 'coexistence'):
                        if field in chosen:
                            item[field] = deepcopy(chosen[field])
                        else:
                            item.pop(field, None)
                variants = {(version, sha): holders + [pair for pair in group if pair not in holders]}
        for (version, sha), holders in sorted(variants.items()):
            bindings.append(dict(resource_id=uid, resource_version=version, definition_digest=sha,
                                 provider=holders[0][0]['id'], targets=sorted(info['id'] for info, _ in holders)))
    return resolved, conflicts, bindings


def restore(lock, manifests):
    """Re-derive the approved binding table from immutable package sources on every open."""
    pins = {entry['id']: entry['sha256'] for entry in entries(lock)}
    resolved, conflicts, bindings = _revision_choices(manifests, {k: k for k in manifests}, lock['decisions'], pins)
    if any(not c['selected'] for c in conflicts) or bindings != lock['bindings']:
        raise Conflict('本地组合的资源修订或选择已变化，请重新预览')
    return resolved


def _select(roots, candidates, decisions, conflicts, errors, exclude):
    # Collect each root's exact dependencies separately. A package may be removed only
    # together with every root that requires its conflicting immutable version.
    by_dep = defaultdict(list)
    for c in candidates.values():
        m = c.manifest
        by_dep[m['id'], m['package_id'], m['version']].append(c)
    reachable = defaultdict(dict)
    used, providers = {}, {}
    for root in roots:
        queue = [(root, root.label)]
        while queue:
            c, path = queue.pop()
            if root.key in reachable[c.key]:
                continue
            reachable[c.key][root.key] = path
            used[c.key] = c
            m = c.manifest
            for dep, version in m.get('requires', {}).items():
                found = by_dep[dep, m['dependency_ids'][dep], version]
                if (exact := c.pins.get(dep)):
                    found = [provider for provider in found if provider.key == exact]
                elif len(found) > 1:
                    found = [p for p in found if p.key not in exclude and p.sha not in exclude]
                if not found:
                    errors.add(f'{path} → 缺少 {dep} {version}（{m["dependency_ids"][dep]}），请添加完整包')
                elif len(found) > 1:
                    # Only new, unpinned consumers may choose between same-identity providers.
                    # An indirect provider need not itself be an excludable root.
                    edge = (c.key, dep)
                    if edge not in providers:
                        pool = sorted(found, key=lambda p: p.key)
                        providers[edge] = _choice(conflicts, decisions, 'dependency', edge,
                            f'{m["id"]} → {dep}@{version} · 选择依赖原文', m['dependency_ids'][dep],
                            [f'{p.origin} · {p.sha}' for p in pool], [_option(p.key, p.label) for p in pool])
                    if not providers[edge]:
                        errors.add(f'{path} → {dep} {version} 有多个原文摘要或依赖绑定，请指定原文或排除冲突包')
                        continue
                    found = [candidates[providers[edge]]]
                if found:
                    queue.append((found[0], f'{path} → {dep}@{version} · {found[0].sha[:12]}'))
    removed, reported = set(), set()
    for field in ('package_id', 'id'):
        groups = defaultdict(list)
        for c in used.values():
            if reachable[c.key].keys() - removed:
                groups[c.manifest[field]].append(c)
        for identity, pool in sorted(groups.items()):
            keys = frozenset(c.key for c in pool)
            if len(pool) < 2 or keys in reported:
                continue
            reported.add(keys)
            pool.sort(key=lambda c: c.key)
            options, drops = [], {}
            for keep in pool:
                drop = {root for other in pool if other != keep for root in reachable[other.key]} - removed
                drops[keep.key] = drop
                disabled = None if reachable[keep.key].keys() - drop - removed else '必需引用仍有冲突'
                names = '、'.join(c.label for c in roots if c.key in drop)
                options.append(_option(keep.key, f'保留 {keep.label}；停用 {names}', disabled))
            paths = [f'{p} · {c.key}' for c in pool for p in reachable[c.key].values()]
            chosen = _choice(conflicts, decisions, 'package', identity, '包版本或运行名冲突',
                             identity, paths, options)
            if chosen:
                removed.update(drops[chosen])
    paths, selected = {}, {}
    for key, c in used.items():
        for root, path in reachable[key].items():
            if root not in removed:
                selected[c.manifest['id']] = c
                paths[c.manifest['id']] = path
                break
    return selected, paths, [c for c in roots if c.key not in removed]


def preview(manager, snapshot, *, profile_id, manifests, workspace, decisions, exclude, base_lock=None,
            remote_roots=(), shared_locks=(), prefetch_id=None):
    if scope() is not None and (workspace or remote_roots or shared_locks or prefetch_id is not None):
        raise PermissionError('个人工坊仅支持直接提供清单')
    current = manager.profile(profile_id)
    if current['current_id'] != base_lock:
        raise Conflict('目标组合已变化，请刷新或另建组合')
    candidates, roots, conflicts, errors = {}, {}, [], set()
    workspace_revision = None
    prior, graphs = {}, []
    by_sha = defaultdict(list)
    total = 0

    def add(raw, origin, root=False, pins=None):
        nonlocal total
        data = raw.encode()
        sha = digest(data)
        # Equal parent bytes can pin different transitive dependency trees on two sites.
        key = digest(serialize([sha, pins]).encode()) if pins else sha
        if pins is None and len(by_sha[sha]) == 1:
            key = by_sha[sha][0].key
        if key not in candidates:
            total += len(data)
            if len(data) > MAX_BYTES or total > 16 * 1024 * 1024 or len(candidates) >= MAX_PACKAGES:
                raise ValueError('每包最多 2 MiB，组合最多 64 包、16 MiB')
            candidates[key] = Candidate(raw, parse_manifest(raw), origin, key, sha, pins or {})
            by_sha[sha].append(candidates[key])
        elif origin not in candidates[key].origin.split('、'):
            candidates[key].origin += '、' + origin
        if root:
            roots[key] = candidates[key]
        return candidates[key]

    def locked(lock, sources, names):
        rows = {p['id']: p for p in entries(lock)}
        graph = {}
        try:
            order = TopologicalSorter({k: p['requires'] for k, p in rows.items()}).static_order()
            for name in order:
                if name not in rows:
                    raise Conflict(f'锁缺少依赖 {name}')
                entry = rows[name]
                pins = {}
                for dep, pin in entry['requires'].items():
                    if graph[dep].sha != pin['sha256']:
                        raise Conflict(f'{name} 锁定的 {dep} 原文摘要不符')
                    pins[dep] = graph[dep].key
                origin = '当前组合' if sources is None else imports.origin(entry)
                raw = manager.blob(entry['sha256']) if sources is None else sources[entry['sha256']].encode()
                if raw is None or digest(raw) != entry['sha256']:
                    raise Conflict('组合原文缺失或损坏')
                graph[name] = add(raw.decode(), origin, name in names, pins)
        except CycleError as exc:
            raise Conflict('锁中存在循环依赖') from exc
        return graph

    if base_lock:
        lock = manager.current_lock(profile_id, base_lock)
        if lock['source'] != '@local':
            raise Conflict('请使用独立的本地组合，不覆盖远程组合')
        prior = lock['decisions']
        current_graph = locked(lock, None, lock['roots'])
        for remote in lock.get('remote_locks', []):
            graph = {p['id']: current_graph[p['id']] for p in entries(remote)}
            for entry in entries(remote):
                graph[entry['id']].origin += '、' + imports.origin(entry)
            graphs.append((remote, graph))
    if remote_roots or shared_locks or prefetch_id:
        fetched, sources, prefetch_id = imports.prefetch(manager, remote_roots, shared_locks, prefetch_id)
        for remote in fetched:
            graphs.append((remote, locked(remote, sources, imports.root_names(remote))))
    for raw in manifests:
        add(raw, '导入文件', True)
    if workspace:
        sources, workspace_revision = snapshot()
        todo, seen = list(workspace), set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            if name not in sources:
                errors.add(f'本机资源不存在：{name}')
                continue
            obj = add(sources[name], '工作区', name in workspace)
            if obj.manifest['id'] != name:
                raise ValueError(f'{name} 清单 ID 与目录不符')
            todo.extend(obj.manifest.get('requires', {}))

    active = [root for key, root in roots.items() if key not in exclude and root.sha not in exclude]
    if not active:
        errors.add('请至少选择一个根包')
    packages, paths, kept = _select(active, candidates, decisions, conflicts, errors, exclude)
    root_names = [c.manifest['id'] for c in kept]
    bindings = []
    plan = None
    evidence = {}
    if not errors and all(c['selected'] for c in conflicts):
        source = {name: c.manifest for name, c in packages.items()}
        pins = {name: c.sha for name, c in packages.items()}
        resolved, rows, bindings = _revision_choices(source, paths, {**prior, **decisions}, pins)
        conflicts.extend(rows)
        if all(c['selected'] for c in rows):
            try:
                compile_packages(resolved, allow_parallel=True)
            except (ValueError, RecursionError) as exc:
                errors.add(f'装配校验失败：{str(exc)[:1200]}')
            if not errors:
                remote_locks = imports.adopted(graphs, packages, root_names)
                lock = dict(format=3, source='@local', roots=sorted(root_names), overrides={}, bindings=bindings,
                            remote_locks=remote_locks,
                            decisions={c['id']: c['selected'] for c in rows},
                            packages=[packages[k].release(packages) for k in sorted(packages)])
                for remote in remote_locks:
                    for entry in entries(remote):
                        info = trust.security(manager.db, entry)
                        evidence[entry['id']] = dict(security=info, release_digest=entry['release_digest'])
                        if info['status'] == 'blocked':
                            errors.add(f"{entry['id']}：{info['reason']}")
                if not errors:
                    plan = manager.remember('profile', dict(profile_id=profile_id, action='local', lock=lock,
                                            revision=current['revision'], workspace_revision=workspace_revision,
                                            remote_locks=remote_locks, sources={c.sha: c.raw for c in packages.values()}))
    return dict(profile_id=profile_id, ready=plan is not None, plan_id=plan, conflicts=conflicts, prefetch_id=prefetch_id,
                roots=[dict(key=c.key, label=c.label, origin=c.origin, sha256=c.sha, active=c in kept)
                       for c in roots.values()],
                packages=[dict(id=c.manifest['id'], package_id=c.manifest['package_id'],
                               version=c.manifest['version'], sha256=c.sha, origin=c.origin,
                               **evidence.get(c.manifest['id'], {})) for c in packages.values()],
                errors=sorted(errors), bindings=bindings)
