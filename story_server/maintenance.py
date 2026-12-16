"""Studio maintenance. All paths are outside the gameplay/author allowlists."""

from contextlib import ExitStack, contextmanager, nullcontext
from errno import ENOSPC
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

import archive
import blob_slots
import composition
import setting
import story
import timeline as tree
from user_scope import current
import visits
from .capacity import disk_check
from .service import engine_lock


router = APIRouter()
TARGET = '/saves/{name}/branches/{branch}/maintenance'
Version = Annotated[str, Field(pattern=r'^[0-9a-f]{16}$')]
Instance = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
MAX_NODE = 2**53 - 1


class Maintenance(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    version: Version
    confirm: bool


class Depart(Maintenance):
    alias: Instance


class Visit(Depart):
    source: str
    source_branch: str = Field(min_length=1, max_length=48)
    source_node: int = Field(ge=0, le=MAX_NODE)
    source_version: Version
    who: Instance
    mode: Literal['guest', 'travel'] = 'guest'
    memories: bool = False
    relationship: bool = False
    item: list[Instance] = Field(default_factory=list, alias='items')


def _path(name):
    path = story.slot(name)
    if archive.stored(path) is None:
        raise FileNotFoundError(f'存档不存在：{name}')
    return path


def _user(body=None):
    storage = current()
    if storage is None:
        raise HTTPException(401, '需要登录')
    if body is not None and not body.confirm:
        raise ValueError('请明确确认维护操作')
    return storage


@contextmanager
def _locked():
    try:
        with engine_lock, archive.locked(story.slots()):
            yield
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and not exc.filename:
            raise
        if exc.errno == ENOSPC:
            raise HTTPException(507, '存储空间不足') from exc
        raise HTTPException(409, '存档读写失败，请核对文件状态、占用和剩余空间后再操作') from exc


def _pin(path):
    source = archive.existing(path)
    return source, archive.revision(source)


def _unchanged(path, pin):
    source, stamp = pin
    if archive.stored(path) != source or archive.revision(source) != stamp:
        raise story.VersionConflict('存档已变化，请重新读取并确认')


def _thaw_size(path, source):
    if source == path:
        return 0
    try:
        with source.open('rb') as stream:
            size = archive.zstd.get_frame_info(stream.read(18)).decompressed_size
    except archive.zstd.ZstdError as exc:
        raise ValueError('归档损坏') from exc
    if not size or size > archive.MAX_SIZE:
        raise ValueError('归档原始大小无效')
    return size


@router.get('/saves/{name}/maintenance')
def status(name: str):
    # Do not decompress every cold save just to populate the source selector.
    _user()
    with _locked():
        path = _path(name)
        sources = []
        for other in archive.names(story.slots()):
            try:
                if other != name and archive.stored(story.slot(other)):
                    sources.append(other)
            except ValueError:
                continue  # Ambiguous formats, unsafe names or links are not candidates.
        return {'archived': archive.existing(path) != path, 'sources': sources}


@router.get('/saves/{name}/maintenance/source')
def source(name: str, node: int | None = Query(None, ge=0, le=MAX_NODE)):
    storage = _user()
    with _locked(), ExitStack() as stack:
        path = _path(name)
        if size := _thaw_size(path, archive.existing(path)):
            stack.enter_context(storage.reserve(size))
        db = stack.enter_context(story.database(path))
        stack.enter_context(db)
        db.begin()
        branch, head, _ = tree.active(db)
        if node is None:
            node = head
        state = tree.load(db, node)
        cast = setting.pinned_story(state).cast
        candidates = []
        for who, person in state['characters'].items():
            if who not in cast or who == state['controlled_id'] or composition.parts(state, 'character:' + who):
                continue
            items = [{'id': key, 'name': state['items'][key]['name']} for key in person.get('inventory', ())]
            candidates.append({'id': who, 'name': person['profile']['identity']['name'], 'items': items})
        return {'source': name, 'source_node': node, 'source_branch': branch,
                'source_version': story.version(path, db, node, state, branch=branch),
                'world': state['world_id'], 'step': state['step'], 'candidates': candidates}


def _head(path, db, branch, body):
    node = tree.position(db, branch)[1]
    if story.version(path, db, node, tree.summary(db, node), branch=branch) != body.version:
        raise story.VersionConflict('目标分支已变化，请重新读取并确认')
    return node


def _compress(path, staging):
    # Verify the native references on the original and compare the full decoded
    # digest instead of borrowing space for a second uncompressed database.
    archive._check_nodes(path)
    try:
        with archive.reserve(path, check=True) as src:
            digest = archive._compress(src, staging)
        if archive._decode(staging) != digest:
            raise ValueError('归档回读与源文件不一致')
    except archive.zstd.ZstdError as exc:
        raise ValueError('压缩失败') from exc
    if staging.stat().st_size >= path.stat().st_size:
        raise HTTPException(507, '归档不能减少占用，已保留原档')


def _storage(name, branch, body, *, cold):
    storage = _user(body)
    with ExitStack() as stack:
        with _locked():
            path = _path(name)
            source, _ = pin = _pin(path)
            stamp = archive._stamp(source)
            blob = path.suffix == '.blobdb'
            if cold != (source == path):
                raise ValueError('已经归档' if cold else '未归档')
            if cold:
                size = blob_slots.inspect(path) if blob else source.stat().st_size
                # BlobDB also needs a portable SQLite image during compression.
                peak = 4 * size + 2**20 if blob else size + (size >> 8) + 65536
                stack.enter_context(storage.reserve(peak, archive=True))
                staging = Path(stack.enter_context(TemporaryDirectory(dir=path.parent))) / 'archive.zst'
                physical = path
            else:
                size = _thaw_size(path, source)
                stack.enter_context(storage.reserve(archive.thaw_budget(path, size, write=True)))
                physical = staging = stack.enter_context(archive.materialize(path, 'ro'))
            with story.database(physical) as db, db:
                db.begin()
                node = _head(path, db, branch, body)
            if cold and blob:
                digest = archive.compress_blob(path, staging)
                if staging.stat().st_size >= size:
                    raise HTTPException(507, '归档不能减少占用，已保留原档')
            elif cold:
                _compress(path, staging)
            elif blob:
                staging = physical.with_name('restored.blobdb')
                blob_slots.require_native().copy_store(physical, staging, 'sqlite', 'blobdb')
        # Preparation released the directory lock. Refuse any intervening change,
        # including a different branch write or a same-name replacement.
        with storage.publication(), _locked():
            _unchanged(path, pin)
            if cold and blob:
                blob_slots.release(path)
                if blob_slots.require_native().store_digest(path, 'blobdb') != digest:
                    # A receipt-only write can leave the catalog unchanged.
                    raise story.VersionConflict('存档已变化，请重新读取并确认')
            disk_check(storage.root)
            with archive.reserve(path) if cold else nullcontext():
                archive._publish(path, staging, source, stamp)
        return dict(save=name, branch=branch, node=node, version=body.version, archived=cold)


@router.post(TARGET + '/archive')
def pack(name: str, branch: str, body: Maintenance):
    return _storage(name, branch, body, cold=True)


@router.post(TARGET + '/restore')
def restore(name: str, branch: str, body: Maintenance):
    return _storage(name, branch, body, cold=False)


def _arrive(previous, origin, body):
    with story.database(origin) as db, db:
        db.begin()
        view = tree.reader(db, body.source_node)
        if story.version(origin, db, body.source_node, view.hot, branch=body.source_branch) != body.source_version:
            raise story.VersionConflict('来源已变化，请重新读取来源节点并确认')
        return story.arrive(previous, view, body.source_node, body)


def _change_cast(name, branch, body):
    storage = _user(body)
    with ExitStack() as claims, ExitStack() as stack:
        with _locked():
            path = _path(name)
            origin = _path(body.source) if isinstance(body, Visit) else None
            if origin == path:
                raise ValueError('请从另一个存档邀请')
            pins = {p: _pin(p) for p in (path, origin) if p is not None}
            thaw = sum(archive.thaw_budget(p, _thaw_size(p, source), write=p == path)
                       for p, (source, _) in pins.items() if p != source)
            if thaw:
                claims.enter_context(storage.reserve(thaw))
            db = stack.enter_context(story.database(path, 'rw'))
            stack.enter_context(db)
            db.begin(write=True, optimistic=True)
            previous = tree.load(db, _head(path, db, branch, body))
            state = _arrive(previous, origin, body) if origin else visits.depart(previous, body.alias)
            # Reserve for the new management frame plus SQLite index/journal growth.
            growth = 2 * len(story.compact(state).encode()) + 256 * 1024
            claims.enter_context(storage.reserve(growth))
            node = tree.append(db, state, previous, branch=branch, kind='visit' if origin else 'depart')
            version = story.version(path, db, node, state, branch=branch)
        with storage.publication(), _locked():
            for p, pin in pins.items():
                _unchanged(p, pin)
            disk_check(storage.root, growth)
            stack.close()  # commit and close, then publish the cold target if necessary
        return dict(save=name, branch=branch, node=node, step=state['step'], archived=False, version=version)


@router.post(TARGET + '/visit')
def visit(name: str, branch: str, body: Visit):
    return _change_cast(name, branch, body)


@router.post(TARGET + '/depart')
def depart(name: str, branch: str, body: Depart):
    return _change_cast(name, branch, body)
