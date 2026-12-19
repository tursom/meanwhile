"""Studio source contracts. Missing keys must remain absent, including in nested presets."""
from math import isfinite
import re
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, ConfigDict, Field, model_validator, with_config

from .protocol import DTO, U64, finite_float

MAX_SOURCE_BYTES = 512 * 1024
MAX_VIEW_MANIFEST_BYTES = 32 * 1024
MAX_VIEW_HTML_BYTES = 512 * 1024
MAX_SOURCE_NODES = 20000
MAX_SOURCE_DEPTH = 32
RESERVED = {'scope', 'branch', 'revision', 'selection', 'row'}
# The same sparse source is read and written. Keep one schema even for recursive
# layout references (rather than separate, identical Input/Output definitions).
_SOURCE_CONFIG = ConfigDict(extra='forbid', strict=True, json_schema_mode_override='validation')


def _local(name: str) -> str:
    if ':' in name or name.startswith('builtin.'):
        raise ValueError('reserved or qualified identifier')
    return name


def _variable(name: str) -> str:
    if name in RESERVED or not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', name):
        raise ValueError('reserved variable')
    return name


def _name(name: str) -> str:
    if not name.strip() or name == '__proto__':
        raise ValueError('reserved name')
    return name


def _reference(value: str) -> str:
    if value not in ('builtin.atlas', 'builtin.raw_workbench', 'builtin.world_graph'):
        parts = value.split(':')
        if len(parts) > 2 or any(not part.strip() for part in parts):
            raise ValueError('invalid qualified reference')
        for part in parts:
            _local(_name(part))
    return value


def _binding(mode):
    def check(value):
        if isinstance(value, str) and '$' in value:
            if mode == 'row' and re.fullmatch(r'\$row\.[a-zA-Z_][a-zA-Z_0-9]*', value):
                return value
            if mode == 'static' or value == '$row' or not re.fullmatch(r'\$[a-zA-Z_][a-zA-Z_0-9]*', value):
                raise ValueError('invalid binding')
        return value
    return AfterValidator(check)


def _view_id(value: str) -> str:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}', value) or '..' in value:
        raise ValueError('invalid view identifier')
    return value


# A pattern on the key type would emit patternProperties instead of a typed
# additionalProperties map in the generated HTTP client.
Name = Annotated[str, Field(min_length=1, max_length=128), AfterValidator(_name)]
Reference = Annotated[Name, AfterValidator(_reference)]
Local = Annotated[Name, AfterValidator(_local)]
Variable = Annotated[Name, AfterValidator(_variable)]
ViewId = Annotated[str, Field(min_length=1, max_length=64), AfterValidator(_view_id)]
Bindings = dict[Name, Annotated[Any, _binding('normal')]]
RowBindings = dict[Name, Annotated[Any, _binding('row')]]
Positive = Annotated[int, Field(gt=0)]


class QuerySource(TypedDict):
    op: Name
    params: NotRequired[Bindings]


class OptionsSource(QuerySource):
    value_field: Name
    label_field: NotRequired[str]


class ModuleSource(QuerySource):
    auto_run: NotRequired[bool]


class VariableSpec(TypedDict):
    label: str
    type: Literal['ref(node)', 'ref(edge)', 'int', 'float', 'str', 'bool']
    default: NotRequired[str | int | float | bool]
    placeholder: NotRequired[str]
    options_from: NotRequired[OptionsSource]

    @model_validator(mode='after')
    def check_default(self):
        kind = self['type']
        if 'default' in self:
            value = self['default']
            if kind == 'float':
                self['default'] = finite_float(value)
            elif type(value) is not {'int': int, 'bool': bool}.get(kind, str) or (
                    kind.startswith('ref(') and not value.strip()):
                raise ValueError('variable default type mismatch')
        return self


class ActionPreset(TypedDict):
    op: Name
    label: NotRequired[str]
    defaults: NotRequired[Bindings]
    hidden_params: NotRequired[list[Name]]


class OpenPageAction(TypedDict):
    page: Reference
    bind: NotRequired[RowBindings]


class FieldSpec(TypedDict):
    field: Name
    label: NotRequired[str]
    click_set_var: NotRequired[Variable]
    click_open_page: NotRequired[OpenPageAction]

    @model_validator(mode='after')
    def exclusive(self):
        if 'click_set_var' in self and 'click_open_page' in self:
            raise ValueError('ambiguous click action')
        return self


class RowAction(TypedDict):
    label: str
    action: Reference | ActionPreset
    bind: NotRequired[RowBindings]


class StatViz(TypedDict):
    type: Literal['stat']
    field: Name
    unit: NotRequired[str]
    empty_text: NotRequired[str]


class KvViz(TypedDict):
    type: Literal['kv']
    fields: NotRequired[list[FieldSpec]]


class TableViz(TypedDict):
    type: Literal['table']
    columns: list[FieldSpec]
    row_actions: NotRequired[list[RowAction]]
    empty_text: NotRequired[str]


class FeedViz(TypedDict):
    type: Literal['feed']
    text_field: Name
    title_field: NotRequired[Name]
    meta_fields: NotRequired[list[Name]]


