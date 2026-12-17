"""Per-owner file adapter. Only the native store opens world databases."""
from contextlib import contextmanager
from functools import partial
import hmac
import json
from pathlib import Path
from secrets import token_bytes
import shutil
from tempfile import TemporaryDirectory
from threading import RLock
from typing import Annotated
from uuid import uuid4

import yaml
from pydantic import Field

from meanwhile.contracts import AuthorityToken, ErrorCode, ScopeGrant, StoreOptions
from meanwhile.contracts.protocol import DTO, Permission, U64

from .library import LibraryService, StudioService
from .native import NativeEngine
from .workspace import MeanwhileError, WorkspaceService, canonical, digest, management

Name = Annotated[str, Field(min_length=1, max_length=128)]


class BlueprintLoader(yaml.SafeLoader):
    # YAML 1.2 keeps the blueprint reaction key `on` a string.
    def resolve(self, kind, value, implicit):
        tag = super().resolve(kind, value, implicit)
        if tag == 'tag:yaml.org,2002:bool' and value.lower() not in ('true', 'false'):
            return 'tag:yaml.org,2002:str'
        return tag


def read_packs(root: Path) -> list[dict]:
    return [yaml.load(path.read_text(encoding='utf8'), Loader=BlueprintLoader)
            for path in sorted(root.glob('*/*/blueprint.yaml'))]


class Create(DTO):
    id: Name
    packs: list[Name]
    initial_nodes: dict[Name, list[Name]] = Field(default_factory=dict)
    revision: str | None = None


class Position(DTO):
    expected_rev: U64
    branch: Name = 'main'


class Delete(Position):
    confirm: bool
    delete_token: Name


class NamedPosition(Position):
    name: Name
    at: U64 | None = None


class RestorePosition(NamedPosition):
    archive: Name


def folder(root: Path, key: str) -> Path:
    # Display names (including non-ASCII names) are never filesystem paths.
    return root / digest(key).removeprefix('sha256:')


def publish(path: Path, data: bytes):
    temp = path.with_name('.' + uuid4().hex)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def usage(root: Path) -> int:
    return sum(p.stat().st_size for p in root.rglob('*') if p.is_file())


@contextmanager
def sqlite_limit(root: Path, lock, quota, key: str):
    # The owner writer lock excludes other commits. Also exclude opening a
    # cold workspace (which creates WAL/SHM files) during this measurement.
    with lock:
        path = folder(root / 'workspaces', key)
        database = {path / name for name in ('store', 'store-wal', 'store-shm')}
        other = sum(p.stat().st_size for p in root.rglob('*') if p not in database and p.is_file())
        yield max(0, quota() - other)


class DiskQuota:
    def __init__(self, root: Path, limit: int, check_epoch, file_lock):
        self.root, self.limit = root, limit
        self.check_auth_epoch, self.file_lock = check_epoch, file_lock

    @contextmanager
    def reserve_disk(self, user_id: str, bytes_needed: int, *, archive: bool = False):
        path = folder(self.root, user_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.file_lock(path / '.writer'):
            # A zero reservation is for reclamation. Keep the writer lock and
            # epoch check even when the owner is already above the limit.
            if bytes_needed and (bytes_needed < 0 or usage(path) + bytes_needed > self.limit
                                 or shutil.disk_usage(path).free < bytes_needed):
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'insufficient disk quota')
            yield


