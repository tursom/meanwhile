"""Public revision-scoped blueprint contracts. Native commands are never request bodies."""
from typing import Annotated, Literal, Self

from pydantic import BeforeValidator, ConfigDict, Field, model_validator

from .protocol import DTO, I64, U32, U64, finite_float


Name = Annotated[str, Field(min_length=1, max_length=128, pattern=r'\S')]
Digest = Annotated[str, Field(pattern=r'^sha256:[0-9a-f]{64}$')]
Proof = Annotated[str, Field(min_length=1, max_length=8192)]
Operation = Literal['add', 'upgrade', 'replace_same_version']


def _float_parameter(value):
    # Untagged integers must still pass I64, not fall back to a rounded float.
    if type(value) is not float:
        raise ValueError('expected floating-point parameter')
    return finite_float(value)


Parameters = dict[Name, I64 | bool | str | Annotated[float, BeforeValidator(_float_parameter)]]


class BlueprintDependency(DTO):
    id: Name
    version: U32


class BlueprintPackage(BlueprintDependency):
    digest: Digest
    requires: list[BlueprintDependency]


class Blueprints(DTO):
    revision: U64
    lock_id: Digest
    roots: list[str]
    packages: list[BlueprintPackage]
    supported: bool
    undo_available: bool


class BlueprintCandidate(BlueprintPackage):
    op: Operation
    blockers: list[str] = Field(default_factory=list)


class BlueprintUpdates(DTO):
    revision: U64
    lock_id: Digest
    library_revision: str
    candidates: list[BlueprintCandidate]


class BlueprintHistoryChange(BlueprintDependency):
    op: str


class BlueprintHistoryEntry(DTO):
    revision: U64
    parent_rev: U64
    source_lock_id: Digest
    target_lock_id: Digest
    op: str
    changes: list[BlueprintHistoryChange]


class BlueprintHistory(DTO):
    entries: list[BlueprintHistoryEntry]
    next_cursor: str | None


class BlueprintChange(BlueprintDependency):
    op: Operation
    candidate_digest: Digest


class BlueprintUndo(DTO):
    op: Literal['undo_blueprint']


class InstallationEntity(DTO):
    scope: Name
    kind: Literal['node', 'edge']
    id: Name
    generation: U64


class BlueprintInstallation(DTO):
    id: Name
    mode: Literal['rules_only', 'matching', 'selected']
    params: Parameters = Field(default_factory=dict)
    entities: list[InstallationEntity] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_selection(self) -> Self:
        if (self.mode == 'selected') != bool(self.entities) or (self.mode == 'rules_only' and self.params):
            raise ValueError('installation inputs do not match mode')
        if len({(e.scope, e.kind, e.id) for e in self.entities}) != len(self.entities):
            raise ValueError('duplicate entity')
        return self


class BlueprintDraft(DTO):
    branch: Name
    expected_rev: U64
    source_lock_id: Digest
    request_id: Name
    changes: list[Annotated[BlueprintChange | BlueprintUndo, Field(discriminator='op')]] = Field(min_length=1)
    migration_params: dict[Name, dict[Name, Parameters]] = Field(default_factory=dict)
    installation: list[BlueprintInstallation] = Field(default_factory=list)
    paths: dict[Name, Annotated[list[Name], Field(min_length=1)]] = Field(default_factory=dict)
    accepted_losses: list[Name] = Field(default_factory=list, max_length=0)

    @model_validator(mode='after')
    def check_changes(self) -> Self:
        packages = {c.id for c in self.changes if isinstance(c, BlueprintChange)}
        if not packages:
            if len(self.changes) != 1 or self.paths or self.migration_params or self.installation:
                raise ValueError('undo must stand alone')
        elif len(packages) != len(self.changes):
            raise ValueError('duplicate package or mixed undo')
        if len({choice.id for choice in self.installation}) != len(self.installation):
            raise ValueError('duplicate installation')
        if (self.paths.keys() | self.migration_params.keys()) - packages:
            raise ValueError('migration inputs require an explicit change')
        return self


class BlueprintResolve(DTO):
    draft: BlueprintDraft


class BlueprintPreview(BlueprintResolve):
    selection: Proof


class BlueprintApply(BlueprintPreview):
    approval: Proof
    confirm: bool


class BlueprintResolution(DTO):
    status: Literal['resolved', 'blocked', 'no_change']
    selection: str | None = None
    expires_at: U64 | None = None
    target_lock_id: Digest | None = None
    packages: dict[str, list[str]] = Field(default_factory=dict)
    diff: dict
    blockers: list[str]
    warnings: list[str]


class BlueprintEffects(DTO):
    # The native report can also carry per-step installation statistics.
    model_config = ConfigDict(extra='allow')
    scan_required: bool
    nodes_scanned: U64
    edges_scanned: U64
    instances_changed: U64
    instances_removed: U64
    indexes_rebuilt: list[str]


class BlueprintReport(DTO):
    status: Literal['ready', 'blocked']
    approval: str | None = None
    expires_at: U64 | None = None
    revision: U64
    target_lock_id: Digest
    source_lock_id: Digest
    plan_digest: Digest
    result_digest: str
    report_digest: Digest
    effects: BlueprintEffects
    packages: dict[str, list[str]]
    diff: dict
    blockers: list[str]
    warnings: list[str]


class BlueprintCommit(DTO):
    status: Literal['committed']
    branch: str
    revision: U64
    request_id: str
    source_lock_id: Digest
    target_lock_id: Digest
    report_digest: Digest
    replayed: bool


LibraryPackOrigin = Literal['builtin', 'user']


class LibraryPackSummary(BlueprintPackage):
    origin: LibraryPackOrigin
    editable: bool
    has_mw_source: bool = False
    title: str | None = None


class LibraryCatalog(DTO):
    revision: str
    packs: list[LibraryPackSummary]


class LibraryPackDetail(LibraryPackSummary):
    document: dict
    mw_source: str | None = None
    studio_yaml: str | None = None