class RawViz(TypedDict):
    type: Literal['raw']


class GraphViz(TypedDict):
    type: Literal['graph']
    source_field: Name
    target_field: Name
    label_field: NotRequired[Name]
    group_field: NotRequired[Name]
    click_set_var: NotRequired[Variable]
    click_open_page: NotRequired[OpenPageAction]
    empty_text: NotRequired[str]

    @model_validator(mode='after')
    def exclusive(self):
        if 'click_set_var' in self and 'click_open_page' in self:
            raise ValueError('ambiguous click action')
        return self


class DagViz(TypedDict):
    type: Literal['dag']
    id_field: Name
    parent_field: Name
    label_field: NotRequired[Name]
    branch_field: NotRequired[Name]
    chips_field: NotRequired[Name]
    meta_fields: NotRequired[list[Name]]
    click_set_var: NotRequired[Variable]
    click_open_page: NotRequired[OpenPageAction]
    empty_text: NotRequired[str]

    @model_validator(mode='after')
    def exclusive(self):
        if 'click_set_var' in self and 'click_open_page' in self:
            raise ValueError('ambiguous click action')
        return self


class ModuleBase(TypedDict):
    title: str
    size: NotRequired[Literal['auto', 'sm', 'md', 'lg']]


class QueryModule(ModuleBase):
    kind: Literal['query']
    source: ModuleSource
    viz: Annotated[StatViz | KvViz | TableViz | FeedViz | RawViz | GraphViz | DagViz, Field(discriminator='type')]


class FormModule(ModuleBase):
    kind: Literal['form']
    action: Reference | ActionPreset


class CustomModule(ModuleBase):
    kind: Literal['custom']
    view: ViewId
    sources: NotRequired[dict[Local, ModuleSource]]
    params: NotRequired[Bindings]
    actions: NotRequired[dict[Local, Reference | ActionPreset]]


class WorldGraphFilter(TypedDict, total=False):
    node_comps: list[Name]
    exclude_node_comps: list[Name]
    edge_comps: list[Name]
    exclude_edge_comps: list[Name]
    include_isolated: bool
    hops: Annotated[int, Field(ge=0, le=4)]
    seed: Annotated[Any, _binding('normal')]
    search: str
    max_nodes: Annotated[int, Field(ge=1, le=1000)]
    max_edges: Annotated[int, Field(ge=1, le=2000)]


class WorldGraphDisplay(TypedDict, total=False):
    label_fields: list[Name]
    group_by: Name
    edge_label_field: Name
    layout: Literal['force', 'layered']
    show_controls: bool
    lock_filters: bool


class WorldGraphModule(ModuleBase):
    kind: Literal['world_graph']
    filter: NotRequired[WorldGraphFilter]
    display: NotRequired[WorldGraphDisplay]
    click_set_var: NotRequired[Variable]
    click_open_page: NotRequired[OpenPageAction]

    @model_validator(mode='after')
    def exclusive(self):
        if 'click_set_var' in self and 'click_open_page' in self:
            raise ValueError('ambiguous click action')
        return self


ModuleSpec = Annotated[QueryModule | FormModule | CustomModule | WorldGraphModule, Field(discriminator='kind')]


class LayoutItem(TypedDict):
    # Decorations belong to the parent grid/tabs, not the child container.
    span: NotRequired[Positive]
    title: NotRequired[str]


class ModuleItem(LayoutItem):
    module: Reference | ModuleSpec


@with_config(_SOURCE_CONFIG)
class Container(LayoutItem):
    children: list['LayoutNode | ModuleItem']


class Grid(Container):
    type: Literal['grid']
    columns: NotRequired[Positive]


class Split(Container):
    type: Literal['split']
    direction: Literal['horizontal', 'vertical']
    ratios: NotRequired[list[Annotated[int | float, Field(gt=0)]]]
    resizable: NotRequired[bool]


class Stack(Container):
    type: Literal['stack']
    gap: NotRequired[Literal['sm', 'md']]


class Tabs(Container):
    type: Literal['tabs']


LayoutNode = Annotated[Grid | Split | Stack | Tabs, Field(discriminator='type')]


def _layout(item, parent=None, depth=0):
    if ('title' in item) != (parent is not None and parent['type'] == 'tabs'):
        raise ValueError('only tabs children require titles')
    if 'span' in item and (not parent or parent['type'] != 'grid' or item['span'] > parent.get('columns', 12)):
        raise ValueError('invalid grid span')
    if 'module' in item:
        return
    if depth >= 3 or not item['children']:
        raise ValueError('empty or excessively nested layout')
    if 'ratios' in item and len(item['ratios']) != len(item['children']):
        raise ValueError('split ratios must match children')
    for child in item['children']:
        _layout(child, item, depth + 1)


class BuiltinPage(TypedDict):
    title: str
    builtin: Literal['builtin.atlas', 'builtin.raw_workbench', 'builtin.world_graph']