class LocalWorkspaces:
    """Lives as long as the host so native continuation handles survive requests."""
    def __init__(self, root: Path, engine: NativeEngine, defaults: list[dict], *, quota=None):
        self.root, self.engine, self.defaults = root, engine, defaults
        self.quota = quota
        self.lock = RLock()
        if quota is not None:
            self.engine.write_limit = partial(sqlite_limit, root, self.lock, quota)
        self.workspaces = WorkspaceService(engine)
        self.studio = StudioService(engine)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def library(self) -> LibraryService:
        path = self.root / 'library.json'
        docs = json.loads(path.read_bytes()) if path.exists() else self.defaults
        return LibraryService(self.engine, docs)

    def edit(self, pkg: str, document: dict | None, expected_revision: str) -> dict:
        revised = self.library().edit(pkg, document, expected_revision)
        publish(self.root / 'library.json', canonical(list(revised.packs.values())))
        return revised.catalog()

    def path(self, key: str) -> Path:
        return folder(self.root / 'workspaces', key)

    def list(self) -> list[str]:
        return sorted(json.loads(p.read_bytes())['id']
                      for p in (self.root / 'workspaces').glob('*/manifest.json'))

    def open(self, key: str) -> dict:
        with self.lock:
            path = self.path(key)
            try:
                info = json.loads((path / 'manifest.json').read_bytes())
            except FileNotFoundError:
                raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown workspace') from None
            if not (path / 'store').is_file():
                raise MeanwhileError(ErrorCode.STORAGE_CORRUPT, 'workspace store missing')
            self.engine.open(key, f'sqlite:{path / "store"}', self.store_options(info))
            return info

    @staticmethod
    def store_options(info: dict) -> StoreOptions:
        return StoreOptions.model_validate({'docs': info['docs'], 'bridges': info.get('bridges', []),
                                            'binding_keys': info.get('binding_keys', [])})

    @contextmanager
    def isolated(self, key: str):
        """A one-shot job cannot leave a resumable transaction on the shared handle."""
        engine = NativeEngine(self.engine.binding, self.engine.codec)
        engine.write_limit = self.engine.write_limit
        with self.lock:
            options = self.store_options(self.open(key))
            engine.open(key, f'sqlite:{self.path(key) / "store"}', options)
            try:
                yield WorkspaceService(engine)
            finally:
                engine.close(key)

    def approval_key(self, key: str) -> bytes:
        self.open(key)
        return (self.path(key) / 'approval.key').read_bytes()

    def authority(self, key: str, principal: str, epoch: int, perms: list[Permission],
                  *, write: bool) -> AuthorityToken:
        return AuthorityToken(principal=principal, auth_epoch=epoch,
                              purpose='user_write' if write else 'user_query',
                              scope_grants={s: ScopeGrant(perms=perms) for s in self.open(key)['scopes']})

    def describe(self, key: str) -> dict:
        with self.lock:
            info = self.open(key)
            secret = (self.path(key) / 'approval.key').read_bytes()
            state = self.workspaces.branches(key)
            message = b'meanwhile.v2.workspace.delete\0' + canonical({'id': key, 'branches': state['branches']})
            token = 'hmac-sha256:' + hmac.digest(secret, message, 'sha256').hex()
            return {'id': key, 'packs': [d['pack'] for d in info['docs']], 'scopes': info['scopes'],
                    **state, 'delete_token': token}

    def install(self, key: str, info: dict, initialize) -> dict:
        dest = self.path(key)
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'workspace already exists')
        with TemporaryDirectory(dir=self.root) as temp:
            stage = Path(temp)
            initialize(f'sqlite:{stage / "store"}')
            (stage / 'manifest.json').write_bytes(canonical({**info, 'id': key}))
            # Even a copy or a recreated name at the same revision is a new target.
            (stage / 'approval.key').write_bytes(token_bytes(32))
            if self.quota is not None:
                # Measure the entire owner directory under the writer lock. Reopen
                # the checkpointed database as describe() will, including WAL/SHM.
                probe = NativeEngine(self.engine.binding, self.engine.codec)
                try:
                    probe.open(key, f'sqlite:{stage / "store"}', self.store_options(info))
                    if usage(self.root) > self.quota():
                        raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'insufficient disk quota')
                finally:
                    probe.close(key)
            stage.rename(dest)
        result = self.describe(key)
        return {**result, 'revision': result['branches']['main']}

    def create(self, req: Create) -> dict:
        library = self.library()
        if req.revision is not None and req.revision != library.catalog()['revision']:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'library changed')
        docs = library.resolve(req.packs)
        options = StoreOptions(docs=docs, initial_nodes=req.initial_nodes)
        return self.initialize(req.id, options)

    def initialize(self, key: str, options: StoreOptions, *, source: dict | None = None) -> dict:
        info = {'docs': options.docs, 'scopes': sorted(options.initial_nodes) or ['main'],
                'bridges': [b.model_dump() for b in options.bridges], 'binding_keys': options.binding_keys}
        if source is not None:
            info['source'] = source

        def initialize(uri):
            # Close SQLite before publishing the directory (also required on Windows).
            staging = NativeEngine(self.engine.binding, self.engine.codec)
            staging.open(key, uri, options)
            staging.close(key)

        return self.install(key, info, initialize)

    def mutate(self, key: str, op: str, req: Position) -> dict:
        if op == 'delete':
            if not isinstance(req, Delete) or not req.confirm:
                raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'confirmation required')
            with self.lock:
                current = self.describe(key)
                if (current['branches'].get(req.branch) != req.expected_rev
                        or not req.delete_token.isascii()
                        or not hmac.compare_digest(req.delete_token, current['delete_token'])):
                    raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'workspace or branch heads changed')
                with TemporaryDirectory(dir=self.root) as temp:
                    self.engine.close(key)
                    self.path(key).rename(Path(temp) / 'deleted')
            return {'id': key, 'revision': req.expected_rev}
        info = self.open(key)
        self.workspaces.require_revision(key, req.branch, req.expected_rev)
        if op == 'undo':
            cmd = {'cmd': op, **req.model_dump()}
        elif isinstance(req, NamedPosition):
            cmd = {'cmd': op, 'name': req.name, 'branch': req.branch, 'at': req.at}
            if op in ('branches', 'fork'):
                cmd['cmd'], cmd['from_branch'] = 'create_branch', cmd.pop('branch')
            if op in ('archive', 'restore', 'copy'):
                if op == 'archive':
                    cmd = {'cmd': op, 'archive_path': str(folder(self.path(key), req.name))}
                    self.workspaces.manage(key, management.validate_python(cmd))
                    return {'archive': req.name, 'revision': req.expected_rev}
                if op == 'restore':
                    archive = folder(self.path(key), req.archive if isinstance(req, RestorePosition) else req.name)
                    if not archive.is_file():
                        raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown archive')
                    cmd = {'cmd': op, 'archive_path': str(archive)}
                else:
                    del cmd['name']

                def initialize(uri):
                    self.workspaces.manage(key, management.validate_python({**cmd, 'target_uri': uri}))

                return self.install(req.name, info, initialize)
        else:
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'missing name')
        return self.workspaces.manage(key, management.validate_python(cmd))
