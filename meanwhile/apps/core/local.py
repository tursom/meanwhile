"""Per-owner file adapter. Only the native store opens world databases."""
from __future__ import annotations

from contextlib import contextmanager
from functools import partial
import hmac
import json
from pathlib import Path
import re
from secrets import token_bytes
import shutil
from tempfile import TemporaryDirectory
from threading import RLock
from time import sleep
import tomllib
from typing import Annotated
from uuid import uuid4

from pydantic import Field
import yaml

from meanwhile.contracts import AuthorityToken, CompiledSummary, ErrorCode, ScopeGrant, StoreOptions
from meanwhile.contracts.protocol import DTO, Permission, U64
from meanwhile.sdk.mw import MwError, compile_mw, parse_mw, read_packs as read_packs
from meanwhile.sdk.sources import BlueprintLoader as BlueprintLoader

from .library import StudioService
from .library_versions import VersionedLibrary
from .native import NativeEngine
from .workspace import MeanwhileError, WorkspaceService, canonical, digest, management

_PACK_DECL_RE = re.compile(r'^\s*pack\s+([^\s@]+)\s+@', re.M)

Name = Annotated[str, Field(min_length=1, max_length=128)]
DEFAULT_BACKEND = 'blobdb'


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


# Reserve room for a WAL, its flushed table and a compaction output. Blob
# files are immutable and blob GC is disabled. Reopening also rotates the
# manifest and options, including when a workspace is only being read.
WAL_COPIES = 3
BLOB_METADATA = 16 << 10


def usage(root: Path, *, reserve=False, exclude: Path | None = None) -> int:
    def failed(error):
        raise error

    # Compaction may retire several tables between enumeration and stat.
    # Give the batch time to finish, then rescan to include its replacement.
    for delay in (0, 0.001, 0.002, 0.004, 0.008, 0.016):
        if delay:
            sleep(delay)
        total = 0
        try:
            for directory, _, names in root.walk(on_error=failed):
                for name in names:
                    if directory == exclude and name in ('store', 'store-wal', 'store-shm'):
                        continue
                    path = directory / name
                    size = path.stat().st_size
                    total += size
                    if reserve:
                        if name == 'WORLDSTORE':
                            total += BLOB_METADATA
                        elif path.suffix == '.log' and size:
                            total += (WAL_COPIES - 1) * size + BLOB_METADATA
                        elif path.suffix == '.sst':
                            total += size
            return total
        except FileNotFoundError:
            if not root.exists():
                return 0
    raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'disk usage changed during measurement')


@contextmanager
def write_limit(root: Path, lock, quota, key: str, *, archive=False):
    # Hold through native publication. A cold open can also create files.
    with lock:
        path = folder(root / 'workspaces', key)
        if archive:
            yield max(0, quota() - usage(root, reserve=True))
        elif (path / 'store').is_dir(follow_symlinks=False):
            remaining = quota() - usage(root, reserve=True) - BLOB_METADATA
            yield max(0, remaining // WAL_COPIES)
        elif (path / 'store').is_file(follow_symlinks=False):
            # SQLite checks the entire database, WAL and SHM in its transaction.
            yield max(0, quota() - usage(root, reserve=True, exclude=path))
        else:
            raise MeanwhileError(ErrorCode.STORAGE_CORRUPT, 'workspace store missing')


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
            if bytes_needed and (bytes_needed < 0 or usage(path, reserve=True) + bytes_needed > self.limit
                                 or shutil.disk_usage(path).free < bytes_needed):
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'insufficient disk quota')
            yield