class LayoutPage(TypedDict):
    title: str
    layout: LayoutNode
    title_template: NotRequired[str]
    params: NotRequired[dict[Variable, VariableSpec]]
    toolbar: NotRequired[list[Reference]]
    fit: NotRequired[Literal['scroll', 'fill']]

    @model_validator(mode='after')
    def check_page(self):
        _layout(self['layout'])
        for name in re.findall(r'\$([a-zA-Z_][a-zA-Z_0-9]*)', self.get('title_template', '')):
            if name not in self.get('params', {}):
                raise ValueError('unknown title parameter')
        return self


class DefaultTabSpec(TypedDict):
    page: Reference
    params: NotRequired[dict[Name, Annotated[Any, _binding('static')]]]
    pinned: NotRequired[bool]


class StudioWorkspace(TypedDict):
    pages: dict[Local, BuiltinPage | LayoutPage]
    default_tabs: list[DefaultTabSpec]


class ToolWindow(TypedDict):
    default_dock: Literal['left', 'right', 'bottom', 'hidden']


class BuiltinWindow(ToolWindow):
    id: Name
    builtin: Literal['builtin.variables', 'builtin.atlas_dir', 'builtin.inspector', 'builtin.action_runner',
                     'builtin.resume', 'builtin.receipts', 'builtin.timeline', 'builtin.raw_workbench']

    @model_validator(mode='after')
    def same_id(self):
        if self['id'] != self['builtin']:
            raise ValueError('cannot rebind a builtin window')
        return self


class ModuleWindow(ToolWindow):
    id: Local
    title: NotRequired[str]
    icon: NotRequired[str]
    module: Reference | ModuleSpec


class StudioLabels(TypedDict, total=False):
    ops: dict[Name, str]
    params: dict[Name, str]


def _json_tree(value, depth=0, *, binary64=False):
    """Bound arbitrary literal bindings too; never coerce YAML objects or lossy JS numbers."""
    if depth > MAX_SOURCE_DEPTH:
        raise ValueError('source too deep')
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError('invalid JSON key')
        # Only explicitly typed floats may exceed the portable integer range.
        count = 1
        for key, child in value.items():
            as_float = ((key == 'v' and value.get('t') == 'float') or
                        (key == 'default' and value.get('type') == 'float'))
            count += _json_tree(key, depth + 1) + _json_tree(child, depth + 1, binary64=as_float)
        return count
    if isinstance(value, list):
        return 1 + sum(_json_tree(v, depth + 1) for v in value)
    if isinstance(value, str):
        value.encode('utf8')
    elif isinstance(value, (float, int)):
        if binary64:
            finite_float(value)
        elif not -(2**53) < value < 2**53 or not isfinite(value):
            raise ValueError('unsafe number')
    elif value is not None:
        raise ValueError('not JSON')
    return 1


@with_config(_SOURCE_CONFIG)
class StudioConfig(TypedDict):
    format: Literal['meanwhile.studio/1']
    id: Local
    title: NotRequired[str]
    match_packs: NotRequired[list[Name]]
    order: NotRequired[int | float]
    variables: NotRequired[dict[Variable, VariableSpec]]
    labels: NotRequired[StudioLabels]
    actions: NotRequired[dict[Local, ActionPreset]]
    modules: NotRequired[dict[Local, ModuleSpec]]
    tool_windows: NotRequired[list[BuiltinWindow | ModuleWindow]]
    workspace: StudioWorkspace

    @model_validator(mode='before')
    @classmethod
    def bounded(cls, value):
        if _json_tree(value) > MAX_SOURCE_NODES:
            raise ValueError('too many source nodes')
        return value

    @model_validator(mode='after')
    def unique_windows(self):
        windows = self.get('tool_windows', [])
        if len({item['id'] for item in windows}) != len(windows):
            raise ValueError('duplicate tool window')
        return self


class StudioConfigUpdate(DTO):
    branch: Name
    expected_lock_id: Name
    expected_config_revision: Name
    config: StudioConfig | None


class StudioViewManifest(DTO):
    format: Literal['meanwhile.studio.view/1']
    id: ViewId
    title: str = Field(min_length=1, max_length=128)
    description: str = Field(default='', max_length=512)
    match_packs: list[Name] = Field(min_length=1, max_length=32)
    allowed_queries: list[Name] = Field(default_factory=list, max_length=64)
    allowed_actions: list[Name] = Field(default_factory=list, max_length=64)
    height: int = Field(default=380, ge=120, le=1200)


class StudioViewSummary(DTO):
    id: ViewId
    title: str
    description: str
    match_packs: list[Name]
    allowed_queries: list[Name]
    allowed_actions: list[Name]
    height: int
    sha256: str
    size_bytes: int


class StudioViewBundle(DTO):
    manifest: StudioViewSummary
    html: str


class StudioConfigResult(DTO):
    instance_id: str | None
    branch: str
    at: U64
    lock_id: str
    config_revision: str
    source: Literal['custom', 'composed', 'fallback']
    configs: list[StudioConfig]
    views: list[StudioViewSummary] = Field(default_factory=list)
    warnings: list[str]
