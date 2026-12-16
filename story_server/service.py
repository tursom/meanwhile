"""Transport-independent gameplay on pinned snapshots and staged writes."""

import argparse
from contextlib import contextmanager, ExitStack, nullcontext
from functools import partial
import hashlib
import io
import json
from threading import local, RLock
from weakref import WeakValueDictionary
from typing import Protocol

import archive
import engine_bridge as bridge
import story
import user_scope
from native_db import WorkspaceConflict
from . import studio


class _UserLocks:
    """Coordinate synchronous engine adapters without locking unrelated users."""

    def __init__(self):
        self._guard = RLock()
        self._locks = WeakValueDictionary()
        self._held = local()

    def __enter__(self):
        scope = user_scope.current()
        key = (scope.deployment_id, scope.user_id) if scope else None
        with self._guard:
            lock = self._locks.setdefault(key, RLock())
        lock.acquire()
        self._held.__dict__.setdefault('stack', []).append(lock)

    def __exit__(self, *exc):
        self._held.stack.pop().release()


engine_lock = _UserLocks()


def _manifests(args, revision=None):
    if (user_scope.current() and args.command == 'author' and args.draft
            and any(op.get('op') == 'install_types' for op in args.draft.get('operations', []))):
        from resource_library import scoped_manifests
        return scoped_manifests(revision)
    return nullcontext()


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
def workspace(save, *, write=False, validate=None):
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
            storage = user_scope.current()
            with storage.publication() if storage else nullcontext(), ExitStack() as resources:
                if validate:
                    validate(resources)
                with archive.locked(path.parent):
                    if archive.stored(path) != source or archive._stamp(source)[:2] != identity:
                        raise story.VersionConflict('存档文件已替换，请重新读取')
                    stack.close()


