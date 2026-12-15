"""Read-only snapshot extension; none of these declarations are ordinary turn edits."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from domains.lifecycle import Key, Positive, Strict
from property_types import Audience, Importance, Label


Text = Annotated[str, Field(min_length=1, max_length=2048, pattern=r'\S')]
Value = bool | int | Text
Policy = Literal['normal', 'rule_only', 'author_only', 'immutable']


class Draft(Strict):
    intent: Text
    operations: list[dict[str, JsonValue]] = Field(min_length=1, max_length=64)


class StatusSpec(Strict):
    target: Text
    label: Label
    value: Value = True
    min: int | None = None
    max: int | None = None
    note: Text | None = None
    audience: Audience = 'hidden'
    importance: Importance = 'normal'
    policy: Policy = 'author_only'

    @model_validator(mode='after')
    def bounds(self):
        if self.min is not None or self.max is not None:
            if type(self.value) is not int or (self.min is not None and self.value < self.min) or (
                    self.max is not None and self.value > self.max):
                raise ValueError('数值不在状态范围内')
        return self


class Attach(StatusSpec):
    op: Literal['status']
    id: Key
    minutes: Positive | None = None
    turns: Positive | None = None
    stacking: Literal['reject', 'refresh', 'stack'] = 'reject'


class Status(StatusSpec):
    source: Literal['author', 'rule']
    stacks: Positive = 1
    until_minute: Positive | None = None
    until_turn: Positive | None = None
    generation: Positive | None = None


class Lock(Strict):
    target: Text
    field: Text
    value: Value
    policy: Literal['author_only', 'immutable', 'rule_only']


class AuthorState(Strict):
    statuses: dict[Key, Status] = Field(default_factory=dict, max_length=1024)
    avatars: dict[Key, Text | None] = Field(default_factory=dict, max_length=128)
    rules: dict[Key, dict[str, JsonValue]] = Field(default_factory=dict, max_length=128)
    locks: dict[Key, Lock] = Field(default_factory=dict, max_length=256)
    mode: bool = False
