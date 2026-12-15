"""Transport-independent gameplay operations and local single-writer adapter."""

import argparse
from functools import partial
import hashlib
import io
import json
import sqlite3
from threading import RLock
from typing import Protocol

import archive
import engine_bridge as bridge
import story
from . import studio


engine_lock = RLock()


class QueryParser(argparse.ArgumentParser):
    """Invalid HTTP input must never print help or exit the server."""

    def __init__(self, **kwargs):
        kwargs.update(add_help=False, allow_abbrev=False)
        super().__init__(**kwargs)

    def error(self, message):
        raise ValueError(message)


parser = story.command_parser(QueryParser)
QUERIES = ('scene', 'map', 'cast', 'show', 'panel', 'player', 'graph', 'types', 'views', 'history', 'branches', 'tree', 'diff')


class GameRepository(Protocol):
    def read(self, save: str, branch: str, args: argparse.Namespace) -> dict: ...

    def submit(self, save: str, branch: str, args: argparse.Namespace,
               request_id: str, digest: str) -> tuple[dict, bool]: ...


def render(db, path, args, branch):
    output = io.StringIO()
    metadata = story.execute(db, path, args, branch=branch, emit=partial(print, file=output))
    return {**(metadata or {}), 'text': output.getvalue()}


class SQLiteRepository:
    @staticmethod
    def _path(save):
        path = story.slot(save)
        if archive.stored(path) is None:
            raise FileNotFoundError('存档不存在')
        return path

    def read(self, save, branch, args):
        with archive.locked(story.SLOTS):
            path = self._path(save)
            with story.database(path) as db, db:
                db.execute('BEGIN')
                if args.command in ('studio', 'studio_graph'):
                    return studio.read(db, path, branch, args, QUERIES)
                if args.command == 'receipt':
                    story.tree.position(db, branch)
                    row = db.execute('SELECT result FROM turn_receipts WHERE request_id=?', (args.request_id,)).fetchone()
                    if not row:
                        return {'found': False}
                    # IDs are unique within a save; regeneration receipts identify the NEW branch.
                    result = json.loads(row[0])
                    return {'found': True, 'branch': result['branch'], 'node': result['node']}
                return render(db, path, args, branch)

    def submit(self, save, branch, args, request_id, digest):
        with archive.locked(story.SLOTS):
            path = self._path(save)
            with story.database(path, 'rw') as db, db:
                db.execute('BEGIN IMMEDIATE')
                previous = db.execute('SELECT digest,result FROM turn_receipts WHERE request_id=?',
                                      (request_id,)).fetchone()
                if previous:
                    if previous[0] != digest:
                        raise story.VersionConflict('request_id 已用于不同请求')
                    return json.loads(previous[1]), True
                try:
                    result = render(db, path, args, branch)
                except sqlite3.IntegrityError as exc:
                    if 'branches.name' in str(exc):
                        raise story.VersionConflict('分支已存在') from exc
                    raise
                db.execute('INSERT INTO turn_receipts (request_id,digest,result) VALUES (?,?,?)',
                           (request_id, digest, json.dumps(result, ensure_ascii=False)))
                return result, False


class Gameplay:
    def __init__(self, repository: GameRepository):
        self.repository = repository

    def _read(self, save, branch, args):
        with engine_lock:
            bridge.refresh_engine_caches()
            return self.repository.read(save, branch, args)

    def context(self, save, branch, keywords, regenerate, mode=None, since=None):
        args = argparse.Namespace(command='context', keywords=keywords, regenerate=regenerate, mode=mode, since=since)
        return self._read(save, branch, args)

    def studio(self, save, branch, regenerate=False, *, draft=None, version=None):
        args = argparse.Namespace(command='studio', regenerate=regenerate, draft=draft, version=version)
        return self._read(save, branch, args)

    def studio_graph(self, save, branch, version, regenerate=False):
        args = argparse.Namespace(command='studio_graph', regenerate=regenerate, version=version)
        return self._read(save, branch, args)

    def receipt(self, save, branch, request_id):
        return self._read(save, branch, argparse.Namespace(command='receipt', request_id=request_id))

    def query(self, save, branch, command, args, draft, structured=False):
        if command not in QUERIES:
            raise ValueError('不支持的查询')
        parsed = parser.parse_args([command, *args])
        if parsed.command != command or getattr(parsed, 'name', None) is not None:
            raise ValueError('存档只允许由请求路径指定')
        if getattr(parsed, 'query', None) == 'preview':
            if draft is None:
                raise ValueError('预演需要 draft')
            parsed.draft = draft
        elif draft is not None:
            raise ValueError('只有预演接受 draft')
        result = self._read(save, branch, parsed)
        if structured:
            try:
                result['data'] = json.loads(result['text'])
            except json.JSONDecodeError:
                pass  # Human-readable commands such as history still return just text.
        return result

    def commit(self, save, branch, version, turn, request_id, regenerate):
        args = argparse.Namespace(command='commit', version=version, turn=turn, regenerate=regenerate)
        return self._submit(save, branch, args, request_id, [save, branch, version, turn, regenerate])

    def author_read(self, save, branch, *, draft=None, limit=20):
        args = argparse.Namespace(command='author', action='history' if draft is None else 'preview',
                                  draft=draft or {}, version=None, approval=None, limit=limit)
        return self._read(save, branch, args)

    def author_apply(self, save, branch, draft, version, approval, request_id):
        args = argparse.Namespace(command='author', action='apply', draft=draft,
                                  version=version, approval=approval, limit=20)
        # Author and ordinary turns share the receipt table, never the digest domain.
        return self._submit(save, branch, args, request_id, ['author.apply', save, branch, version, approval, draft])

    def _submit(self, save, branch, args, request_id, identity):
        raw = json.dumps(identity, sort_keys=True, allow_nan=False)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with engine_lock:
            bridge.refresh_engine_caches()
            return self.repository.submit(save, branch, args, request_id, digest)
