"""Exact-version resolution and transactional local profiles. No server dependencies."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

import resource_catalog
import setting

from .remote import MAX_BYTES, MAX_PACKAGES, Registry, Release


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


def resolve(remote, roots):
    packages, paths, visiting = {}, {}, set()
    total = 0

    def visit(coordinate, via=(), expected=None):
        nonlocal total
        path = (*via, coordinate)
        if coordinate in visiting:
            raise ValueError('循环依赖：' + ' → '.join(path))
        # Only known coordinates can take this shortcut. New ones are validated before I/O.
        if coordinate in packages:
            package = packages[coordinate]
        else:
            if len(packages) >= MAX_PACKAGES:
                raise ValueError('组合不能超过 64 个包')
            package = remote.release(coordinate)
            if package.id in paths:
                raise Conflict('同名包冲突：' + ' → '.join(paths[package.id]) + '；' + ' → '.join(path))
            paths[package.id] = path
            total += package.size
            if total > 16 * 1024 * 1024:
                raise ValueError('组合不能超过 16 MiB')
            packages[coordinate] = package
            visiting.add(coordinate)
            for name, dep in sorted(package.requires.items()):
                visit(f'{dep.namespace}/{name}@{dep.version}', path, dep.sha256)
            visiting.remove(coordinate)
        if expected and package.sha256 != expected:
            raise Conflict('依赖摘要不符：' + ' → '.join(path))

    for root in roots:
        visit(root)
    return [p.model_dump() for p in sorted(packages.values(), key=lambda p: p.id)]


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
                              source=lock['source'], roots=lock['roots'], packages=lock['packages']))
        return {'sources': sources, 'items': items}

    def profile(self, name):
        row = self.db.execute('SELECT * FROM profiles WHERE name=?', (name,)).fetchone()
        return row or {'current_id': None, 'previous_id': None, 'revision': 0}

    def blob(self, sha):
        row = self.db.execute('SELECT raw FROM blobs WHERE sha=?', (sha,)).fetchone()
        return row[0] if row and digest(row[0]) == sha else None

    def manifests(self, profile_id, lock_id):
        if not lock_id or self.profile(profile_id)['current_id'] != lock_id:
            raise Conflict('组合版本已变化，请重新选择组合')
        manifests = {}
        for entry in self.lock(lock_id)['packages']:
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

    def plan(self, action, profile_id, source=None, roots=()):
        current = self.profile(profile_id)
        if action == 'install':
            if not roots or len(set(roots)) != len(roots):
                raise ValueError('请选择不重复的根包')
            remote = registry(source)
            identity = remote.identity()
            if current['current_id'] and self.lock(current['current_id'])['registry'] != identity:
                raise Conflict('组合已绑定其他站点，请另建组合')
            lock = dict(format=1, source=source, registry=identity, roots=sorted(roots),
                        packages=resolve(remote, sorted(roots)))
        elif action == 'rollback' and current['previous_id']:
            lock = self.lock(current['previous_id'])
        elif action == 'remove' and current['current_id']:
            lock = self.lock(current['current_id'])
        else:
            raise ValueError('没有可操作的组合或历史版本')
        packages = [dict(p, cached=self.blob(p['sha256']) is not None) for p in lock['packages']]
        data = dict(profile_id=profile_id, revision=current['revision'], action=action, lock=lock)
        return dict(plan_id=self.remember('profile', data), profile_id=profile_id, action=action,
                    source=lock['source'], roots=lock['roots'], packages=packages, registry=lock['registry'])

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
            remote = registry(lock['source']) if action == 'install' else None
            if remote and remote.identity() != lock['registry']:
                raise Conflict('资源源已变化，请重新预览')
            manifests = {}
            for entry in lock['packages']:
                package = Release.model_validate(entry)
                if remote and remote.release(package.coordinate) != package:
                    raise Conflict('远程版本信息已变化，请重新预览')
                raw = self.blob(package.sha256)
                if raw is None:
                    if not remote:
                        raise Conflict('历史组合原文已损坏')
                    raw = remote.request(package.path + '/manifest', binary=True)
                    staged[package.sha256] = raw
                manifests[package.id] = decode(package, raw)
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
                self.db.executemany('INSERT OR REPLACE INTO blobs VALUES (?,?)', staged.items())
                self.db.execute('INSERT OR IGNORE INTO locks VALUES (?,?)', (new_id, encoded))
            self.db.execute('INSERT OR REPLACE INTO profiles VALUES (?,?,?,?)',
                            (name, new_id, previous, current['revision'] + 1))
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

    def publish(self, key, sources, revision):
        row = self.operation(key)
        if row['kind'] != 'publish':
            raise ValueError('计划类型不符')
        if row['result']:
            return json.loads(row['result'])
        data = json.loads(row['data'])
        remote = registry(data['source'])
        if revision != data['revision'] or remote.identity() != data['registry']:
            raise Conflict('本地资源或目标站点已变化，请重新预览')
        result = remote.request('/submissions', dict(request_id=key, raw=sources[data['id']], **data['fields']))
        return self.finish(key, result)
