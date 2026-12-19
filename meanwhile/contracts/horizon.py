"""Read-only, caller-scoped guide projections. Authority is never a request field."""
from typing import Any, Literal

from pydantic import Field

from .graph import WorldGraphResult
from .protocol import BudgetLimit, DTO, I64, Permission, U64, Value


class AffordanceRequest(DTO):
    branch: str = 'main'
    at: U64 | None = None
    expected_lock_id: str | None = None
    focus: dict[str, Any] = Field(default_factory=dict)


class HorizonRequest(AffordanceRequest):
    lens: str = 'entry'
    include_graph: bool = False
    budget: BudgetLimit = Field(default_factory=BudgetLimit)


class HorizonCoordinate(DTO):
    workspace: str
    instance_id: str | None
    branch: str
    revision: U64
    lock_id: str
    scopes: list[str]
    caller_scope: Literal['game', 'author', 'collab', 'manage', 'session']
    caller_perms: list[Permission]


class HorizonIdentity(DTO):
    title: str | None
    role: str | None
    rules: list[str]


class UnresolvedFocus(DTO):
    name: str
    type: str
    candidates: list[Value]


class HorizonFocus(DTO):
    bindings: dict[str, Value]
    unresolved: list[UnresolvedFocus]


class LensSummary(DTO):
    id: str
    label: str | None
    summary: str | None


class HorizonView(DTO):
    op: str
    alias: str | None
    label: str | None
    summary: str | None
    complete: bool
    degraded: str | None
    empty: bool
    fields: dict[str, str]
    data: Value


class SkippedView(DTO):
    op: str
    missing_focus: list[str]


class AffordanceSummary(DTO):
    op: str
    alias: str | None
    label: str | None
    summary: str | None
    required_perm: Permission
    perm_ready: bool
    confirm_required: bool
    bound_args: list[str]
    missing_params: list[str]


class HorizonFrame(DTO):
    coordinate: HorizonCoordinate
    identity: HorizonIdentity
    focus: HorizonFocus
    lens: LensSummary
    notes: list[str]
    views: list[HorizonView]
    skipped_views: list[SkippedView]
    graph: WorldGraphResult | None
    lenses: list[LensSummary]
    affordances: list[AffordanceSummary]
    pending_continuations: U64


class AffordanceParam(DTO):
    name: str
    type: str
    required: bool
    description: str | None
    bound_value: Value | None
    enum_values: list[str]
    min: I64 | None
    max: I64 | None


class AffordanceDetail(DTO):
    available: bool
    blocked_reason: str | None
    # The native blocked projection deliberately omits all action metadata.
    op: str | None = None
    alias: str | None = None
    label: str | None = None
    summary: str | None = None
    required_perm: Permission | None = None
    perm_ready: bool | None = None
    confirm_required: bool | None = None
    scope: str | None
    params: list[AffordanceParam]
