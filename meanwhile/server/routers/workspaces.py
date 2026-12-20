import json

from fastapi import Depends, FastAPI, Request
from pydantic import field_validator, model_validator

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import Create, Delete, NamedPosition, Position, RestorePosition
from meanwhile.apps.core.studio import StudioConfigurations
from meanwhile.contracts import CompiledSummary, ErrorCode
from meanwhile.contracts.blueprints import LibraryCatalog, LibraryPackDetail
from meanwhile.contracts.protocol import DTO, Timeline, U64
from meanwhile.contracts.studio import MAX_SOURCE_BYTES, StudioConfigResult, StudioConfigUpdate, StudioViewBundle, ViewId
from meanwhile.server.host import tenant, workspace, write
from meanwhile.server.policy import accept_tokens, policy


class EditPack(DTO):
    expected_revision: str
    document: dict | None = None
    mw_source: str | None = None
    studio_yaml: str | None = None

    @field_validator('document')
    @classmethod
    def finite_defaults(cls, document):
        if document is None:
            return document
        # Blueprint defaults are untyped here. Reject non-finite numbers before quota accounting.
        json.dumps(document, allow_nan=False)
        return document

    @model_validator(mode='after')
    def check_payload(self):
        if (self.document is None) == (self.mw_source is None):
            raise ValueError('provide exactly one of document or mw_source')
        if self.mw_source is not None and len(self.mw_source.encode('utf-8')) > MAX_SOURCE_BYTES:
            raise ValueError('mw_source too large')
        if self.studio_yaml is not None and len(self.studio_yaml.encode('utf-8')) > MAX_SOURCE_BYTES:
            raise ValueError('studio_yaml too large')
        return self


class RemovePack(DTO):
    expected_revision: str


base = '/api/v2/workspaces'
item = base + '/{id}'


async def _check_studio_json(request: Request):
    # FastAPI's decoded object has already lost any duplicate keys. Check the
    # cached bytes as well so a repeated `config` cannot silently become a reset.
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'duplicate Studio JSON key')
        return obj

    raw = await request.body()
    if len(raw) > MAX_SOURCE_BYTES:
        raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'Studio request too large')
    try:
        json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid Studio JSON') from None


def mutate(request, id, op, body, **kwargs):
    def commit():
        result = owner.host.mutate(id, op, body)
        if op == 'delete':
            for key in list(owner.pending):
                if key[0] == id:
                    owner.pending.pop(key, None)
        return result

    keys = (id, body.name) if op in ('copy', 'restore') else (id,)
    with workspace(request, *keys, deleting=op == 'delete') as owner:
        return write(request, body, commit, key=id, branch=body.branch, **kwargs)


