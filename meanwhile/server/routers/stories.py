"""A story template is a library pack and its locked dependency closure."""
from fastapi import FastAPI, Request
from pydantic import Field

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.local import Name
from meanwhile.apps.core.native import NativeEngine
from meanwhile.apps.story import CastingService
from meanwhile.contracts import (
    ApplyOutcome, ApplyRequest, AuthorityToken, CommandBatch, ErrorCode, ScopeGrant, StoreOptions,
)
from meanwhile.contracts.protocol import DTO
from meanwhile.server.host import tenant
from meanwhile.server.policy import policy


class Casting(DTO):
    revision: str
    initial_nodes: dict[Name, list[Name]] = Field(default_factory=dict)
    batch: CommandBatch


def register(app: FastAPI):
    @app.get('/api/v2/stories')
    @policy(scope='manage')
    def stories(request: Request):
        catalog = tenant(request).host.library().catalog()
        return {'revision': catalog['revision'], 'stories': [
            {'short': pack['id'], **pack} for pack in catalog['packs'] if not pack['id'].startswith('km.')]}

    @app.get('/api/v2/stories/{short}/form')
    @policy(scope='manage')
    def form(request: Request, short: str):
        host = tenant(request).host
        library = host.library()
        schema = host.studio.schema(library.resolve([short]))
        return {'short': short, 'revision': library.catalog()['revision'], 'actions': schema.ops.actions,
                **schema.model_dump(include={'views', 'pack_digest', 'enums'})}

    @app.post('/api/v2/stories/{short}/casting/preview')
    @policy(scope='manage')
    def casting(request: Request, short: str, body: Casting) -> ApplyOutcome:
        host = tenant(request).host
        library = host.library()
        if library.catalog()['revision'] != body.revision:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'story template changed')
        options = StoreOptions(docs=library.resolve([short]), initial_nodes=body.initial_nodes)
        engine = NativeEngine(host.engine.binding, host.engine.codec)
        engine.open(short, 'memory:', options)
        workspaces = WorkspaceService(engine)
        p = request.state.principal
        token = AuthorityToken(principal=p.user_id, purpose='user_write', auth_epoch=p.epoch,
                               scope_grants={s: ScopeGrant(perms=['read', 'write'])
                                             for s in body.initial_nodes or ['main']})
        req = ApplyRequest(expected_rev=workspaces.head(short, 'main'), token=token, batch=body.batch)
        return CastingService(workspaces).preview(short, req)
