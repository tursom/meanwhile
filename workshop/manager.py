"""Exact-version resolution and transactional local profiles. No server dependencies."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

import resource_catalog
import setting

from .locks import (Conflict, SharedLock, digest, entries, reconnect, registries, registry,
                    resolve, serialize, share, split_root)
from .remote import MAX_BYTES, MAX_PACKAGES, Registry, Release, coordinate_parts


def decode(package, raw):
    if len(raw) != package.size or digest(raw) != package.sha256:
        raise Conflict(f'{package.coordinate} 原文摘要或大小不符')
    manifest = resource_catalog.parse_manifest(raw.decode('utf-8'))
    if (manifest['id'] != package.id or manifest['version'] != package.version
            or manifest.get('requires', {}) != {k: v.version for k, v in package.requires.items()}
            or digest(serialize(manifest).encode()) != package.digest):
        raise Conflict(f'{package.coordinate} 清单与锁定信息不符')
    return manifest


@contextmanager
def database():
    home = Path(os.getenv('STORY_WORKSHOP_HOME') or Path.home() / '.local/share/meanwhile/workshop')
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(home / 'index.sqlite', timeout=10, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.executescript('''
            CREATE TABLE IF NOT EXISTS blobs (sha TEXT PRIMARY KEY, raw BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS locks (id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS profiles (name TEXT PRIMARY KEY, current_id TEXT, previous_id TEXT,
                                                 revision INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS plans (id TEXT PRIMARY KEY, created INTEGER NOT NULL, kind TEXT NOT NULL,
                                              data TEXT, result TEXT);
        ''')
        yield Manager(db)
    finally:
        db.close()


class Manager:
    def __init__(self, db):
        self.db = db

    def lock(self, key):
        record = self.db.execute('SELECT data FROM locks WHERE id=?', (key,)).fetchone()
        if not record or digest(record[0].encode()) != key:
            raise Conflict('本地组合锁不存在或已损坏')
        return json.loads(record[0])

    def profiles(self):
        sources = [{'name': k, 'url': v.url} for k, v in Registry.sources().items()]
        items = []
        for row in self.db.execute('SELECT * FROM profiles WHERE current_id IS NOT NULL ORDER BY name'):
            lock = self.lock(row['current_id'])
            items.append(dict(profile_id=row['name'], lock_id=row['current_id'], previous_lock_id=row['previous_id'],
                              source=lock['source'], roots=lock['roots'], overrides=lock.get('overrides', {}),
                              packages=list(entries(lock))))
        return {'sources': sources, 'items': items}

    def profile(self, name):
        row = self.db.execute('SELECT * FROM profiles WHERE name=?', (name,)).fetchone()
        return row or {'current_id': None, 'previous_id': None, 'revision': 0}

    def blob(self, sha):
        row = self.db.execute('SELECT raw FROM blobs WHERE sha=?', (sha,)).fetchone()
        return row[0] if row and digest(row[0]) == sha else None

    def current_lock(self, profile_id, lock_id):
        if not lock_id or self.profile(profile_id)['current_id'] != lock_id:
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
        manifests = {}
        for entry in self.current_lock(profile_id, lock_id)['packages']:
            package = Release.model_validate(entry)
            raw = self.blob(package.sha256)
            if raw is None:
                raise Conflict(f'{package.coordinate} 本地缓存缺失或损坏，请重新安装')
            manifests[package.id] = decode(package, raw)
        return manifests

    def remember(self, kind, data):
        now, key = int(time.time()), str(uuid4())
        self.db.execute('DELETE FROM plans WHERE result IS NULL AND created < ?', (now - 1800,))
        self.db.execute('INSERT INTO plans VALUES(?,?,?,?,NULL)', (key, now, kind, serialize(data)))
        return key

    def operation(self, key):
        row = self.db.execute('SELECT * FROM plans WHERE id=?', (key,)).fetchone()
        if not row:
            raise FileNotFoundError('计划不存在或已经过期')
        if not row['result'] and row['created'] < time.time() - 1800:
            raise Conflict('预览已过期，请重新预览')
        return row

    def plan(self, action, profile_id, source=None, roots=(), overrides=None, *, shared=None):
        current = self.profile(profile_id)
        if action == 'install':
            previous = self.lock(current['current_id']) if current['current_id'] else None
            lock = resolve(source, roots, overrides or {}, previous, shared)
        elif action == 'rollback' and current['previous_id']:
            lock = self.lock(current['previous_id'])
        elif action == 'remove' and current['current_id']:
            lock = self.lock(current['current_id'])
        else:
            raise ValueError('没有可操作的组合或历史版本')
        packages = [dict(p, cached=self.blob(p['sha256']) is not None) for p in entries(lock)]
        data = dict(profile_id=profile_id, revision=current['revision'], action=action, lock=lock)
        return dict(plan_id=self.remember('profile', data), profile_id=profile_id, action=action,
                    source=lock['source'], roots=lock['roots'], packages=packages, overrides=lock.get('overrides', {}),
                    registry=registries(lock)[lock['source']], registries=registries(lock))

    def prune(self):
        self.db.execute('''DELETE FROM locks WHERE id NOT IN (
            SELECT current_id FROM profiles WHERE current_id IS NOT NULL UNION
            SELECT previous_id FROM profiles WHERE previous_id IS NOT NULL)''')
        self.db.execute('''DELETE FROM blobs WHERE sha NOT IN (
            SELECT json_extract(p.value, '$.sha256') FROM locks, json_each(locks.data, '$.packages') p)''')

    def apply(self, key):
        row = self.operation(key)
        if row['kind'] != 'profile':
            raise ValueError('计划类型不符')
        if row['result']:
            return json.loads(row['result'])
        data = json.loads(row['data'])
        lock, name, action = data['lock'], data['profile_id'], data['action']
        new_id = None
        staged = {}
        if action != 'remove':
            remotes = reconnect(lock) if action == 'install' else {}
            manifests = {}
            for entry in entries(lock):
                remote = remotes[entry['source']] if action == 'install' else None
                package = Release.model_validate(entry)
                if remote and remote.release(package.coordinate) != package:
                    raise Conflict('远程版本信息已变化，请重新预览')
                raw = self.blob(package.sha256)
                if raw is None:
                    if not remote:
                        raise Conflict('历史组合原文已损坏')
                    raw = remote.request(package.path + '/manifest', binary=True)
                manifests[package.id] = decode(package, raw)
                # Another profile can drop its last reference before our transaction starts.
                staged[package.sha256] = raw
            with setting.use_manifests(manifests):
                pass  # Activation validates all stories and their opening dependencies.
            encoded = serialize(lock)
            new_id = digest(encoded.encode())
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.operation(key)
            if row['result']:
                return json.loads(row['result'])
            current = self.profile(name)
            if current['revision'] != data['revision']:
                raise Conflict('组合已被修改，请重新预览')
            previous = current['current_id'] if new_id else None
            if new_id and previous == new_id:
                previous = current['previous_id']
            if new_id:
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
        deps = {}
        for dep, version in requires.items():
            author = bindings.get(dep, namespace)
            release = remote.release(f'{author}/{dep}@{version}')
            if dep not in sources or digest(sources[dep].encode()) != release.sha256:
                raise Conflict(f'本地依赖 {dep} 与已发布版本不一致')
            deps[dep] = dict(namespace=author, version=version, sha256=release.sha256)
        fields = dict(namespace=namespace, license=license, description=description, rating=rating, requires=deps)
        key = self.remember('publish', dict(source=source, registry=identity, revision=revision, id=id, fields=fields))
        return dict(plan_id=key, id=id, source=source, registry=identity, raw=raw, version=manifest['version'], **fields)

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
        identity, deps, size = self.bundle_packages(registry(source), profile_id, lock_id, id)
        requires = {name: dep['version'] for name, dep in deps.items()}
        raw = serialize(dict(id=id, version=version, requires=requires, resources=[]))
        resource_catalog.parse_manifest(raw)
        if size + len(raw.encode()) > 16 * 1024 * 1024:
            raise ValueError('包含整合包在内不能超过 16 MiB')
        fields = dict(kind='bundle', namespace=namespace, license=license, description=description,
                      rating=rating, requires=deps)
        key = self.remember('publish', dict(source=source, registry=identity, profile_id=profile_id,
                                            lock_id=lock_id, id=id, raw=raw, fields=fields))
        return dict(plan_id=key, id=id, source=source, registry=identity, raw=raw, version=version, **fields)

    def publish(self, key, snapshot):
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
        result = remote.request('/submissions', dict(request_id=key, raw=raw, **data['fields']))
        return self.finish(key, result)
