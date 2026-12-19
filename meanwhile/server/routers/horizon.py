from fastapi import FastAPI, Request

from meanwhile.apps.core import HorizonService
from meanwhile.contracts import AffordanceDetail, AffordanceRequest, HorizonFrame, HorizonRequest
from meanwhile.server.host import workspace
from meanwhile.server.policy import accept_tokens, policy

from .workspaces import item


def guide_service(request: Request, owner, key: str) -> HorizonService:
    p = request.state.principal
    return HorizonService(owner.host, key, request.app.state.deployment.packs,
                          principal=p.user_id, epoch=p.epoch, scope=p.kind)


def pending_count(request: Request, owner, key: str) -> int:
    token_id = request.state.principal.token_id
    return sum(workspace_id == key and pending.token_id == token_id
               for (workspace_id, _), pending in owner.pending.copy().items())


def register(app: FastAPI):
    @app.post(item + '/horizon')
    @policy(scope='game')
    @accept_tokens('manage', 'author', 'collab')
    def horizon(request: Request, id: str, body: HorizonRequest) -> HorizonFrame:
        with workspace(request, id) as owner:
            return guide_service(request, owner, id).horizon(body, pending=pending_count(request, owner, id))

    @app.post(item + '/affordances/{op}', response_model_exclude_unset=True)
    @policy(scope='game')
    @accept_tokens('manage', 'author', 'collab')
    def affordance(request: Request, id: str, op: str, body: AffordanceRequest) -> AffordanceDetail:
        with workspace(request, id) as owner:
            return guide_service(request, owner, id).affordance(op, body)
