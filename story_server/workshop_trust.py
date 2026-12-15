"""Public evidence only. Private keys never enter the management API."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from workshop import transfer, trust
from workshop.manager import database
from workshop.remote import UUID as PackageID, Digest, Name
from .workshop import ProfileId, handling


router = APIRouter(prefix='/workshop', tags=['workshop'])


class Confirmation(BaseModel, strict=True, extra='forbid'):
    confirm: Literal[True]


class Pin(Confirmation):
    package_id: PackageID
    issuer: str = Field(max_length=64)
    basis: str = Field(min_length=1, max_length=240)


class History(Confirmation):
    issuer: str = Field(max_length=64)
    history: list[dict] = Field(min_length=1, max_length=128)


class Attachments(BaseModel, strict=True, extra='forbid'):
    attestations: list[dict] = Field(min_length=1, max_length=128)


class Portable(BaseModel, strict=True, extra='forbid'):
    profile_id: ProfileId
    document: dict
    mirror: Name | None = None


@router.get('/profiles/{profile_id}/transfer')
def export(profile_id: ProfileId, lock_id: Digest):
    with handling(), database() as manager:
        return transfer.export(manager.current_lock(profile_id, lock_id))


@router.post('/transfer/preview')
def preview(body: Portable):
    with handling(), database() as manager:
        return transfer.preview(manager, **body.model_dump())


@router.post('/publish/{plan_id}/attest')
def attach(plan_id: UUID, body: Attachments):
    with handling(), database() as manager:
        return manager.attach(str(plan_id), body.attestations)


@router.post('/trust')
def pin(body: Pin):
    with handling(), database() as manager:
        return trust.pin(manager, body.package_id, body.issuer, body.basis)


@router.post('/trust/history')
def history(body: History):
    with handling(), database() as manager:
        return trust.update_history(manager.db, body.issuer, body.history)


@router.get('/trust')
def pins():
    with handling(), database() as manager:
        rows = manager.db.execute('''SELECT package_id,issuer,basis,confirmed,observed,history FROM trusted_packages
                                    JOIN trusted_histories USING(issuer) ORDER BY package_id''')
        return {'items': [dict(row) for row in rows]}


@router.post('/profiles/{profile_id}/repair')
def repair(profile_id: ProfileId, lock_id: Digest, body: Confirmation):
    with handling(), database() as manager:
        return manager.repair(profile_id, lock_id)