class LocalWorkspaces:
    """Lives as long as the host so native continuation handles survive requests."""
    def __init__(self, root: Path, engine: NativeEngine, defaults: list[dict], *, quota=None,
                 backend=DEFAULT_BACKEND, packs_dir: Path | None = None):
        if backend not in ('sqlite', 'blobdb'):
            raise ValueError('unknown workspace backend')
        self.backend = backend
        self.root, self.engine, self.defaults = root, engine, defaults
        self.builtin_ids = frozenset(doc['pack']['id'] for doc in defaults)
        self.packs_dir = packs_dir
        self.quota = quota
        self.lock = RLock()
        if quota is not None:
            self.engine.write_limit = partial(write_limit, root, self.lock, quota)
        self.workspaces = WorkspaceService(engine)
        self.studio = StudioService(engine)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _source_dir(self) -> Path:
        return self.root / 'library_sources'

    def _source_path(self, pkg: str) -> Path:
        return folder(self._source_dir(), pkg).with_suffix('.json')

    def _builtin_mw_ids(self) -> frozenset[str]:
        if self.packs_dir is None or not self.packs_dir.is_dir():
            return frozenset()
        ids: set[str] = set()
        for directory in sorted(self.packs_dir.glob('*/*')):
            if not directory.is_dir() or directory.is_symlink() or directory.parent.is_symlink():
                continue
            bp_mw = directory / 'blueprint.mw'
            if (directory / 'pack.toml').is_file(follow_symlinks=False) or not bp_mw.is_file(follow_symlinks=False):
                continue
            try:
                match = _PACK_DECL_RE.search(bp_mw.read_text(encoding='utf8'))
                if match:
                    ids.add(match.group(1))
            except (OSError, UnicodeDecodeError):
                continue
        return frozenset(ids)

    def _user_source_ids(self) -> frozenset[str]:
        directory = self._source_dir()
        if not directory.is_dir():
            return frozenset()
        ids: set[str] = set()
        for path in directory.glob('*.json'):
            try:
                data = json.loads(path.read_bytes())
                if isinstance(data, dict) and isinstance(data.get('id'), str):
                    ids.add(data['id'])
            except (OSError, ValueError):
                continue
        return frozenset(ids)

    def _builtin_source(self, pkg: str) -> tuple[str | None, str | None]:
        if self.packs_dir is None or not self.packs_dir.is_dir():
            return None, None
        for directory in sorted(self.packs_dir.glob('*/*')):
            if not directory.is_dir() or directory.is_symlink() or directory.parent.is_symlink():
                continue
            found_id: str | None = None
            mw_text: str | None = None
            manifest = directory / 'pack.toml'
            bp_mw = directory / 'blueprint.mw'
            bp_yaml = directory / 'blueprint.yaml'
            if manifest.is_file(follow_symlinks=False):
                try:
                    info = tomllib.loads(manifest.read_text(encoding='utf8'))
                    name = info.get('package', {}).get('name')
                    if isinstance(name, str):
                        found_id = name
                except (OSError, ValueError):
                    continue
            elif bp_mw.is_file(follow_symlinks=False):
                try:
                    text = bp_mw.read_text(encoding='utf8')
                    match = _PACK_DECL_RE.search(text)
                    if match:
                        found_id = match.group(1)
                        mw_text = text
                except (OSError, UnicodeDecodeError):
                    continue
            elif bp_yaml.is_file(follow_symlinks=False):
                try:
                    doc = yaml.load(bp_yaml.read_text(encoding='utf8'), Loader=BlueprintLoader)
                    if isinstance(doc, dict) and isinstance(doc.get('pack'), dict):
                        name = doc['pack'].get('id')
                        if isinstance(name, str):
                            found_id = name
                except (OSError, UnicodeDecodeError, yaml.YAMLError):
                    continue
            if found_id == pkg:
                studio_path = directory / 'studio.yaml'
                studio_text = None
                if studio_path.is_file(follow_symlinks=False):
                    try:
                        studio_text = studio_path.read_text(encoding='utf8')
                    except (OSError, UnicodeDecodeError):
                        studio_text = None
                return mw_text, studio_text
        return None, None

    def library(self) -> VersionedLibrary:
        path = self.root / 'library.json'
        docs = json.loads(path.read_bytes()) if path.exists() else self.defaults
        return VersionedLibrary(self.engine, docs, builtin_ids=self.builtin_ids,
                                source_ids=self._user_source_ids() | self._builtin_mw_ids())

    def pack_detail(self, pkg: str) -> dict:
        lib = self.library()
        doc = lib.packs.get(pkg)
        if doc is None:
            raise MeanwhileError(ErrorCode.NOT_FOUND, f'unknown package {pkg}')
        is_builtin = lib.is_builtin(pkg)
        mw_source: str | None = None
        studio_yaml: str | None = None
        if is_builtin:
            mw_source, studio_yaml = self._builtin_source(pkg)
        else:
            sidecar = self._source_path(pkg)
            if sidecar.is_file(follow_symlinks=False):
                try:
                    data = json.loads(sidecar.read_bytes())
                    if isinstance(data, dict) and data.get('id') == pkg:
                        mw_source = data.get('mw_source') if isinstance(data.get('mw_source'), str) else None
                        studio_yaml = data.get('studio_yaml') if isinstance(data.get('studio_yaml'), str) else None
                except (OSError, ValueError):
                    pass
        guide = doc.get('guide')
        title = guide['title'].strip() if isinstance(guide, dict) and isinstance(guide.get('title'), str) and guide['title'].strip() else None
        return {
            **doc['pack'],
            'requires': doc.get('requires', []),
            'digest': digest(doc),
            'origin': 'builtin' if is_builtin else 'user',
            'editable': not is_builtin,
            'has_mw_source': mw_source is not None,
            'title': title,
            'document': doc,
            'mw_source': mw_source,
            'studio_yaml': studio_yaml,
        }

    def edit(self, pkg: str, document: dict | None, expected_revision: str) -> dict:
        lib = self.library()
        next_sources = lib.source_ids - {pkg}
        revised = lib.edit(pkg, document, expected_revision, source_ids=next_sources)
        result = self.publish_library(revised)
        self._source_path(pkg).unlink(missing_ok=True)
        return result

    def edit_mw(self, pkg: str, mw_source: str, expected_revision: str,
                studio_yaml: str | None = None) -> dict:
        lib = self.library()
        lib.check_writable(pkg)
        try:
            parsed = parse_mw(mw_source, filename=f'{pkg}.mw')
        except MwError as exc:
            raise MeanwhileError(
                ErrorCode.COMPILE_ERROR, str(exc),
                context={'filename': exc.filename, 'line': exc.line, 'col': exc.col},
            ) from None
        except (ValueError, RuntimeError, FileNotFoundError) as exc:
            raise MeanwhileError(ErrorCode.COMPILE_ERROR, str(exc)) from None
        header = parsed.get('pack')
        if not isinstance(header, dict) or header.get('id') != pkg:
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'package id mismatch')
        deps = self._resolve_exact_deps(lib, parsed)
        try:
            compile_mw(mw_source, filename=f'{pkg}.mw', dependencies=deps)
        except MwError as exc:
            raise MeanwhileError(
                ErrorCode.COMPILE_ERROR, str(exc),
                context={'filename': exc.filename, 'line': exc.line, 'col': exc.col},
            ) from None
        plain_doc = dict(parsed)
        next_sources = lib.source_ids | {pkg}
        revised = lib.edit(pkg, plain_doc, expected_revision, source_ids=next_sources)
        sidecar_bytes = canonical({
            'id': pkg,
            'version': header['version'],
            'mw_source': mw_source,
            'studio_yaml': studio_yaml,
        })
        result = self.publish_library(revised, extra_bytes=len(sidecar_bytes))
        self._source_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        publish(self._source_path(pkg), sidecar_bytes)
        return result

    @staticmethod
    def _resolve_exact_deps(lib: VersionedLibrary, doc: dict) -> list[dict]:
        selected: dict[str, dict] = {}
        pending = [(d['id'], d['version']) for d in doc.get('requires', [])]
        while pending:
            dep_id, dep_ver = pending.pop()
            target = lib.versions.get(dep_id, {}).get(dep_ver)
            if target is None:
                raise MeanwhileError(
                    ErrorCode.COMPILE_ERROR,
                    f'unknown dependency {dep_id} @{dep_ver}',
                    context={'dependency': dep_id, 'version': dep_ver},
                )
            if dep_id in selected:
                if selected[dep_id] is not target:
                    raise MeanwhileError(
                        ErrorCode.COMPILE_ERROR,
                        f'conflicting versions for {dep_id}',
                        context={'dependency': dep_id},
                    )
                continue
            selected[dep_id] = target
            pending.extend((d['id'], d['version']) for d in target.get('requires', []))
        return [selected[k] for k in sorted(selected)]

    def publish_library(self, revised: VersionedLibrary, *, extra_bytes: int = 0) -> dict:
        """Publish once, after all changes have validated under the owner's writer lock."""
        data = revised.encode()
        if self.quota is not None and usage(self.root, reserve=True) + len(data) + extra_bytes > self.quota():
            raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'insufficient disk quota')
        publish(self.root / 'library.json', data)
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
            self.engine.open(key, self.store_uri(path, info), self.store_options(info))
            return info

    @staticmethod
    def store_uri(path: Path, info: dict) -> str:
        # Only pre-backend manifests default to SQLite. Never let a missing
        # store fall through to native create-if-missing on an existing world.
        storage = info.get('storage', {'backend': 'sqlite'})
        store = path / 'store'
        if storage == {'backend': 'sqlite'}:
            valid = store.is_file(follow_symlinks=False) and store.stat().st_size > 0
        elif storage == {'backend': 'blobdb'}:
            valid = store.is_dir(follow_symlinks=False) and (store / 'WORLDSTORE').is_file(follow_symlinks=False)
        else:
            valid = False
        if not valid:
            raise MeanwhileError(ErrorCode.STORAGE_CORRUPT, 'missing or mismatched workspace store')
        return f'{storage["backend"]}:{store}'

    @staticmethod
    def store_options(info: dict) -> StoreOptions:
        return StoreOptions.model_validate({'docs': info['docs'], 'roots': info.get('roots'),
                                            'bridges': info.get('bridges', []),
                                            'binding_keys': info.get('binding_keys', [])})

    def studio_at(self, key: str, branch: str = 'main', at: int | None = None) -> CompiledSummary:
        self.open(key)
        result = self.engine.blueprint(key, {'cmd': 'blueprint_studio', 'branch': branch, 'at': at})
        return CompiledSummary.model_validate(result)

    def check_layout(self, key: str, branch: str, at: int | None, expected: str | None) -> int:
        """Pin the snapshot before interpreting caller-supplied numeric component IDs."""
        self.open(key)
        state = self.engine.blueprint(key, {'cmd': 'blueprint_state', 'branch': branch, 'at': at})
        if (expected is not None or state['inherited']) and expected != state['lock_id']:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'overlay blueprint lock mismatch')
        return state['revision']

    @contextmanager
    def isolated(self, key: str):
        """A one-shot job cannot leave a resumable transaction on the shared handle."""
        engine = NativeEngine(self.engine.binding, self.engine.codec)
        engine.write_limit = self.engine.write_limit
        with self.lock:
            info = self.open(key)
            engine.open(key, self.store_uri(self.path(key), info), self.store_options(info))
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
            # Use the exact heads used to sign deletion, even if another reader changes branch.
            heads = {branch: self.engine.blueprint(key, {'cmd': 'blueprint_state', 'branch': branch, 'at': rev})
                     for branch, rev in state['branches'].items()}
            return {'id': key, 'instance_id': info.get('instance_id'),
                    'packs': [d['pack'] for d in heads['main']['docs']], 'scopes': info['scopes'],
                    'branch_locks': {branch: head['lock_id'] for branch, head in heads.items()},
                    **state, 'delete_token': token}

    def install(self, key: str, info: dict, initialize) -> dict:
        dest = self.path(key)
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'workspace already exists')
        with TemporaryDirectory(dir=self.root) as temp:
            stage = Path(temp)
            info = {**info, 'id': key, 'instance_id': uuid4().hex, 'storage': {'backend': self.backend}}
            initialize(f'{self.backend}:{stage / "store"}')
            (stage / 'manifest.json').write_bytes(canonical(info))
            # Even a copy or a recreated name at the same revision is a new target.
            (stage / 'approval.key').write_bytes(token_bytes(32))
            if self.quota is not None:
                # Reopen as describe() will, including engine metadata and sidecars.
                probe = NativeEngine(self.engine.binding, self.engine.codec)
                try:
                    probe.open(key, self.store_uri(stage, info), self.store_options(info))
                    if usage(self.root, reserve=True) > self.quota():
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
        options = StoreOptions(docs=docs, roots=sorted(set(req.packs)), initial_nodes=req.initial_nodes)
        return self.initialize(req.id, options)

    def initialize(self, key: str, options: StoreOptions, *, source: dict | None = None) -> dict:
        roots = options.roots if options.roots is not None else [d['pack']['id'] for d in options.docs]
        options = options.model_copy(update={'roots': sorted(set(roots))})
        info = {'docs': options.docs, 'roots': options.roots, 'scopes': sorted(options.initial_nodes) or ['main'],
                'bridges': [b.model_dump() for b in options.bridges], 'binding_keys': options.binding_keys}
        if source is not None:
            info['source'] = source

        def initialize(uri):
            # Release native locks before publishing the directory, including on Windows.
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
        try:
            return self.workspaces.manage(key, management.validate_python(cmd))
        except MeanwhileError as exc:
            if op == 'undo' and exc.code == ErrorCode.GUARD_REJECTED and 'blueprint_approval_required' in str(exc):
                exc.context['reason'] = 'blueprint_approval_required'
            raise
