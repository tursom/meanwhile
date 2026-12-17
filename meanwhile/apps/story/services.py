"""Story operations on a host-selected workspace and authority token."""
import hmac

from meanwhile.apps.core import MeanwhileError, WorkspaceService, digest
from meanwhile.contracts import ApplyRequest, ErrorCode, QueryRequest
from meanwhile.contracts.protocol import Committed


def _preview(req: ApplyRequest) -> ApplyRequest:
    return req.model_copy(update={'batch': req.batch.model_copy(update={'preview': True})})


class PlayService:
    def __init__(self, workspaces: WorkspaceService):
        self.workspaces = workspaces

    def context(self, id: str, req: QueryRequest) -> dict:
        return self.workspaces.query(id, req)

    def turn(self, id: str, req: ApplyRequest) -> dict:
        # Rust enforces the action's required permission, but only the host
        # knows whether the player confirmed an authoring request.
        if not req.batch.preview:
            for command in req.batch.commands:
                grant = req.token.scope_grants.get(command.scope)
                if grant and 'author' in grant.perms:
                    raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'use a play token without author permission')
        return self.workspaces.apply(id, req)

    def verify(self, id: str, req: ApplyRequest) -> dict:
        return self.workspaces.apply(id, _preview(req))


class CastingService:
    """The host resolves the story short name to its template workspace."""

    def __init__(self, workspaces: WorkspaceService):
        self.workspaces = workspaces

    def form(self, id: str, req: QueryRequest) -> dict:
        return self.workspaces.query(id, req)

    def preview(self, id: str, req: ApplyRequest) -> dict:
        return self.workspaces.apply(id, _preview(req))


class AuthorService:
    """Bind confirmation to one exact write. The host obtains human confirmation."""

    def __init__(self, workspaces: WorkspaceService, secret: bytes):
        if not isinstance(secret, bytes) or not secret:
            raise ValueError('an approval signing key is required')
        self.workspaces = workspaces
        self._secret = secret

    @staticmethod
    def _authorize(req: ApplyRequest) -> None:
        token = req.token
        if not token.principal.strip() or token.purpose != 'user_write':
            raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'authoring requires a user write token')
        for command in req.batch.commands:
            grant = token.scope_grants.get(command.scope)
            if grant is None or 'author' not in grant.perms:
                raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'author permission required in every target scope')

    def _approval(self, id: str, req: ApplyRequest) -> str:
        # The preview flag is the only difference between simulation and execution.
        # Cover the full token (including redactions), overlays, budget and request ID.
        fingerprint = digest({'workspace_id': id, 'request': req.model_dump(mode='json', by_alias=True)})
        message = b'meanwhile.v2.story.author\0' + fingerprint.encode('ascii')
        return 'hmac-sha256:' + hmac.digest(self._secret, message, 'sha256').hex()

    def preview(self, id: str, req: ApplyRequest) -> dict:
        draft = _preview(req.model_copy(deep=True))
        self._authorize(draft)
        result = self.workspaces.apply(id, draft)
        if result['status'] != 'committed':
            raise MeanwhileError(ErrorCode.GUARD_REJECTED, '创世预演遇到屏障，已终止且未写入。无法续算或审批，请调整草稿后重新预演。')
        receipt = Committed.model_validate(result)
        if receipt.replayed or receipt.revision != draft.expected_rev:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'preview revision changed')
        return {'preview': result, 'approval': self._approval(id, draft)}

    def apply(self, id: str, req: ApplyRequest, approval: str) -> dict:
        draft = _preview(req.model_copy(deep=True))
        self._authorize(draft)
        expected = self._approval(id, draft)
        if not isinstance(approval, str) or not approval.isascii() or not hmac.compare_digest(approval, expected):
            raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'invalid author approval')
        draft.batch.preview = False
        result = self.workspaces.apply(id, draft)
        if result.get('status') != 'committed':
            raise MeanwhileError(ErrorCode.GUARD_REJECTED, '创世操作已终止，无法追加屏障回复。请重新预演。')
        return result
