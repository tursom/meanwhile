"""Wire contracts for bounded, permission-redacted world graph inspection and editing."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from .protocol import DTO, EntityRef, U64, Value


class WorldGraphQuery(DTO):
    branch: str = 'main'
    at: U64 | None = None
    expected_lock_id: str | None = None
    scope: str | None = None
    seeds: list[EntityRef] = Field(default_factory=list)
    hops: int = Field(0, ge=0, le=4)
    include_isolated: bool = True
    node_comps: list[str] = Field(default_factory=list)
    exclude_node_comps: list[str] = Field(default_factory=list)
    edge_comps: list[str] = Field(default_factory=list)
    exclude_edge_comps: list[str] = Field(default_factory=list)
    search: str | None = None
    max_nodes: int = Field(200, ge=1, le=1000)
    max_edges: int = Field(500, ge=1, le=2000)


class WorldGraphNode(DTO):
    id: EntityRef
    comps: list[str]
    props: dict[str, dict[str, Value]]
    degree: int = Field(ge=0)


class WorldGraphEdge(DTO):
    id: EntityRef
    src: EntityRef
    dst: EntityRef
    comps: list[str]
    props: dict[str, dict[str, Value]]


class WorldGraphResult(DTO):
    branch: str
    revision: U64
    lock_id: str | None = None
    nodes: list[WorldGraphNode]
    edges: list[WorldGraphEdge]
    node_comps: list[str]
    edge_comps: list[str]
    truncated: bool
    omitted_nodes: int = Field(0, ge=0)
    omitted_edges: int = Field(0, ge=0)


class GraphCreateNodeOp(DTO):
    op: Literal['create_node']
    scope: str
    id: str = Field(min_length=1)
    components: dict[str, dict[str, Value]] = Field(default_factory=dict)


class GraphDeleteNodeOp(DTO):
    op: Literal['delete_node']
    scope: str
    id: str = Field(min_length=1)
    cascade_edges: bool = False


class GraphCreateEdgeOp(DTO):
    op: Literal['create_edge']
    scope: str
    id: str = Field(min_length=1)
    src: str = Field(min_length=1)
    dst: str = Field(min_length=1)
    components: dict[str, dict[str, Value]] = Field(min_length=1)


class GraphDeleteEdgeOp(DTO):
    op: Literal['delete_edge']
    scope: str
    id: str = Field(min_length=1)


class GraphSetComponentOp(DTO):
    op: Literal['set_component']
    target: EntityRef
    comp: str = Field(min_length=1)
    fields: dict[str, Value] = Field(default_factory=dict)


class GraphRemoveComponentOp(DTO):
    op: Literal['remove_component']
    target: EntityRef
    comp: str = Field(min_length=1)


GraphEditOp = Annotated[
    GraphCreateNodeOp
    | GraphDeleteNodeOp
    | GraphCreateEdgeOp
    | GraphDeleteEdgeOp
    | GraphSetComponentOp
    | GraphRemoveComponentOp,
    Field(discriminator='op'),
]


class GraphEditRequest(DTO):
    branch: str = 'main'
    expected_rev: U64
    expected_lock_id: str | None = None
    request_id: str = Field(min_length=1)
    ops: list[GraphEditOp] = Field(min_length=1, max_length=256)


class GraphEditResult(DTO):
    branch: str
    revision: U64
    lock_id: str | None = None
    replayed: bool
    applied_ops: int = Field(ge=0)
    deleted_edges: list[EntityRef] = Field(default_factory=list)
