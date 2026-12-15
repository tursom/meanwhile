"""Local administrator API. Registry credentials stay in this process."""

from contextlib import contextmanager
import json
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

import resource_library
from workshop.manager import Conflict, database, registry
from workshop import local
from workshop.remote import MAX_PACKAGES, Digest, Name, Rating, RegistryError, Version


router = APIRouter(prefix='/workshop', tags=['workshop'])
ProfileId = Annotated[str, Field(min_length=1, max_length=64, pattern=r'^[\w-][\w -]*$')]


class SourceChange(BaseModel, extra='forbid'):
    url: str = Field(min_length=1, max_length=2048)
    expected_url: str | None = Field(default=None, min_length=1, max_length=2048)


class SourceRemoval(BaseModel, extra='forbid'):
    expected_url: str = Field(min_length=1, max_length=2048)


class Plan(BaseModel, extra='forbid'):
    action: Literal['install', 'rollback', 'remove']
    profile_id: ProfileId
    source: Name | None = None
    roots: list[str] = Field(default_factory=list, max_length=MAX_PACKAGES)
    overrides: dict[Name, Name] = Field(default_factory=dict, max_length=MAX_PACKAGES)


class ImportLock(BaseModel, extra='forbid'):
    profile_id: ProfileId
    document: dict


class LocalImport(BaseModel, extra='forbid', strict=True):
    profile_id: ProfileId
    base_lock: Digest | None = None
    manifests: list[str] = Field(default_factory=list, max_length=MAX_PACKAGES)
    workspace: list[Name] = Field(default_factory=list, max_length=MAX_PACKAGES)
    remote_roots: list[str] = Field(default_factory=list, max_length=MAX_PACKAGES)
    shared_locks: list[dict] = Field(default_factory=list, max_length=MAX_PACKAGES)
    prefetch_id: str | None = Field(default=None, max_length=36)
    decisions: dict[str, str] = Field(default_factory=dict, max_length=1024)
    exclude: list[Digest] = Field(default_factory=list, max_length=MAX_PACKAGES * 2)


class Publication(BaseModel, extra='forbid'):
    source: Name
    namespace: Name
    id: Name
    license: str = Field(min_length=1, max_length=128)
    rating: Rating
    description: str = Field(default='', max_length=4000)


class Publish(Publication):
    bindings: dict[Name, Name] = Field(default_factory=dict, max_length=MAX_PACKAGES)


class Bundle(Publication):
    profile_id: ProfileId
    lock_id: Digest
    version: Version


@contextmanager
def handling():
    try:
        yield
    except RegistryError as exc:
        raise HTTPException(502, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/profiles')
def profiles():
    with handling(), database() as manager:
        return manager.profiles()


@router.put('/sources/{name}')
def save_source(name: Name, body: SourceChange):
    with handling(), database() as manager:
        return manager.change_source(name, body.expected_url, body.url)


@router.delete('/sources/{name}')
def remove_source(name: Name, body: SourceRemoval):
    with handling(), database() as manager:
        return manager.change_source(name, body.expected_url, None)


@router.get('/sources/{name}/check')
def check_source(name: Name):
    with handling():
        return registry(name).identity()


@router.get('/profiles/{profile_id}/export')
def export(profile_id: ProfileId, lock_id: Digest):
    with handling(), database() as manager:
        return manager.export(profile_id, lock_id)


@router.post('/import/preview')
def preview_import(body: ImportLock):
    with handling(), database() as manager:
        return manager.preview_import(body.profile_id, body.document)


@router.post('/local/preview')
def preview_local(body: LocalImport):
    with handling(), database() as manager:
        return local.preview(manager, resource_library.source_snapshot, **body.model_dump())


@router.get('/profiles/{profile_id}/updates')
def updates(profile_id: ProfileId, lock_id: Digest):
    with handling(), database() as manager:
        return manager.updates(profile_id, lock_id)


@router.get('/search')
def search(source: Name, q: str = Query('', max_length=160), cursor: str = Query('', max_length=512)):
    with handling():
        return registry(source).search(q, cursor)


@router.post('/plans')
def plan(body: Plan):
    with handling(), database() as manager:
        return manager.plan(**body.model_dump())


@router.post('/plans/{plan_id}/apply')
def apply_plan(plan_id: UUID):
    with handling(), database() as manager:
        return manager.apply(str(plan_id), resource_library.source_snapshot)


@router.get('/operations/{plan_id}')
def operation(plan_id: UUID):
    with handling(), database() as manager:
        row = manager.operation(str(plan_id))
        return json.loads(row['result']) if row['result'] else {'status': 'unconfirmed', 'kind': row['kind']}


@router.post('/publish/preview')
def preview(body: Publish):
    with handling(), database() as manager:
        return manager.preview_publish(*resource_library.source_snapshot(), **body.model_dump())


@router.post('/bundles/preview')
def preview_bundle(body: Bundle):
    with handling(), database() as manager:
        return manager.preview_bundle(**body.model_dump())


@router.post('/publish/{plan_id}/confirm')
def publish(plan_id: UUID):
    with handling(), database() as manager:
        return manager.publish(str(plan_id), resource_library.source_snapshot)
