"""Closed declarative studio/workbench layout contracts shared by content packages and Studio."""

from __future__ import annotations

from graphlib import TopologicalSorter
from typing import Annotated, Literal

from pydantic import Field, model_validator

from property_types import Label
from type_system.registry import Alias, Namespace, Qualified, Strict, Version


ModeId = Literal['play', 'director', 'author']
BuiltinTab = Literal[
    'composer', 'map', 'relations', 'graph', 'perspective', 'timeline',
    'operations', 'simulation', 'assistant', 'query', 'json', 'maintenance',
]
FieldPath = Annotated[str, Field(max_length=132, pattern=r'^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*$')]
KeyStr = Annotated[str, Field(min_length=1, max_length=80)]


class ModeSpec(Strict):
    id: ModeId
    label: Label | None = None
    enabled: bool = True


class ComposerSpec(Strict):
    kind: Literal['narrative', 'proposal', 'readonly'] = 'narrative'
    tab_label: Label | None = None
    input_label: Label | None = None
    body_label: Label | None = None
    show_header: bool = True
    show_panel: bool = True
    show_minutes: bool = True


class WorkspaceSpec(Strict):
    title: Label | None = None
    modes: list[ModeSpec] = Field(default_factory=list, max_length=3)
    default_mode: ModeId | None = None
    composer: ComposerSpec | None = None
    tabs: list[BuiltinTab] = Field(default_factory=list, max_length=16)
    tab_labels: dict[BuiltinTab, Label] = Field(default_factory=dict, max_length=16)

    @model_validator(mode='after')
    def check(self):
        mode_ids = [m.id for m in self.modes]
        if len(mode_ids) != len(set(mode_ids)):
            raise ValueError('workspace.modes 不能重复声明模式')
        if self.default_mode and mode_ids:
            enabled = {m.id for m in self.modes if m.enabled}
            if self.default_mode not in enabled:
                raise ValueError('workspace.default_mode 必须是已启用的模式')
        if len(self.tabs) != len(set(self.tabs)):
            raise ValueError('workspace.tabs 不能重复')
        return self


class OutlineRule(Strict):
    group: KeyStr
    label: Label | None = None
    order: int | None = Field(default=None, ge=-1000, le=1000)
    collapsed: bool | None = None
    hidden: bool = False
    title_field: FieldPath | None = None
    subtitle_field: FieldPath | None = None


class WhenSpec(Strict):
    has_type: Qualified | None = None
    has_collection: KeyStr | None = None

    @model_validator(mode='after')
    def check(self):
        if self.has_type is None and self.has_collection is None:
            raise ValueError('when 至少需要一个条件')
        return self


class ColumnSpec(Strict):
    field: FieldPath
    label: Label
    format: Literal['text', 'badge', 'ref', 'boolean', 'number'] = 'text'


class TablePanel(Strict):
    kind: Literal['collection_table']
    id: Qualified
    label: Label
    collection: KeyStr
    types: list[Qualified] = Field(default_factory=list, max_length=16)
    columns: list[ColumnSpec] = Field(min_length=1, max_length=12)
    order: int = Field(default=0, ge=-1000, le=1000)
    when: WhenSpec | None = None


class MarkdownPanel(Strict):
    kind: Literal['markdown_viewer']
    id: Qualified
    label: Label
    collection: KeyStr
    types: list[Qualified] = Field(default_factory=list, max_length=16)
    title_field: FieldPath
    body_field: FieldPath
    summary_field: FieldPath | None = None
    status_field: FieldPath | None = None
    meta_fields: list[ColumnSpec] = Field(default_factory=list, max_length=8)
    order: int = Field(default=0, ge=-1000, le=1000)
    when: WhenSpec | None = None


class MatrixPanel(Strict):
    kind: Literal['matrix']
    id: Qualified
    label: Label
    row_collection: KeyStr
    row_types: list[Qualified] = Field(default_factory=list, max_length=16)
    row_label_field: FieldPath
    column_collection: KeyStr
    column_types: list[Qualified] = Field(default_factory=list, max_length=16)
    column_label_field: FieldPath | None = None
    edge_type: Qualified
    direction: Literal['row_to_column', 'column_to_row'] = 'row_to_column'
    status_field: FieldPath | None = None
    order: int = Field(default=0, ge=-1000, le=1000)
    when: WhenSpec | None = None


class GraphPresetPanel(Strict):
    kind: Literal['graph_preset']
    id: Qualified
    label: Label
    node_types: list[Qualified] = Field(default_factory=list, max_length=16)
    edge_types: list[Qualified] = Field(default_factory=list, max_length=16)
    order: int = Field(default=0, ge=-1000, le=1000)
    when: WhenSpec | None = None


PanelSpec = Annotated[
    TablePanel | MarkdownPanel | MatrixPanel | GraphPresetPanel,
    Field(discriminator='kind'),
]


class InspectorMatch(Strict):
    group: KeyStr | None = None
    type: Qualified | None = None
    capability: Qualified | None = None

    @model_validator(mode='after')
    def check(self):
        if self.group is None and self.type is None and self.capability is None:
            raise ValueError('inspector.match 至少需要指定 group、type 或 capability 之一')
        return self


class MarkdownWidget(Strict):
    kind: Literal['markdown_preview']
    field: FieldPath
    label: Label | None = None


class FieldGroupWidget(Strict):
    kind: Literal['field_group']
    fields: list[Alias] = Field(min_length=1, max_length=32)


class LinkedEdgesWidget(Strict):
    kind: Literal['linked_edges']
    edge_type: Qualified
    direction: Literal['outgoing', 'incoming', 'both'] = 'both'
    label: Label | None = None


