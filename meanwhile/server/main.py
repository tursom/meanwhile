from asyncio import to_thread
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from portalocker.exceptions import LockException
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from meanwhile.apps.core import MeanwhileError, MeteredInferenceAdapter, OrchestrationService
from meanwhile.apps.core.local import DEFAULT_BACKEND
from meanwhile.apps.ports import InferencePort, OverlayAdapterPort, SearchPort
from meanwhile.contracts import ErrorCode, ErrorEnvelope
from meanwhile.resources import packs_dir

from .account_secrets import AccountError
from .accounts import Accounts
from .host import Deployment
from .jobs import TrustedJobs
from .policy import audit_route_policies, authorize
from .routers import blueprints, execution, horizon, identity, stories, workspaces


STATUS = {
    ErrorCode.NOT_FOUND: 404, ErrorCode.UNAUTHORIZED: 401, ErrorCode.AUTH_EPOCH_EXPIRED: 401,
    ErrorCode.VERSION_CONFLICT: 409, ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.CLAIM_CONFLICT: 409, ErrorCode.INVALID_CONTINUATION: 409,
    ErrorCode.BUDGET_EXCEEDED: 429, ErrorCode.STORAGE_CORRUPT: 500, ErrorCode.INTERNAL_ERROR: 500,
}


async def error_response(request: Request, exc: Exception):
    status = None
    if isinstance(exc, MeanwhileError):
        error = exc
        if error.context.get('forbidden'):
            status = 403
    elif isinstance(exc, (HTTPException, AccountError)):
        status = exc.status_code if isinstance(exc, HTTPException) else exc.status
        code = {404: ErrorCode.NOT_FOUND, 429: ErrorCode.BUDGET_EXCEEDED}.get(status, ErrorCode.SCHEMA_INVALID)
        error = MeanwhileError(code, str(exc.detail))
    elif isinstance(exc, (RequestValidationError, ValidationError)):
        # Invalid inputs can contain passwords or API credentials.
        error = MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid request', context={
            'fields': [list(item['loc']) for item in exc.errors()[:16]]})
    elif isinstance(exc, LockException):
        error = MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'workspace busy')
    else:
        error = MeanwhileError(ErrorCode.INTERNAL_ERROR, 'unexpected server error', written=None)
    return JSONResponse(error.envelope(), status_code=status or STATUS.get(error.code, 422))


def create_app(*, root: Path | None = None, mode: Literal['single', 'multi'] = 'single',
               features: set[str] | None = None, users: dict[str, str] | None = None,
               packs: Path | None = None, disk_quota: int = 1 << 30,
               store_backend: Literal['blobdb', 'sqlite'] = DEFAULT_BACKEND,
               max_idle_workspaces: int = 16, workspace_idle_seconds: float = 300,
               search: SearchPort | None = None, overlay: OverlayAdapterPort | None = None,
               inference: InferencePort | None = None, max_calls: int = 100,
               inference_reasons: frozenset[str] = frozenset()) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        audit_route_policies(app)
        app.state.deployment.start()
        try:
            yield
        finally:
            await to_thread(app.state.deployment.close)

    app = FastAPI(title='Meanwhile', version='2', lifespan=lifespan, redirect_slashes=False,
                  dependencies=[Depends(authorize)], responses={'default': {'model': ErrorEnvelope}})
    root = (root or Path.home() / '.meanwhile-server').resolve()
    app.state.accounts = Accounts(root, mode, users or {})
    app.state.deployment = Deployment(root, packs if packs is not None else packs_dir(), disk_quota, store_backend,
                                      max_idle_workspaces=max_idle_workspaces,
                                      workspace_idle_seconds=workspace_idle_seconds)
    app.state.jobs = TrustedJobs(app.state.deployment, app.state.accounts)
    app.state.features = frozenset(features or ())
    app.state.search, app.state.overlay = search, overlay
    app.state.inference_reasons = frozenset(inference_reasons)
    app.state.orchestration = (OrchestrationService(MeteredInferenceAdapter(inference, max_calls=max_calls))
                               if inference is not None else None)
    for error in (MeanwhileError, HTTPException, AccountError, RequestValidationError,
                  ValidationError, LockException, Exception):
        app.add_exception_handler(error, error_response)
    for router in (identity, workspaces, stories, execution, horizon, blueprints):
        router.register(app)
    audit_route_policies(app)
    return app
