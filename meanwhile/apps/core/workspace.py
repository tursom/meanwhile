from hashlib import sha256
import json
from typing import Any

from pydantic import TypeAdapter

from meanwhile.apps.ports import EnginePort
from meanwhile.contracts import (
    ApplyRequest, ErrorCode, ErrorEnvelope, ManageCommand, QueryRequest, ResumeRequest,
)


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value: Any) -> str:
    return 'sha256:' + sha256(canonical(value)).hexdigest()


class MeanwhileError(Exception):
    def __init__(self, code: ErrorCode, detail: str, *, written: bool | None = False,
                 span=None, context=None):
        super().__init__(detail)
        self.code, self.detail, self.written = code, detail, written
        self.span, self.context = span, context or {}

    def envelope(self) -> dict:
        return ErrorEnvelope(error=vars(self)).model_dump(mode='json')


management = TypeAdapter(ManageCommand)


class WorkspaceService:
    def __init__(self, engine: EnginePort):
        self.engine = engine

    def apply(self, workspace_id: str, req: ApplyRequest) -> dict:
        return self.engine.apply(workspace_id, req.model_dump(by_alias=True))

    def query(self, workspace_id: str, req: QueryRequest) -> dict:
        return self.engine.query(workspace_id, req.model_dump(by_alias=True))

    def resume(self, workspace_id: str, req: ResumeRequest) -> dict:
        return self.engine.resume(workspace_id, req.model_dump(by_alias=True))

    def manage(self, workspace_id: str, cmd: ManageCommand) -> dict:
        return self.engine.manage(workspace_id, cmd.model_dump(by_alias=True))

    def branches(self, workspace_id: str) -> dict:
        return self.manage(workspace_id, management.validate_python({'cmd': 'list_branches'}))

    def head(self, workspace_id: str, branch: str) -> int:
        try:
            return self.branches(workspace_id)['branches'][branch]
        except KeyError:
            raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown branch') from None

    def require_revision(self, workspace_id: str, branch: str, expected_rev: int) -> None:
        if self.head(workspace_id, branch) != expected_rev:
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'branch advanced')
