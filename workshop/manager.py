"""Exact-version resolution and transactional local profiles. No server dependencies."""

from contextlib import ExitStack, contextmanager
import json
import sqlite3
import time
from uuid import uuid4

import resource_catalog
import setting

from .locks import (Conflict, SharedLock, check_format, digest, entries, reconnect, registries, registry,
                    release_digest, resolve, serialize, share, split_root)
from .remote import MAX_BYTES, MAX_PACKAGES, Registry, Release, coordinate_parts
from .storage import index, plan_scope, scope, standalone, writing
from . import local, swarm, transfer, trust


def publication(manifest, raw, license, requires):
    if not all(requires.values()):
        raise Conflict('依赖缺少发行摘要')
    doc = dict(format='meanwhile.release/2', package_id=manifest['package_id'], version=manifest['version'],
               sha256=digest(raw.encode()), size=len(raw.encode()), provides=resource_catalog.provides(manifest),
               license=license, requires=requires)
    doc['release_digest'] = release_digest(doc, requires)
    return doc


def decode(package, raw):
    if len(raw) != package.size or digest(raw) != package.sha256:
        raise Conflict(f'{package.coordinate} 原文摘要或大小不符')
    manifest = resource_catalog.parse_manifest(raw.decode('utf-8'))
    if (manifest['id'] != package.id or manifest['version'] != package.version
            or manifest['package_id'] != package.package_id or resource_catalog.provides(manifest) != package.provides
            or manifest.get('requires', {}) != {k: v.version for k, v in package.requires.items()}
            or digest(serialize(manifest).encode()) != package.digest):
        raise Conflict(f'{package.coordinate} 清单与锁定信息不符')
    return manifest


SCHEMA = '''
    CREATE TABLE IF NOT EXISTS blobs (sha TEXT PRIMARY KEY, raw BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS locks (id TEXT PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS profiles (name TEXT PRIMARY KEY, current_id TEXT, previous_id TEXT,
                                         revision INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, created INTEGER NOT NULL, kind TEXT NOT NULL,
                                      data TEXT, result TEXT);
    CREATE TABLE IF NOT EXISTS bundles (name TEXT PRIMARY KEY, package_id TEXT UNIQUE NOT NULL);
''' + trust.SCHEMA


@contextmanager
def database(*, readonly=False):
    with index(SCHEMA, readonly=readonly) as db:
        yield Manager(db)


@contextmanager
def profile_manifests(profile_id, lock_id):
    """One closed snapshot. For save publication re-enter *inside* user.publication()."""
    if scope() is None:
        raise PermissionError('个人工坊需要用户身份')
    if not profile_id or not lock_id:
        raise ValueError('需要同时指定组合及组合锁')
    with ExitStack() as stack:
        try:
            manager = stack.enter_context(database(readonly=True))
            manager.db.execute('BEGIN')
            manifests = manager.manifests(profile_id, lock_id)
        except FileNotFoundError:
            raise FileNotFoundError('组合不存在') from None
        except (sqlite3.Error, OSError) as exc:
            raise Conflict('工坊索引不可用') from exc
        yield manifests


def _offline(lock):
    if lock['source'] == '@peer':
        if transfer.validated_lock(transfer.export(lock)) != lock:
            raise Conflict('便携组合锁不一致')
    elif (lock['source'] != '@local' or lock.get('remote_locks') or lock.get('registries')
          or lock.get('mirrors') or any(p['source'] != '@local' for p in entries(lock))):
        raise Conflict('个人工坊不允许远程来源')


def _offline_plan(kind, data):
    if (kind != 'profile' or data['action'] not in ('local', 'transfer', 'rollback', 'remove')
            or data.get('mirror') or data.get('mirror_url') or data.get('remote_locks')
            or data.get('workspace_revision')):
        raise Conflict('不支持此个人工坊计划')
    _offline(data['lock'])


