"""The manager selects documents. Only an author can simulate or publish them."""
from fastapi import FastAPI, Query, Request

from meanwhile.apps.core import blueprints as service
from meanwhile.contracts.blueprints import (
    BlueprintApply, BlueprintCommit, BlueprintHistory, BlueprintPreview, BlueprintReport,
    BlueprintResolution, BlueprintResolve, Blueprints, BlueprintUpdates,
)
from meanwhile.server.accounts import Principal
from meanwhile.server.host import workspace, write
from meanwhile.server.policy import policy


base = '/api/v2/workspaces/{id}/blueprints'


def _service(request: Request, host, key: str):
    accounts = request.app.state.accounts
    principal = request.state.principal

    def current(issuer):
        identity = Principal(issuer.user_id, issuer.kind, issuer.token_id, issuer.epoch)
        return accounts.current(identity, principal.user_id, issuer.epoch)

    return service.BlueprintService(host, key, service.Credential(**vars(principal)), current)


def register(app: FastAPI):
    @app.get(base)
    @policy(scope='manage')
    def blueprints(request: Request, id: str, branch: str = 'main', at: int | None = Query(None, ge=0)) -> Blueprints:
        with workspace(request, id) as owner:
            return _service(request, owner.host, id).installed(branch, at)

    @app.get(base + '/updates')
    @policy(scope='manage')
    def blueprint_updates(request: Request, id: str, branch: str = 'main') -> BlueprintUpdates:
        with workspace(request, id) as owner:
            return _service(request, owner.host, id).updates(branch)

    @app.get(base + '/history')
    @policy(scope='manage')
    def blueprint_history(request: Request, id: str, branch: str = 'main', cursor: str | None = None,
                          limit: int = Query(20, ge=1, le=100)) -> BlueprintHistory:
        with workspace(request, id) as owner:
            return _service(request, owner.host, id).history(branch, cursor, limit)

    @app.post(base + '/resolve', response_model_exclude_none=True)
    @policy(scope='manage')
    def blueprint_resolve(request: Request, id: str, body: BlueprintResolve) -> BlueprintResolution:
        with workspace(request, id) as owner:
            return _service(request, owner.host, id).resolve(body.draft)

    @app.post(base + '/preview', response_model_exclude_none=True)
    @policy(scope='author')
    def blueprint_preview(request: Request, id: str, body: BlueprintPreview) -> BlueprintReport:
        with workspace(request, id) as owner:
            return _service(request, owner.host, id).preview(body)

    @app.post(base + '/apply')
    @policy(scope='author', change_topic='workspace.commit', require_confirmation=True)
    def blueprint_apply(request: Request, id: str, body: BlueprintApply) -> BlueprintCommit:
        with workspace(request, id) as owner:
            app_service = _service(request, owner.host, id)
            # A lost response must remain recoverable even after disk quota is exhausted.
            if result := app_service.replay(body):
                return result
            return write(request, body, lambda: app_service.apply(body), key=id,
                         branch=body.draft.branch, confirmed=body.confirm)
