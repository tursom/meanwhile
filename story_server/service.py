"""Transport-independent gameplay on pinned snapshots and staged writes."""

import argparse
from contextlib import contextmanager, ExitStack
from functools import partial
import hashlib
import io
import json
from threading import RLock
from typing import Protocol

import archive
import engine_bridge as bridge
import story
from native_db import WorkspaceConflict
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


@contextmanager
def workspace(save, *, write=False):
    """Pin the slot under the directory lock, then compute without it.

    Successful exit commits and closes the DB before publishing a cold file.
    Exceptions unwind both contexts with the error, discarding all staged data.
    """
    path = story.slot(save)
    with ExitStack() as stack:
        with archive.locked(path.parent):
            source = archive.stored(path)
            if source is None:
                raise FileNotFoundError('存档不存在')
            identity = archive._stamp(source)[:2]
            db = stack.enter_context(story.database(path, 'rw' if write else 'ro'))
            stack.enter_context(db)
            db.begin(write=write, public_receipt=write, optimistic=True)
        yield db, path
        if write:
            with archive.locked(path.parent):
                if archive.stored(path) != source or archive._stamp(source)[:2] != identity:
                    raise story.VersionConflict('存档文件已替换，请重新读取')
                stack.close()


class SQLiteRepository:

    def read(self, save, branch, args):
        with workspace(save) as (db, path):
            if args.command in ('studio', 'studio_graph'):
                return studio.read(db, path, branch, args, QUERIES)
            if args.command == 'receipt':
                story.tree.position(db, branch)
                result = db.receipt(args.request_id)
                if result is None:
                    return {'found': False}
                return {'found': True, 'branch': result['branch'], 'node': result['node']}
            return render(db, path, args, branch)

    def submit(self, save, branch, args, request_id, digest):
        # Only ordinary, deterministic commands are repeatable. A concurrent
        # branch may take the proposed node ID. Re-plan against the new ID only
        # if the original branch, revision and save still match. Never retry I/O.
        baseline = None
        for attempt in range(3):
            try:
                with workspace(save, write=True) as (db, path):
                    info = db.info()
                    position = info['save_id'], info['branches'].get(branch)
                    if baseline and baseline[0] != position[0]:
                        raise story.VersionConflict('存档已替换，请重新读取')
                    previous = db.receipt(request_id, digest)
                    if previous is not None:
                        return previous, True
                    if baseline and baseline != position:
                        raise story.VersionConflict('分支已变化，请重新读取')
                    baseline = position
                    result = render(db, path, args, branch)
                    db.store_receipt(request_id, digest, result)
                    return result, False
            except WorkspaceConflict:
                if attempt == 2:
                    raise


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
