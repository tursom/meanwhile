"""Closed data contracts shared by the view compiler, story YAML and author SDK."""

from typing import Annotated, Literal

from pydantic import Field

from narrative import Format, Style
from property_types import Importance, Label
from type_system.registry import Alias, Namespace, Qualified, Strict, Version


class Renderer(Strict):
    accepts: Qualified
    base: Literal['ui.Progress', 'ui.Text', 'ui.Badge', 'ui.Money', 'ui.Quote', 'ui.Percentage']
    width: int = Field(default=10, ge=1, le=32)
    filled: str = Field(default='█', min_length=1, max_length=1, pattern=r'^\S$')
    empty: str = Field(default='░', min_length=1, max_length=1, pattern=r'^\S$')


FieldPath = Annotated[str, Field(max_length=132, pattern=r'^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*$')]


class Binding(Strict):
    field: FieldPath
    fallback: FieldPath | None = None
    renderer: Qualified | None = None
    label: bool | Label = True
    below: int | None = None


class Include(Strict):
    widget: Qualified
    repeat: Literal['visible_others'] | None = None


class Header(Strict):
    widget: Literal['ui.SceneHeader']
    title: Label | None = None
    fields: list[Literal['location', 'day', 'clock', 'weekday', 'weather', 'occasion']] = Field(
        default=['location', 'day', 'clock', 'weekday', 'occasion', 'weather'], min_length=1, max_length=6)


class Narration(Strict):
    widget: Literal['ui.Narration']
    style: Style = 'novel'


class Effects(Strict):
    widget: Literal['ui.Effects']
    importance: list[Importance] = ['critical', 'high', 'normal']
    limit: int = Field(default=6, ge=1, le=24)


class Slot(Strict):
    slot: Alias


class Name(Strict):
    widget: Literal['ui.Name']
    title: Label | None = None


class Divider(Strict):
    widget: Literal['ui.Divider']


Element = Binding | Slot | Name | Narration | Header | Divider | Effects | Include


class Widget(Strict):
    layout: Literal['ui.Column', 'ui.Row', 'ui.Lines', 'ui.Quote'] = 'ui.Column'
    children: list[Element] = Field(min_length=1, max_length=32)


class LocalWidget(Strict):
    """Only bindings on the observer, no template, slot creation or repeated content."""
    slot: Alias
    children: list[Binding] = Field(min_length=1, max_length=8)


class Library(Strict):
    widgets: dict[Qualified, Widget] = Field(default_factory=dict, max_length=64)
    renderers: dict[Qualified, Renderer] = Field(default_factory=dict, max_length=64)
    blocks: dict[Qualified, Format] = Field(default_factory=dict, max_length=64)


class Package(Strict):
    ir: Literal['story.views/1']
    id: Namespace
    version: Version
    requires: dict[Namespace, Version] = Field(default_factory=dict, max_length=16)
    requires_types: dict[Namespace, Version] = Field(default_factory=dict, max_length=16)
    definitions: Library


class Views(Library):
    turn: Widget | None = None


DEFAULT = Views.model_validate({
    'widgets': {'ui.Person': {'layout': 'ui.Lines', 'children': [
        {'widget': 'ui.Name'}, {'field': 'pose', 'label': False}, {'field': 'cash'}]}},
    'turn': {'children': [{'widget': 'ui.SceneHeader'}, {'widget': 'ui.Narration'}, {'widget': 'ui.Divider'},
                          {'widget': 'ui.Person'}, {'widget': 'ui.Person', 'repeat': 'visible_others'},
                          {'slot': 'effects'}, {'widget': 'ui.Effects'}]},
})