def register(app: FastAPI):
    @app.get(base)
    @policy(scope='manage')
    def workspaces(request: Request):
        return {'workspaces': tenant(request).host.list()}

    @app.post(base)
    @policy(scope='manage', change_topic='workspace.created')
    def create(request: Request, body: Create):
        with workspace(request, body.id) as owner:
            return write(request, body, lambda: owner.host.create(body), key=body.id)

    @app.get(item)
    @policy(scope='manage')
    def show(request: Request, id: str):
        with workspace(request, id) as owner:
            return owner.host.describe(id)

    @app.delete(item)
    @policy(scope='manage', change_topic='workspace.deleted', require_confirmation=True)
    def delete(request: Request, id: str, body: Delete):
        return mutate(request, id, 'delete', body, confirmed=body.confirm)

    @app.get(item + '/timeline')
    @policy(scope='manage')
    def timeline(request: Request, id: str, branch: str = 'main', cursor: str | None = None, limit: int = 20):
        with workspace(request, id) as owner:
            owner.host.open(id)
            return owner.host.workspaces.manage(id, Timeline(cmd='timeline', branch=branch, cursor=cursor, limit=limit))

    @app.post(item + '/branches')
    @policy(scope='manage', change_topic='workspace.branches')
    def branches(request: Request, id: str, body: NamedPosition):
        return mutate(request, id, 'branches', body)

    @app.post(item + '/fork')
    @policy(scope='manage', change_topic='workspace.branches')
    def fork(request: Request, id: str, body: NamedPosition):
        return mutate(request, id, 'fork', body)

    @app.post(item + '/tag')
    @policy(scope='manage', change_topic='workspace.tags')
    def tag(request: Request, id: str, body: NamedPosition):
        return mutate(request, id, 'tag', body)

    @app.post(item + '/undo')
    @policy(scope='manage', change_topic='workspace.commit')
    def undo(request: Request, id: str, body: Position):
        return mutate(request, id, 'undo', body)

    @app.post(item + '/copy')
    @policy(scope='manage', change_topic='workspace.created')
    def copy(request: Request, id: str, body: NamedPosition):
        return mutate(request, id, 'copy', body, clone=True)

    @app.post(item + '/archive')
    @policy(scope='manage', change_topic='workspace.archive')
    def archive(request: Request, id: str, body: NamedPosition):
        return mutate(request, id, 'archive', body, archive=True)

    @app.post(item + '/restore')
    @policy(scope='manage', change_topic='workspace.created')
    def restore(request: Request, id: str, body: RestorePosition):
        return mutate(request, id, 'restore', body, clone=True, archive=True)

    @app.get(item + '/studio')
    @policy(scope='manage')
    @accept_tokens('game', 'author', 'collab')
    def studio(request: Request, id: str, branch: str = 'main', at: U64 | None = None) -> CompiledSummary:
        with workspace(request, id) as owner:
            return owner.host.studio_at(id, branch, at)

    @app.get(item + '/studio-config')
    @policy(scope='manage')
    @accept_tokens('game', 'author', 'collab')
    def studio_config(request: Request, id: str, branch: str = 'main', at: U64 | None = None) -> StudioConfigResult:
        with workspace(request, id) as owner:
            return StudioConfigurations(owner.host, id, request.app.state.deployment.packs).get(branch, at)

    @app.get(item + '/studio-views/{view_id}')
    @policy(scope='manage')
    def studio_view(request: Request, id: str, view_id: ViewId, branch: str = 'main', at: U64 | None = None) -> StudioViewBundle:
        with workspace(request, id) as owner:
            return StudioConfigurations(owner.host, id, request.app.state.deployment.packs).view(branch, at, view_id)

    @app.put(item + '/studio-config', dependencies=[Depends(_check_studio_json)])
    @policy(scope='manage', change_topic='workspace.studio')
    def put_studio_config(request: Request, id: str, body: StudioConfigUpdate) -> StudioConfigResult:
        def commit():
            result = StudioConfigurations(owner.host, id, request.app.state.deployment.packs).put(body)
            # Keep event metadata out of the HTTP payload. The head did not advance.
            return {'revision': result.at, 'view_version': result.config_revision, 'settings': result}

        with workspace(request, id) as owner:
            return write(request, body, commit, key=id, branch=body.branch)['settings']

    @app.get('/api/v2/library/packs', response_model=LibraryCatalog)
    @policy(scope='manage')
    def packs(request: Request):
        return tenant(request).host.library().catalog()

    @app.get('/api/v2/library/packs/{pkg}', response_model=LibraryPackDetail)
    @policy(scope='manage')
    def pack_detail(request: Request, pkg: str):
        return tenant(request).host.pack_detail(pkg)

    @app.put('/api/v2/library/packs/{pkg}', response_model=LibraryCatalog)
    @policy(scope='manage', change_topic='library.packs')
    def put_pack(request: Request, pkg: str, body: EditPack):
        if body.mw_source is not None:
            return write(request, body, lambda: tenant(request).host.edit_mw(
                pkg, body.mw_source, body.expected_revision, body.studio_yaml))
        return write(request, body, lambda: tenant(request).host.edit(pkg, body.document, body.expected_revision))

    @app.delete('/api/v2/library/packs/{pkg}', response_model=LibraryCatalog)
    @policy(scope='manage', change_topic='library.packs')
    def remove_pack(request: Request, pkg: str, body: RemovePack):
        return write(request, body, lambda: tenant(request).host.edit(pkg, None, body.expected_revision))
