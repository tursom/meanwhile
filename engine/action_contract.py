"""Public requests and engine-only receipts for atomic graph rewrites."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from type_system.registry import Alias, Qualified


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


ActionId = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
Ref = Annotated[str, Field(min_length=1, max_length=256)]
Generation = Annotated[int, Field(gt=0, le=2**53 - 1)]


class Action(Strict):
    id: ActionId
    type: Qualified
    roles: dict[Alias, Ref] = Field(default_factory=dict, max_length=16)
    expected_generations: dict[Alias, Generation] = Field(default_factory=dict, max_length=16, exclude_if=lambda v: not v)
    params: dict[Alias, JsonValue] = Field(default_factory=dict, max_length=32)


class Outcome(Strict):
    id: Ref
    type: Qualified
    at: int = Field(ge=0)
    roles: dict[Alias, Ref]
    generations: dict[Alias, Generation] = Field(default_factory=dict, max_length=16)
    params: dict[Alias, JsonValue]
    captured: dict[str, JsonValue]
    effects: list[dict[str, JsonValue]] = Field(max_length=64)


class Rewrites(Strict):
    constraints: dict[Qualified, dict[str, JsonValue]] = Field(default_factory=dict, max_length=128)
    quantities: dict[Qualified, dict[str, JsonValue]] = Field(default_factory=dict, max_length=64)
    transforms: dict[Qualified, dict[str, JsonValue]] = Field(default_factory=dict, max_length=128)
    ledgers: dict[Qualified, dict[str, JsonValue]] = Field(default_factory=dict, max_length=64)
    scheduled: list[Qualified] = Field(default_factory=list, max_length=128)
    projections: dict[Qualified, JsonValue] = Field(default_factory=dict, max_length=128)


Actions = Annotated[list[Action], Field(max_length=32)]
