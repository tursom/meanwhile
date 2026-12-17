from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.contracts import ApplyRequest, ErrorCode

from .impact import ImpactQueryService

__all__ = ['ChangeService', 'ImpactQueryService', 'ReviewService']


class _SubmissionService:
    def __init__(self, workspaces: WorkspaceService):
        self.workspaces = workspaces

    def submit(self, id: str, req: ApplyRequest) -> dict:
        if not req.batch.preview:
            for command in req.batch.commands:
                grant = req.token.scope_grants.get(command.scope)
                if grant and 'author' in grant.perms:
                    raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'use a collab token without author permission')
        return self.workspaces.apply(id, req)


class ChangeService(_SubmissionService):
    """Submit a proposed change using its pack-defined action."""


class ReviewService(_SubmissionService):
    """Return any review barriers intact for explicit resolution by the host."""