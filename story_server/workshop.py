"""Opt-in personal Workshop. Only inline manifests and private cached bytes."""

from contextlib import contextmanager
import json
import sqlite3
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import user_scope
from workshop.manager import Conflict, database
from workshop import local
from workshop.remote import MAX_PACKAGES, Digest


router = APIRouter(prefix='/workshop', tags=['workshop'])
ProfileId = Annotated[str, Field(min_length=1, max_length=64, pattern=r'^[\w-][\w -]*$')]


class Plan(BaseModel, extra='forbid'):
    action: Literal['rollback', 'remove']
    profile_id: ProfileId


class LocalImport(BaseModel, extra='forbid', strict=True):
    profile_id: ProfileId
    base_lock: Digest | None = None
    manifests: list[str] = Field(default_factory=list, max_length=MAX_PACKAGES)
    workspace: list[str] = Field(default_factory=list, max_length=0)
    decisions: dict[str, str] = Field(default_factory=dict, max_length=1024)
    exclude: list[Digest] = Field(default_factory=list, max_length=MAX_PACKAGES * 2)


@contextmanager
def handling():
    user = user_scope.current()
    if user is None or 'workshop' not in user.features:
        raise HTTPException(403, '个人工坊未开放')
    try:
        yield
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError:
        raise HTTPException(404, '组合或计划不存在') from None
    except PermissionError:
        raise HTTPException(403, '不允许的工坊操作') from None
    except (sqlite3.Error, OSError) as exc:
        if getattr(exc, 'sqlite_errorcode', None) == sqlite3.SQLITE_FULL:
            raise HTTPException(507, '工坊空间不足') from None
        raise HTTPException(409, '工坊索引不可用') from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/profiles')
def profiles():
    with handling(), database(readonly=True) as manager:
        manager.db.execute('BEGIN')
        return manager.profiles()


@router.post('/local/preview')
def preview_local(body: LocalImport):
    with handling(), database() as manager:
        return local.preview(manager, None, **body.model_dump())


@router.post('/plans')
def plan(body: Plan):
    with handling(), database() as manager:
        return manager.plan(**body.model_dump())


@router.post('/plans/{plan_id}/apply')
def apply_plan(plan_id: UUID):
    with handling(), database() as manager:
        return manager.apply(str(plan_id))


@router.get('/operations/{plan_id}')
def operation(plan_id: UUID):
    with handling(), database(readonly=True) as manager:
        row = manager.operation(str(plan_id))
        return json.loads(row['result']) if row['result'] else {'status': 'unconfirmed', 'kind': row['kind']}