InspectorWidget = Annotated[
    MarkdownWidget | FieldGroupWidget | LinkedEdgesWidget,
    Field(discriminator='kind'),
]


class InspectorContribution(Strict):
    id: Qualified
    title: Label
    match: InspectorMatch
    priority: int = Field(default=0, ge=-1000, le=1000)
    widgets: list[InspectorWidget] = Field(min_length=1, max_length=16)


class Package(Strict):
    ir: Literal['studio.views/1']
    id: Namespace
    version: Version
    requires: dict[Namespace, Version] = Field(default_factory=dict, max_length=16)
    requires_types: dict[Namespace, Version] = Field(default_factory=dict, max_length=16)
    workspace: WorkspaceSpec | None = None
    labels: dict[KeyStr, Label] = Field(default_factory=dict, max_length=128)
    outline: list[OutlineRule] = Field(default_factory=list, max_length=64)
    panels: list[PanelSpec] = Field(default_factory=list, max_length=32)
    inspectors: list[InspectorContribution] = Field(default_factory=list, max_length=32)

    @model_validator(mode='after')
    def check(self):
        prefix = self.id + '.'
        seen_panels: set[str] = set()
        for panel in self.panels:
            if not panel.id.startswith(prefix) or panel.id in seen_panels:
                raise ValueError(f'{self.id} 面板 ID 越界或重复：{panel.id}')
            seen_panels.add(panel.id)
        seen_inspectors: set[str] = set()
        for item in self.inspectors:
            if not item.id.startswith(prefix) or item.id in seen_inspectors:
                raise ValueError(f'{self.id} 检查器 ID 越界或重复：{item.id}')
            seen_inspectors.add(item.id)
        seen_groups: set[str] = set()
        for rule in self.outline:
            if rule.group in seen_groups:
                raise ValueError(f'{self.id} 大纲规则重复：{rule.group}')
            seen_groups.add(rule.group)
        return self


def _type_refs(package: Package):
    for panel in package.panels:
        if panel.when and panel.when.has_type:
            yield panel.when.has_type
        if isinstance(panel, (TablePanel, MarkdownPanel)):
            yield from panel.types
        elif isinstance(panel, MatrixPanel):
            yield from panel.row_types
            yield from panel.column_types
            yield panel.edge_type
        elif isinstance(panel, GraphPresetPanel):
            yield from panel.node_types
            yield from panel.edge_types
    for item in package.inspectors:
        if item.match.type:
            yield item.match.type
        if item.match.capability:
            yield item.match.capability
        for widget in item.widgets:
            if isinstance(widget, LinkedEdgesWidget):
                yield widget.edge_type


def validate_catalog(catalog: dict, type_versions: dict[str, str] | None = None) -> list[Package]:
    """Validate all core.StudioViews entries in a compiled resource catalog."""
    import resource_runtime
    import stdlib

    packages: dict[str, Package] = {}
    for key, data in resource_runtime._entries(catalog, 'core.StudioViews'):
        namespace = key.partition('.')[0]
        pkg = Package.model_validate(data)
        expected_version = catalog['packages'][namespace]['version']
        if pkg.id != namespace or pkg.version != expected_version or namespace in packages:
            raise ValueError(f'{key} 管理视图包 ID、版本或唯一性错误')
        packages[namespace] = pkg

    if not packages:
        return []

    stdlib_names = set(stdlib.MODULES)
    pkg_requires = {ns: set(catalog['packages'][ns].get('requires', {})) for ns in packages}
    for ns, pkg in packages.items():
        for dep, version in pkg.requires.items():
            if dep not in packages or packages[dep].version != version:
                raise ValueError(f'{ns} 管理视图包依赖不符：{dep} {version}')
        for dep, version in pkg.requires_types.items():
            if dep not in pkg_requires[ns] and dep != ns and dep not in stdlib_names:
                raise ValueError(f'{ns} 管理视图包未在 manifest 中声明类型依赖：{dep}')
            if type_versions is not None and type_versions.get(dep) != version:
                raise ValueError(f'{ns} 管理视图包类型版本不符：{dep} {version}')
            if dep in catalog['packages'] and catalog['packages'][dep]['version'] != version:
                raise ValueError(f'{ns} 管理视图包类型包版本与清单不符：{dep} {version}')
        allowed_types = {ns, 'core', 'std', *stdlib_names, *pkg.requires_types, *pkg_requires[ns]}
        for ref in _type_refs(pkg):
            target = ref.partition('.')[0]
            if target not in allowed_types:
                raise ValueError(f'{ns} 管理视图包引用未声明依赖的类型：{ref}')

    # Ensure workspace overrides follow an explicit dependency chain if more than one package sets workspace.
    edges = {
        ns: sorted(set(pkg.requires) | (pkg_requires[ns] & packages.keys()))
        for ns, pkg in sorted(packages.items())
    }
    ordered = list(TopologicalSorter(edges).static_order())
    ancestors: dict[str, set[str]] = {}
    workspace_owners: list[str] = []
    for ns in ordered:
        deps = set(edges[ns])
        for dep in edges[ns]:
            deps |= ancestors[dep]
        ancestors[ns] = deps
        if packages[ns].workspace is not None:
            for prev in workspace_owners:
                if prev not in deps:
                    raise ValueError(f'多个独立包同时声明了 workspace 骨架且无覆盖依赖：{prev}、{ns}')
            workspace_owners.append(ns)

    return [packages[ns] for ns in ordered]
