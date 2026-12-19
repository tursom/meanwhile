"""Typed wire contracts for the six native operations. No native runtime dependency."""
from __future__ import annotations

from enum import StrEnum
from math import isfinite
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

U32 = Annotated[int, Field(ge=0, lt=2**32)]
U64 = Annotated[int, Field(ge=0, lt=2**64)]
I64 = Annotated[int, Field(ge=-(2**63), lt=2**63)]
Hash32 = Annotated[list[Annotated[int, Field(ge=0, le=255)]], Field(min_length=32, max_length=32)]
Permission = Literal['read', 'write', 'approve', 'author', 'export', 'system_sync']


class ErrorCode(StrEnum):
    NOT_FOUND = 'NOT_FOUND'
    UNAUTHORIZED = 'UNAUTHORIZED'
    AUTH_EPOCH_EXPIRED = 'AUTH_EPOCH_EXPIRED'
    VERSION_CONFLICT = 'VERSION_CONFLICT'
    IDEMPOTENCY_CONFLICT = 'IDEMPOTENCY_CONFLICT'
    SCHEMA_INVALID = 'SCHEMA_INVALID'
    COMPILE_ERROR = 'COMPILE_ERROR'
    CYCLE_DETECTED = 'CYCLE_DETECTED'
    BUDGET_EXCEEDED = 'BUDGET_EXCEEDED'
    CLAIM_CONFLICT = 'CLAIM_CONFLICT'
    EPHEMERAL_WRITE_FORBIDDEN = 'EPHEMERAL_WRITE_FORBIDDEN'
    INVALID_CONTINUATION = 'INVALID_CONTINUATION'
    GUARD_REJECTED = 'GUARD_REJECTED'
    STORAGE_CORRUPT = 'STORAGE_CORRUPT'
    INTERNAL_ERROR = 'INTERNAL_ERROR'


