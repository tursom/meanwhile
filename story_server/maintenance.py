"""Studio maintenance. All paths are outside the gameplay/author allowlists."""

from contextlib import contextmanager
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

import archive
import composition
import setting
import story
import timeline as tree
import visits
from .service import bridge, engine_lock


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


@contextmanager
def _locked(name, body=None):
    if body is not None and not body.confirm:
        raise ValueError('请明确确认维护操作')
    try:
        with engine_lock, archive.locked(story.SLOTS):
            bridge.refresh_engine_caches()
            yield _path(name)
    except (OSError, sqlite3.Error) as exc:
        if isinstance(exc, FileNotFoundError) and not exc.filename:
            raise
        raise HTTPException(409, '存档读写失败，请核对文件状态、占用和剩余空间后再操作') from exc


@router.get('/saves/{name}/maintenance')
def status(name: str):
    # Do not decompress every cold save just to populate the source selector.
    with _locked(name) as path:
        sources = []
        for other in archive.names(story.SLOTS):
            try:
                if other != name and archive.stored(story.slot(other)):
                    sources.append(other)
            except ValueError:
                continue  # Ambiguous formats, unsafe names or links are not candidates.
        return {'archived': archive.existing(path) != path, 'sources': sources}


@router.get('/saves/{name}/maintenance/source')
def source(name: str, node: int | None = Query(None, ge=0, le=MAX_NODE)):
    with _locked(name) as path, story.database(path) as db, db:
        db.execute('BEGIN')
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


def _storage(name, branch, body, *, cold):
    # Hold the directory lock across validation and publication. pack requires
    # all SQLite handles closed, including the one used to check the version.
    with _locked(name, body) as path:
        with story.database(path) as db, db:
            db.execute('BEGIN')
            node = _head(path, db, branch, body)
        if cold:
            archive.pack(path)
        else:
            archive.restore(path)
        return dict(save=name, branch=branch, node=node, version=body.version, archived=cold)


@router.post(TARGET + '/archive')
def pack(name: str, branch: str, body: Maintenance):
    return _storage(name, branch, body, cold=True)


@router.post(TARGET + '/restore')
def restore(name: str, branch: str, body: Maintenance):
    return _storage(name, branch, body, cold=False)


def _arrive(previous, path, body):
    origin = _path(body.source)
    if origin == path:
        raise ValueError('请从另一个存档邀请')
    with story.database(origin) as db, db:
        db.execute('BEGIN')
        view = tree.reader(db, body.source_node)
        if story.version(origin, db, body.source_node, view.hot, branch=body.source_branch) != body.source_version:
            raise story.VersionConflict('来源已变化，请重新读取来源节点并确认')
        return story.arrive(previous, view, body.source_node, body)


def _change_cast(name, branch, body):
    with _locked(name, body) as path, story.database(path, 'rw') as db, db:
        db.execute('BEGIN IMMEDIATE')
        previous = tree.load(db, _head(path, db, branch, body))
        state = _arrive(previous, path, body) if isinstance(body, Visit) else visits.depart(previous, body.alias)
        # The CLI visit/depart path appends to the local checkout, not this branch.
        node = tree.append(db, state, previous, branch=branch)
        return dict(save=name, branch=branch, node=node, step=state['step'], archived=False,
                    version=story.version(path, db, node, state, branch=branch))


@router.post(TARGET + '/visit')
def visit(name: str, branch: str, body: Visit):
    return _change_cast(name, branch, body)


@router.post(TARGET + '/depart')
def depart(name: str, branch: str, body: Depart):
    return _change_cast(name, branch, body)
