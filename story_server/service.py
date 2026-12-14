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


engine_lock = RLock()


class QueryParser(argparse.ArgumentParser):
    """Invalid HTTP input must never print help or exit the server."""

    def __init__(self, **kwargs):
        kwargs.update(add_help=False, allow_abbrev=False)
        super().__init__(**kwargs)

    def error(self, message):
        raise ValueError(message)


parser = story.command_parser(QueryParser)
QUERIES = ('scene', 'map', 'cast', 'show', 'panel', 'player', 'graph', 'types', 'history', 'branches', 'tree', 'diff')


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
                return render(db, path, args, branch)

    def submit(self, save, branch, args, request_id, digest):
        with archive.locked(story.SLOTS):
            path = self._path(save)
            with story.database(path, 'rw') as db, db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('''CREATE TABLE IF NOT EXISTS turn_receipts (
                    request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL)''')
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
                db.execute('INSERT INTO turn_receipts VALUES (?,?,?)',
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

    def query(self, save, branch, command, args, draft):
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
        return self._read(save, branch, parsed)

    def commit(self, save, branch, version, turn, request_id, regenerate):
        raw = json.dumps([save, branch, version, turn, regenerate], sort_keys=True, allow_nan=False)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        args = argparse.Namespace(command='commit', version=version, turn=turn, regenerate=regenerate)
        with engine_lock:
            bridge.refresh_engine_caches()
            return self.repository.submit(save, branch, args, request_id, digest)