class DTO(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class SourceSpan(DTO):
    pack_id: str
    rule: str
    line: U32
    col: U32


class ErrorDetail(DTO):
    code: ErrorCode = Field(strict=False)
    detail: str
    written: bool | None
    span: SourceSpan | None
    context: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(DTO):
    error: ErrorDetail


class BudgetLimit(DTO):
    max_vm_ops: U64 = 10_000_000
    max_scans: U64 = 1_000_000
    max_hops: U32 = 128
    max_frontier: U32 = 100_000
    max_nodes: U32 = 1_000_000
    max_steps: U32 = 10_000
    max_bytes: U64 = 64 * 1024 * 1024


class ScopeGrant(DTO):
    perms: list[Permission]
    allowed_tags: dict[str, list[str]] | None = None
    hidden_comps: list[U32] = Field(default_factory=list)
    redacted_fields: dict[U32, list[str]] = Field(default_factory=dict)


class AuthorityToken(DTO):
    principal: str
    purpose: Literal['user_query', 'user_write', 'agent_assist', 'background_sync', 'export']
    auth_epoch: U64
    scope_grants: dict[str, ScopeGrant]


class EntityId(DTO):
    kind: Literal['node', 'edge']
    id: str


class Persistent(DTO):
    origin: Literal['persistent'] = 'persistent'
    scope: str
    id: EntityId


class Ephemeral(DTO):
    origin: Literal['ephemeral'] = 'ephemeral'
    overlay: U32
    id: EntityId


EntityRef = Annotated[Persistent | Ephemeral, Field(discriminator='origin')]


def finite_float(value: Any) -> float:
    """JSON numbers include integer tokens; booleans and numeric strings are not numbers."""
    if type(value) not in (int, float):
        raise ValueError('expected numeric float payload')
    try:
        number = float(value)
    except OverflowError:
        raise ValueError('float out of range') from None
    if not isfinite(number):
        raise ValueError('expected finite float')
    return 0.0 if number == 0.0 else number


class Value(DTO):
    """Externally tagged model values, including num-bigint's sign and u32 limbs."""
    t: Literal['null', 'bool', 'int', 'float', 'str', 'decimal', 'rational', 'ref', 'list', 'map']
    v: Any = None

    @model_validator(mode='after')
    def check_payload(self) -> Self:
        if self.t == 'null':
            if self.v is not None:
                raise ValueError('null cannot carry a payload')
        elif self.t == 'float':
            self.v = finite_float(self.v)
        elif self.t in ('decimal', 'rational'):
            def bigint(value: Any) -> int:
                if not isinstance(value, list) or len(value) != 2:
                    raise ValueError('expected sign and digits')
                sign, digits = value
                if type(sign) is not int or sign not in (-1, 0, 1):
                    raise ValueError('invalid sign')
                _limbs.validate_python(digits, strict=True)
                return sign if any(digits) else 0

            if self.t == 'decimal':
                if not isinstance(self.v, dict) or self.v.keys() != {'coeff', 'scale'}:
                    raise ValueError('invalid decimal')
                bigint(self.v['coeff'])
                scale = self.v['scale']
                if type(scale) is not int or not -(2**31) <= scale < 2**31:
                    raise ValueError('invalid decimal scale')
            else:
                if not isinstance(self.v, list) or len(self.v) != 2:
                    raise ValueError('expected numerator and denominator')
                bigint(self.v[0])
                if not bigint(self.v[1]):
                    raise ValueError('zero denominator')
        else:
            self.v = _payloads[self.t].validate_python(self.v, strict=True)
        return self


_limbs = TypeAdapter(list[U32])
_payloads = {name: TypeAdapter(ty) for name, ty in {
    'int': I64, 'bool': bool, 'str': str, 'ref': EntityRef,
    'map': dict[str, Value], 'list': list[Value],
}.items()}


class Node(DTO):
    id: str
    generation: U64
    components: dict[U32, Value]


class Edge(Node):
    src: str
    dst: str
    components: dict[U32, Value] = Field(min_length=1)


class AnchorEdge(DTO):
    edge: Edge
    src_ref: EntityRef
    dst_ref: EntityRef


class EphemeralBatch(DTO):
    overlay_id: U32
    authority_scope: str
    nodes: list[Node] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    anchor_edges: list[AnchorEdge] = Field(default_factory=list)


class CommandCall(DTO):
    action: str
    scope: str
    args: dict[str, Value] = Field(default_factory=dict)


class CommandBatch(DTO):
    request_id: str = Field(min_length=1)
    commands: list[CommandCall] = Field(min_length=1)
    overlays: list[EphemeralBatch] = Field(default_factory=list)
    budget: BudgetLimit = Field(default_factory=BudgetLimit)
    preview: bool = False


class ApplyRequest(DTO):
    branch: str = 'main'
    expected_rev: U64
    token: AuthorityToken
    batch: CommandBatch


class QueryRequest(DTO):
    branch: str = 'main'
    at: U64 | None = None
    token: AuthorityToken
    query: str
    params: dict[str, Value] = Field(default_factory=dict)
    overlays: list[EphemeralBatch] = Field(default_factory=list)
    budget: BudgetLimit = Field(default_factory=BudgetLimit)


class BarrierReplies(DTO):
    kind: Literal['barrier_replies'] = 'barrier_replies'
    replies: dict[str, Value]


class LoadedOverlay(DTO):
    kind: Literal['loaded']
    evidence_ref: str
    batch: EphemeralBatch


class MissingOverlay(DTO):
    kind: Literal['unavailable']
    evidence_ref: str
    reason: str


class Overlays(DTO):
    kind: Literal['overlays']
    chunks: list[Annotated[LoadedOverlay | MissingOverlay, Field(discriminator='kind')]]


class SearchHit(DTO):
    entity: EntityRef
    score_micros: I64


class LoadedSearch(DTO):
    kind: Literal['loaded']
    search_index: str
    indexed_rev: U64
    hits: list[SearchHit]


class MissingSearch(DTO):
    kind: Literal['unavailable']
    search_index: str
    reason: str


class Search(DTO):
    kind: Literal['search']
    chunks: list[Annotated[LoadedSearch | MissingSearch, Field(discriminator='kind')]]


class ResumeRequest(DTO):
    token: AuthorityToken
    continuation: str
    payload: Annotated[BarrierReplies | Overlays | Search, Field(discriminator='kind')]


class DeliveryRecord(DTO):
    delivery_id: str
    target_scope: str
    channel: str
    at_rev: U64
    at_seq: U32
    payload: Value
    provenance_occ_id: str


class BarrierRequest(DTO):
    task_id: str
    target_scope: str
    reason: str
    input_slice: Value


class OverlayRequest(DTO):
    evidence_ref: str
    required_comps: list[str]
    authority_scope: str


class SearchRequest(DTO):
    search_index: str
    query_text: str
    authorized_scopes: list[str]
    snapshot_rev: U64
    limit: U32


class Committed(DTO):
    status: Literal['committed']
    revision: U64
    view_version: Hash32
    replayed: bool
    deliveries: list[DeliveryRecord]
    view_data: Value


class Suspended(DTO):
    status: Literal['suspended']
    continuation: str
    barriers: list[BarrierRequest]
    overlay_requests: list[OverlayRequest]
    search_requests: list[SearchRequest]


class Done(DTO):
    status: Literal['done']
    revision: U64
    view_version: Hash32
    data: Value
    complete: bool
    degraded: str | None


class NeedsOverlay(DTO):
    status: Literal['needs_overlay']
    continuation: str
    requests: list[OverlayRequest]


class NeedsSearch(DTO):
    status: Literal['needs_search']
    continuation: str
    requests: list[SearchRequest]


ApplyOutcome = Annotated[Committed | Suspended, Field(discriminator='status')]
QueryOutcome = Annotated[Done | NeedsOverlay | NeedsSearch, Field(discriminator='status')]


class BridgeSpec(DTO):
    id: str
    from_scope: str
    to_scope: str
    channel: str
    allowed_fields: list[str]


InitialComponents = dict[str, dict[str, Value]]


class InitialEdge(DTO):
    src: str
    dst: str
    components: InitialComponents = Field(min_length=1)


class InitialBinding(DTO):
    facet: str
    scope: str
    owner: str
    nodes: dict[str, str] = Field(min_length=1)


class StoreOptions(DTO):
    docs: list[dict[str, Any]] = Field(default_factory=list)
    # None opens the legacy single-lock format. An empty list is a real empty genesis lock.
    roots: list[str] | None = None
    bridges: list[BridgeSpec] = Field(default_factory=list)
    initial_nodes: dict[str, list[str]] = Field(default_factory=dict)
    initial_components: dict[str, dict[str, InitialComponents]] = Field(default_factory=dict)
    initial_edges: dict[str, dict[str, InitialEdge]] = Field(default_factory=dict)
    initial_bindings: dict[str, InitialBinding] = Field(default_factory=dict)
    binding_keys: list[str] = Field(default_factory=list)


class ComponentInfo(DTO):
    id: U32
    definition: dict[str, Any] = Field(alias='schema')


class ActionInfo(DTO):
    params: dict[str, str]
    required_perm: Permission


class Operations(DTO):
    actions: dict[str, ActionInfo]
    queries: dict[str, dict[str, str]]


class EnumInfo(DTO):
    open: bool
    values: list[str]


class GuideFocus(DTO):
    type: str
    default: Any = Field(None, exclude_if=lambda v: v is None)
    from_query: str | None = Field(None, exclude_if=lambda v: v is None)


class GuideLabels(DTO):
    actions: dict[str, str]
    queries: dict[str, str]
    components: dict[str, str]
    lenses: dict[str, str]


class GuideSummary(DTO):
    titles: dict[str, str]
    focus: dict[str, GuideFocus]
    action_aliases: dict[str, str]
    query_aliases: dict[str, str]
    labels: GuideLabels


class CompiledSummary(DTO):
    pack_digest: Hash32
    guide: GuideSummary | None = Field(None, exclude_if=lambda v: v is None)
    enums: dict[str, EnumInfo] = Field(default_factory=dict, exclude_if=lambda v: not v)
    schemas: dict[str, ComponentInfo]
    ops: Operations
    views: dict[str, dict[str, str]]


class ListBranches(DTO):
    cmd: Literal['list_branches']


class CreateBranch(DTO):
    cmd: Literal['create_branch']
    name: str
    from_branch: str
    at: U64 | None = None


class SwitchBranch(DTO):
    cmd: Literal['switch_branch']
    name: str


class Tag(DTO):
    cmd: Literal['tag']
    name: str
    branch: str
    at: U64 | None = None


class Undo(DTO):
    cmd: Literal['undo']
    branch: str
    expected_rev: U64


class Timeline(DTO):
    cmd: Literal['timeline']
    branch: str
    cursor: str | None = None
    limit: U32


class Diff(DTO):
    cmd: Literal['diff']
    from_revision: U64 = Field(alias='from')
    to: U64
    authorized_scopes: list[str]


class Copy(DTO):
    cmd: Literal['copy']
    target_uri: str
    branch: str
    at: U64 | None = None


class Archive(DTO):
    cmd: Literal['archive']
    archive_path: str


class Restore(DTO):
    cmd: Literal['restore']
    archive_path: str
    target_uri: str


ManageCommand = Annotated[
    ListBranches | CreateBranch | SwitchBranch | Tag | Undo | Timeline | Diff | Copy | Archive | Restore,
    Field(discriminator='cmd'),
]