class Manager:
    def __init__(self, db):
        self._db = db
        self._user = scope()

    @property
    def db(self):
        if scope() is not self._user:
            raise PermissionError('工坊请求身份已变化')
        return self._db

    def lock(self, key):
        record = self.db.execute('SELECT data FROM locks WHERE id=?', (key,)).fetchone()
        if not record or digest(record[0].encode()) != key:
            raise Conflict('本地组合锁不存在或已损坏')
        lock = json.loads(record[0])
        check_format(lock)
        if scope() is not None:
            _offline(lock)
        return lock

    def change_source(self, name, expected_url, url):
        standalone()
        if name in Registry.environment():
            raise Conflict('环境变量配置的上游只读')
        if url is not None:
            url = Registry.base_url(url)
            if url.endswith('/v1'):
                raise ValueError('请填写站点基址，不要包含 /v1')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT url FROM registry_sources WHERE name=?', (name,)).fetchone()
            if (row[0] if row else None) != expected_url:
                raise Conflict('上游配置已变化，请刷新后重试')
            if url is None:
                self.db.execute('DELETE FROM registry_sources WHERE name=?', (name,))
            else:
                self.db.execute('''INSERT INTO registry_sources VALUES(?,?)
                                   ON CONFLICT(name) DO UPDATE SET url=excluded.url''', (name, url))
            return self.profiles()

    def profiles(self):
        personal = scope() is not None
        sources = [] if personal else [
            dict(name=k, url=v.url, managed=v.managed, authenticated=bool(v.token))
            for k, v in Registry.sources(self.db).items()]
        items = []
        for row in self.db.execute('SELECT * FROM profiles WHERE current_id IS NOT NULL ORDER BY name'):
            lock = self.lock(row['current_id'])
            items.append(dict(profile_id=row['name'], lock_id=row['current_id'], previous_lock_id=row['previous_id'],
                              source=lock['source'], roots=lock['roots'], overrides=lock.get('overrides', {}),
                              registries=lock.get('registries', {}),
                              peer_enabled=not personal and swarm.configured(), packages=self.display_packages(lock)))
        return {'sources': sources, 'items': items}

    def display_packages(self, lock):
        origins = {p['sha256']: p for remote in lock.get('remote_locks', []) for p in entries(remote)}
        result = []
        for p in entries(lock):
            source = origins.get(p['sha256'], p)
            info = trust.security(self.db, source)
            result.append(dict(p, security=info, release_digest=source.get('release_digest')))
        return result

    def repair(self, profile_id, lock_id):
        standalone()
        lock = self.current_lock(profile_id, lock_id)
        if lock['source'] == '@local' or not swarm.configured():
            raise Conflict('仅可从显式配置的节点修复已安装的远程组合')
        staged, manifests = {}, {}
        for entry in entries(lock):
            package = Release.model_validate(entry)
            raw = self.blob(package.sha256)
            if raw is None:
                raw = swarm.fetch(entry)
                staged[package.sha256] = raw
            manifests[package.id] = decode(package, raw)
        with setting.use_manifests(manifests):
            pass
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.current_lock(profile_id, lock_id)
            trust.enforce(self.db, lock)
            self.db.executemany('INSERT OR REPLACE INTO blobs VALUES(?,?)', staged.items())
        return dict(status='repaired', lock_id=lock_id, restored=len(staged))

    def profile(self, name):
        row = self.db.execute('SELECT * FROM profiles WHERE name=?', (name,)).fetchone()
        return row or {'current_id': None, 'previous_id': None, 'revision': 0}

    def blob(self, sha):
        row = self.db.execute('SELECT raw FROM blobs WHERE sha=?', (sha,)).fetchone()
        return row[0] if row and digest(row[0]) == sha else None

    def current_lock(self, profile_id, lock_id):
        current = self.profile(profile_id)['current_id']
        if not current and scope() is not None:
            raise FileNotFoundError('组合不存在')
        if not lock_id or current != lock_id:
            raise Conflict('组合版本已变化，请重新选择组合')
        return self.lock(lock_id)

    def export(self, profile_id, lock_id):
        return share(self.current_lock(profile_id, lock_id)).model_dump()

    def preview_import(self, profile_id, document):
        shared = SharedLock.model_validate(document, extra='forbid')
        return self.plan('install', profile_id, shared.source, shared.roots, shared.overrides, shared=shared)

    def updates(self, profile_id, lock_id):
        lock = self.current_lock(profile_id, lock_id)
        remotes = reconnect(lock)
        items, roots = [], []
        for root in lock['roots']:
            alias, coordinate = split_root(root, lock['source'])
            version = remotes[alias].latest(coordinate)
            latest = root.rsplit('@', 1)[0] + '@' + version
            if latest != root:
                items.append(dict(current=root, latest=latest))
            roots.append(latest)
        return dict(items=items, roots=roots)

    def manifests(self, profile_id, lock_id):
        if scope() is None:
            return self._manifests(profile_id, lock_id)
        try:
            if self.db.in_transaction:
                return self._manifests(profile_id, lock_id)
            with self.db:
                self.db.execute('BEGIN')
                return self._manifests(profile_id, lock_id)
        except Conflict:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise Conflict('组合锁或原文已损坏') from exc

    def _manifests(self, profile_id, lock_id):
        lock = self.current_lock(profile_id, lock_id)
        manifests = {}
        for entry in entries(lock):
            package = Release.model_validate(entry)
            raw = self.blob(package.sha256)
            if raw is None:
                raise Conflict(f'{package.coordinate} 本地缓存缺失或损坏，请重新安装')
            manifests[package.id] = decode(package, raw)
        if scope() is not None:
            trust.enforce(self.db, lock, remember=False)
            packages = {p['id']: p for p in entries(lock)}
            for entry in packages.values():
                for name, pin in entry['requires'].items():
                    dep = packages[name]
                    if (pin['sha256'] != dep['sha256'] or pin['version'] != dep['version']
                            or manifests[entry['id']]['dependency_ids'][name] != dep['package_id']):
                        raise Conflict('组合锁依赖不一致')
        return local.restore(lock, manifests) if lock['source'] == '@local' else manifests

    def remember(self, kind, data):
        now, key = int(time.time()), str(uuid4())
        user = scope()
        if user is not None:
            _offline_plan(kind, data)
        encoded = serialize(data)
        with writing(self.db, len(encoded.encode())):
            self.db.execute('DELETE FROM plans WHERE result IS NULL AND created < ?', (now - 1800,))
            if user is None:
                self.db.execute('INSERT INTO plans VALUES(?,?,?,?,NULL)', (key, now, kind, encoded))
            else:
                self.db.execute('INSERT INTO plans VALUES(?,?,?,?,NULL,?)',
                                (key, now, kind, encoded, plan_scope(user)))
        return key

    def operation(self, key):
        row = self.db.execute('SELECT * FROM plans WHERE id=?', (key,)).fetchone()
        user = scope()
        if not row or (user is not None and row['owner'] != plan_scope(user)):
            raise FileNotFoundError('计划不存在或已经过期')
        if not row['result'] and row['created'] < time.time() - 1800:
            raise Conflict('预览已过期，请重新预览')
        return row

    def plan(self, action, profile_id, source=None, roots=(), overrides=None, *, shared=None):
        if scope() is not None and (action not in ('rollback', 'remove') or source or roots or overrides or shared):
            raise PermissionError('个人工坊不支持远程安装')
        current = self.profile(profile_id)
        if scope() is not None and not current['current_id']:
            raise FileNotFoundError('组合不存在')
        if action == 'install':
            previous = self.lock(current['current_id']) if current['current_id'] else None
            lock = resolve(source, roots, overrides or {}, previous, shared)
        elif action == 'rollback' and current['previous_id']:
            lock = self.lock(current['previous_id'])
        elif action == 'remove' and current['current_id']:
            lock = self.lock(current['current_id'])
        else:
            raise ValueError('没有可操作的组合或历史版本')
        packages = [dict(p, cached=self.blob(p['sha256']) is not None) for p in self.display_packages(lock)]
        data = dict(profile_id=profile_id, revision=current['revision'], action=action, lock=lock)
        sites = {} if lock['source'] in ('@local', '@peer') else registries(lock)
        return dict(plan_id=self.remember('profile', data), profile_id=profile_id, action=action,
                    source=lock['source'], roots=lock['roots'], packages=packages, overrides=lock.get('overrides', {}),
                    registry=sites.get(lock['source']), registries=sites)

    def prune(self):
        self.db.execute('''DELETE FROM locks WHERE id NOT IN (
            SELECT current_id FROM profiles WHERE current_id IS NOT NULL UNION
            SELECT previous_id FROM profiles WHERE previous_id IS NOT NULL)''')
        self.db.execute('''DELETE FROM blobs WHERE sha NOT IN (
            SELECT json_extract(p.value, '$.sha256') FROM locks, json_each(locks.data, '$.packages') p)''')

    def apply(self, key, snapshot=None):
        row = self.operation(key)
        if row['kind'] != 'profile':
            raise ValueError('计划类型不符')
        if row['result']:
            return json.loads(row['result'])
        original = row['data']
        data = json.loads(original)
        personal = scope() is not None
        if personal:
            _offline_plan(row['kind'], data)
        lock, name, action = data['lock'], data['profile_id'], data['action']
        new_id = None
        staged = {}
        if action != 'remove':
            if data.get('workspace_revision') and (not snapshot or snapshot()[1] != data['workspace_revision']):
                raise Conflict('本地资源库已变化，请重新预览')
            remotes = reconnect(lock) if action == 'install' else {}
            if action == 'local' and data.get('remote_locks'):
                from .imports import recheck
                recheck(data)
            if action == 'install':
                for entry in lock.get('mirrors', []):
                    mirror = Release.model_validate(entry)
                    if remotes[entry['source']].release(mirror.coordinate) != mirror:
                        raise Conflict('镜像版本信息已变化，请重新预览')
            manifests = {}
            for entry in entries(lock):
                remote = remotes[entry['source']] if action == 'install' else None
                package = Release.model_validate(entry)
                if remote and remote.release(package.coordinate) != package:
                    raise Conflict('远程版本信息已变化，请重新预览')
                raw = self.blob(package.sha256)
                if raw is None and action == 'local':
                    raw = data['sources'][package.sha256].encode()
                if raw is None and action == 'transfer' and not personal:
                    raw = transfer.fetch(data, entry)
                if raw is None:
                    if not remote:
                        raise Conflict('历史组合原文已损坏')
                    raw = remote.request(package.path + '/manifest', binary=True)
                manifests[package.id] = decode(package, raw)
                # Another profile can drop its last reference before our transaction starts.
                staged[package.sha256] = raw
            if lock['source'] == '@local':
                manifests = local.restore(lock, manifests)
            with setting.use_manifests(manifests):
                pass  # Activation validates all stories and their opening dependencies.
            encoded = serialize(lock)
            new_id = digest(encoded.encode())
        with writing(self.db, len(original.encode()) + sum(map(len, staged.values()))):
            row = self.operation(key)
            if row['result']:
                return json.loads(row['result'])
            if personal and row['data'] != original:
                raise Conflict('组合计划已变化')
            current = self.profile(name)
            if current['revision'] != data['revision']:
                raise Conflict('组合已被修改，请重新预览')
            previous = current['current_id'] if new_id else None
            if new_id and previous == new_id:
                previous = current['previous_id']
            if new_id:
                trust.enforce(self.db, lock)
                self.db.executemany('''INSERT INTO blobs VALUES (?,?) ON CONFLICT(sha)
                    DO UPDATE SET raw=excluded.raw WHERE raw != excluded.raw''', staged.items())
                self.db.execute('INSERT OR IGNORE INTO locks VALUES (?,?)', (new_id, encoded))
            self.db.execute('INSERT OR REPLACE INTO profiles VALUES (?,?,?,?)',
                            (name, new_id, previous, current['revision'] + 1))
            self.prune()
            return self.finish(key, dict(status='applied', profile_id=name, action=action, lock_id=new_id))

    def finish(self, key, result):
        self.db.execute('UPDATE plans SET result=?, data=NULL WHERE id=? AND result IS NULL', (serialize(result), key))
        return json.loads(self.operation(key)['result'])

    def preview_publish(self, sources, revision, *, source, namespace, id, license, rating, description, bindings):
        standalone()
        if id not in sources:
            raise FileNotFoundError('本地包不存在')
        raw = sources[id]
        if len(raw.encode()) > MAX_BYTES:
            raise ValueError('单包不能超过 2 MiB')
        manifest = resource_catalog.parse_manifest(raw)
        requires = manifest.get('requires', {})
        if manifest['id'] != id or bindings.keys() - requires.keys():
            raise ValueError('包名或依赖绑定与清单不一致')
        remote = registry(source)
        identity = remote.identity()
        deps, pins = {}, {}
        for dep, version in requires.items():
            author = bindings.get(dep, namespace)
            release = remote.release(f'{author}/{dep}@{version}')
            if release.package_id != manifest['dependency_ids'][dep]:
                raise Conflict(f'本地依赖 {dep} 与站点的包身份不一致')
            if dep not in sources or digest(sources[dep].encode()) != release.sha256:
                raise Conflict(f'本地依赖 {dep} 与已发布版本不一致')
            deps[dep] = dict(namespace=author, version=version, sha256=release.sha256)
            pins[dep] = release.release_digest
        doc = publication(manifest, raw, license, pins)
        fields = dict(namespace=namespace, license=license, description=description, rating=rating, requires=deps)
        key = self.remember('publish', dict(source=source, registry=identity, revision=revision, id=id, fields=fields,
                                            release=doc))
        return dict(plan_id=key, id=id, source=source, registry=identity, raw=raw, version=manifest['version'],
                    release=doc, **fields)

    def bundle_packages(self, remote, profile_id, lock_id, id):
        lock = self.current_lock(profile_id, lock_id)
        sites = registries(lock)
        packages = {p['id']: Release.model_validate(p) for p in entries(lock)}
        if id in packages:
            raise Conflict('整合包 ID 不能与锁内包同名')
        if len(packages) >= MAX_PACKAGES:
            raise ValueError('包含整合包在内不能超过 64 个包')
        origins = [sites[p['source']] for p in entries(lock)]
        if any(site['url'] != remote.url for site in origins):
            raise Conflict('整合包只能包含目标站点的包，跨源组合请导出分享锁')
        identity = remote.identity()
        if any(site != identity for site in origins):
            raise Conflict('目标站点身份与组合锁不符')
        for package in packages.values():
            if remote.release(package.coordinate) != package:
                raise Conflict(f'{package.coordinate} 与组合锁不一致')
        if self.profile(profile_id)['current_id'] != lock_id:
            raise Conflict('复核期间组合版本已变化，请重新预览')
        deps = {}
        for root in lock['roots']:
            _, coordinate = split_root(root, lock['source'])
            _, name, _ = coordinate_parts(coordinate)
            deps[name] = packages[name].model_dump(include={'namespace', 'version', 'sha256'})
        return identity, deps, sum(p.size for p in packages.values())

    def preview_bundle(self, *, source, profile_id, lock_id, namespace, id, version, license, rating, description):
        standalone()
        identity, deps, size = self.bundle_packages(registry(source), profile_id, lock_id, id)
        requires = {name: dep['version'] for name, dep in deps.items()}
        packages = {p['id']: p['package_id'] for p in entries(self.current_lock(profile_id, lock_id))}
        # Like player drafts, a local bundle retains its identity across versions and mirrors.
        self.db.execute('INSERT INTO bundles VALUES (?,?) ON CONFLICT(name) DO NOTHING', (id, str(uuid4())))
        uid = self.db.execute('SELECT package_id FROM bundles WHERE name=?', (id,)).fetchone()[0]
        raw = serialize(dict(format=resource_catalog.FORMAT, package_id=uid, id=id, version=version,
                             requires=requires, dependency_ids={k: packages[k] for k in requires}, resources=[]))
        manifest = resource_catalog.parse_manifest(raw)
        pins = {p['id']: p['release_digest'] for p in entries(self.current_lock(profile_id, lock_id)) if p['id'] in deps}
        doc = publication(manifest, raw, license, pins)
        if size + len(raw.encode()) > 16 * 1024 * 1024:
            raise ValueError('包含整合包在内不能超过 16 MiB')
        fields = dict(kind='bundle', namespace=namespace, license=license, description=description,
                      rating=rating, requires=deps)
        key = self.remember('publish', dict(source=source, registry=identity, profile_id=profile_id,
                                            lock_id=lock_id, id=id, raw=raw, fields=fields, release=doc))
        return dict(plan_id=key, id=id, source=source, registry=identity, raw=raw, version=version, release=doc, **fields)

    def attach(self, key, attestations):
        standalone()
        row = self.operation(key)
        if row['kind'] != 'publish' or row['result']:
            raise Conflict('只能向未发布的预览附加签名')
        data = json.loads(row['data'])
        info = trust.security(self.db, dict(data['release'], attestations=attestations))
        data['fields']['attestations'] = attestations
        return dict(plan_id=self.remember('publish', data), security=info)

    def publish(self, key, snapshot):
        standalone()
        row = self.operation(key)
        if row['kind'] != 'publish':
            raise ValueError('计划类型不符')
        if row['result']:
            return json.loads(row['result'])
        data = json.loads(row['data'])
        remote = registry(data['source'])
        if remote.url != data['registry']['url']:
            raise Conflict('目标站点地址已变化，请重新预览')
        if data['fields'].get('kind') == 'bundle':
            identity, deps, _ = self.bundle_packages(remote, data['profile_id'], data['lock_id'], data['id'])
            if identity != data['registry'] or deps != data['fields']['requires']:
                raise Conflict('整合包依赖或目标站点已变化，请重新预览')
            raw = data['raw']
        else:
            sources, revision = snapshot()
            if revision != data['revision'] or remote.identity() != data['registry']:
                raise Conflict('本地资源或目标站点已变化，请重新预览')
            raw = sources[data['id']]
        for dep, pin in data['fields']['requires'].items():
            current = remote.release(f"{pin['namespace']}/{dep}@{pin['version']}")
            if current.sha256 != pin['sha256'] or current.release_digest != data['release']['requires'][dep]:
                raise Conflict('发布依赖已变化，请重新预览')
        result = remote.request('/submissions', dict(request_id=key, raw=raw, **data['fields']))
        return self.finish(key, result)