class SQLiteRepository:

    def read(self, save, branch, args):
        with workspace(save) as (db, path):
            if args.command == 'guide':
                from guidance.story import help_guide
                node = story.tree.position(db, branch)[1]
                view = story.tree.local_reader(db, node)
                state = view.window(context=True)
                version = story.view_version(path, db, node, state, view, branch=branch)
                guide = help_guide(state, args.topic)
                guide['target'] = dict(save=save, branch=branch, version=version)
                return dict(guide=guide, text=guide['decision'], save=save, branch=branch,
                            version=version, node=node, step=state['step'])
            if args.command in ('studio', 'studio_graph'):
                return studio.read(db, path, branch, args, QUERIES)
            if args.command == 'verify_turn':
                # Match the exact business request without re-running it, even after the head moves.
                result = db.receipt(args.request_id, args.digest)
                if (not result or result.get('_operation') != 'turns' or result.get('_source_branch') != branch
                        or result['branch'] != args.destination or result['save'] != save):
                    raise FileNotFoundError('没有匹配的回执，可能仍在处理。请停止并核对，不要重新提交。')
                return {k: result[k] for k in ('save', 'branch', 'version', 'node', 'step', 'rendered')}
            if args.command == 'receipt':
                story.tree.position(db, branch)
                result = db.receipt(args.request_id)
                if result is None or result.get('_source_branch', result['branch']) != branch:
                    return {'found': False}
                if result.get('_operation') == 'execution':
                    from .turn_execution import _result_guard
                    with _result_guard(db, result):
                        pass
                return {'found': True, 'branch': result['branch'], 'node': result['node']}
            with _manifests(args):
                return render(db, path, args, branch)

    def confirm(self, save, branch, args, request_id, digest):
        storage = user_scope.current()
        with workspace(save) as (db, path), _manifests(args):
            preview = render(db, path, args, branch)
            if args.version != preview['version'] or args.approval != preview['approval']:
                raise story.VersionConflict('创世预演已变化，请重新预演并确认')
            save_id = db.catalog(branch)['save_id']
        return storage.accounts.confirm(storage.principal, 'author.apply', save_id, branch,
                                        args.version, request_id, digest)

    def submit(self, save, branch, args, request_id, digest):
        # Only ordinary, deterministic commands are repeatable. A concurrent
        # branch may take the proposed node ID. Re-plan against the new ID only
        # if the original branch, revision and save still match. Never retry I/O.
        storage = user_scope.current()
        author = args.command == 'author'
        baseline = None
        for attempt in range(3):
            confirmation = None
            revision = None
            extra = 0

            def validate(resources):
                if revision is not None:
                    resources.enter_context(_manifests(args, revision))
                if storage and extra:
                    from .capacity import disk_check
                    disk_check(storage.root, extra)
                if confirmation:
                    confirmation()

            try:
                with workspace(save, write=True, validate=validate) as (db, path):
                    info = db.catalog(branch)
                    position = info['save_id'], info['branches'].get(branch)
                    if baseline and baseline[0] != position[0]:
                        raise story.VersionConflict('存档已替换，请重新读取')
                    previous = db.receipt(request_id, digest)
                    if previous is not None:
                        previous.pop('_source_branch', None)
                        previous.pop('_operation', None)
                        return previous, True
                    if baseline and baseline != position:
                        raise story.VersionConflict('分支已变化，请重新读取')
                    baseline = position
                    if storage and author and storage.principal.kind == 'session':
                        if not args.confirmation:
                            from fastapi import HTTPException
                            raise HTTPException(403, 'confirmation_required')
                        confirmation = partial(storage.accounts.check_confirmation, storage.principal,
                                               args.confirmation, 'author.apply', info['save_id'], branch,
                                               args.version, request_id, digest)
                        confirmation()
                    with _manifests(args) as revision:
                        result = render(db, path, args, branch)
                    operation = 'author.apply' if author else 'turns'
                    db.store_receipt(request_id, digest, dict(result, _source_branch=branch, _operation=operation))
                    extra = len(json.dumps(result, ensure_ascii=False).encode())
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

    def context(self, save, branch, keywords, regenerate, mode=None, since=None, *, guided=False):
        args = argparse.Namespace(command='context', keywords=keywords, regenerate=regenerate,
                                  mode=mode, since=since, guide=guided)
        result = self._read(save, branch, args)
        if guided and 'guide' in result:
            result['guide']['target'] = dict(save=save, branch=branch, version=result['version'],
                                             regenerate=regenerate)
            # Preserve the original text if also sending structured material could exceed the CLI limit.
            if len(result['text'].encode()) > 20 << 20:
                result.pop('guide')
                result.pop('material', None)
        return result

    def guide(self, save, branch, topic):
        return self._read(save, branch, argparse.Namespace(command='guide', topic=topic))

    def studio(self, save, branch, regenerate=False, *, draft=None, version=None):
        args = argparse.Namespace(command='studio', regenerate=regenerate, draft=draft, version=version)
        return self._read(save, branch, args)

    def studio_graph(self, save, branch, version, regenerate=False):
        args = argparse.Namespace(command='studio_graph', regenerate=regenerate, version=version)
        return self._read(save, branch, args)

    def receipt(self, save, branch, request_id):
        return self._read(save, branch, argparse.Namespace(command='receipt', request_id=request_id))

    def query(self, save, branch, command, args, draft, structured=False, *, guided=False):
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
        if structured or guided:
            try:
                result['data'] = json.loads(result['text'])
            except json.JSONDecodeError:
                pass  # Human-readable commands such as history still return just text.
        if guided:
            from guidance.story import preview_guide, query_guide
            target = dict(save=save, branch=branch)
            historical = any(getattr(parsed, k, None) is not None for k in ('node', 'step', 'tag'))
            if draft is not None and not historical and isinstance(result.get('data'), dict):
                report = result['data']
                guide = preview_guide(report, director=parsed.director, regenerate=parsed.regenerate)
                target.update(version=report['version'], regenerate=parsed.regenerate)
            else:
                guide = query_guide(command)
            result['guide'] = {**guide, 'target': target}
        return result

    def verify_turn(self, save, branch, version, turn, request_id, regenerate):
        digest = self._digest([save, branch, version, turn, regenerate])
        return self._read(save, branch, argparse.Namespace(command='verify_turn', request_id=request_id,
                                                           digest=digest, destination=regenerate or branch))

    def commit(self, save, branch, version, turn, request_id, regenerate):
        args = argparse.Namespace(command='commit', version=version, turn=turn, regenerate=regenerate)
        return self._submit(save, branch, args, request_id, [save, branch, version, turn, regenerate])

    def author_read(self, save, branch, *, draft=None, limit=20):
        args = argparse.Namespace(command='author', action='history' if draft is None else 'preview',
                                  draft=draft or {}, version=None, approval=None, limit=limit)
        return self._read(save, branch, args)

    def author_apply(self, save, branch, draft, version, approval, request_id, confirmation=None, *, confirm=False):
        args = argparse.Namespace(command='author', action='preview' if confirm else 'apply', draft=draft,
                                  version=version, approval=approval, limit=20, confirmation=confirmation)
        # Login and confirmation secrets never participate in the business digest.
        identity = ['author.apply', save, branch, version, approval, draft]
        if confirm:
            return self.repository.confirm(save, branch, args, request_id, self._digest(identity))
        return self._submit(save, branch, args, request_id, identity)

    @staticmethod
    def _digest(identity):
        raw = json.dumps(identity, sort_keys=True, allow_nan=False)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _submit(self, save, branch, args, request_id, identity):
        digest = self._digest(identity)
        with engine_lock:
            bridge.refresh_engine_caches()
        return self.repository.submit(save, branch, args, request_id, digest)
