"""In-process deployment jobs. Only trusted adapters supply documents and facts."""
from graphlib import TopologicalSorter
from hmac import compare_digest, digest as mac
from itertools import chain
from urllib.parse import quote

import portalocker
from pydantic import Field

from meanwhile.apps.core import MeanwhileError, WorkspaceUnitOfWork
from meanwhile.apps.core.blueprints import BlueprintService, Credential
from meanwhile.apps.core.local import DiskQuota, Name
from meanwhile.apps.core.workspace import canonical, digest
from meanwhile.contracts import ApplyRequest, AuthorityToken, BudgetLimit, ErrorCode, ScopeGrant, StoreOptions, Value
from meanwhile.contracts.blueprints import BlueprintApply, BlueprintDraft, BlueprintPreview
from meanwhile.contracts.protocol import CommandCall, DTO, EphemeralBatch, Persistent, U64

from .accounts import Accounts, Principal
from .host import Deployment


class ImportWorkspace(DTO):
    id: Name
    source: Name
    options: StoreOptions


class LibraryImport(DTO):
    """Verified local workshop documents. No URL, credentials or raw database paths."""
    expected_revision: Name
    documents: list[dict] = Field(min_length=1, max_length=64)


class ImportedBlueprintChange(DTO):
    id: Name
    source_lock: Name
    body: BlueprintApply


class SyncBatch(DTO):
    id: Name
    source_lock: Name
    branch: Name = 'main'
    expected_rev: U64
    expected_lock_id: str | None = None
    event_id: Name
    commands: list[CommandCall] = Field(min_length=1)
    overlays: list[EphemeralBatch] = Field(default_factory=list)
    budget: BudgetLimit = Field(default_factory=BudgetLimit)


def _persistent_scopes(value: Value):
    if value.t == 'ref' and isinstance(value.v, Persistent):
        yield value.v.scope
    elif value.t in ('map', 'list'):
        items = value.v.values() if value.t == 'map' else value.v
        for item in items:
            yield from _persistent_scopes(item)


def _overlay_scopes(batch: EphemeralBatch):
    yield batch.authority_scope
    for anchor in batch.anchor_edges:
        for ref in (anchor.src_ref, anchor.dst_ref):
            if isinstance(ref, Persistent):
                yield ref.scope
    for entity in chain(batch.nodes, batch.edges, (a.edge for a in batch.anchor_edges)):
        for component in entity.components.values():
            yield from _persistent_scopes(component)


def _sync_budget(job: SyncBatch) -> BudgetLimit:
    limit = BudgetLimit()
    if any(getattr(job.budget, key) > getattr(limit, key) for key in BudgetLimit.model_fields):
        raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'synchronization budget exceeds host limit')
    if not job.overlays:
        return job.budget

    # Native execution meters mounted nodes and writes. Charge the whole input
    # (including edge and anchor payloads) against the same byte limit first.
    size = len(canonical([batch.model_dump() for batch in job.overlays]))
    if size > job.budget.max_bytes:
        raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'synchronization evidence exceeds byte budget')
    return job.budget.model_copy(update={'max_bytes': job.budget.max_bytes - size})


def source_lock(host, key, source):
    data = b'meanwhile.v2.sync\0' + canonical([key, source])
    return mac(host.approval_key(key), data, 'sha256').hex()


class TrustedJobs:
    """No HTTP routes. Use the owner's normal scheduler, disk budget and SSE bus."""
    def __init__(self, deployment: Deployment, accounts: Accounts):
        self.deployment, self.accounts = deployment, accounts

    def _run(self, uid, job, topic, commit):
        if not self.accounts.path(uid).is_file():
            raise MeanwhileError(ErrorCode.NOT_FOUND, 'unknown owner')
        epoch = self.accounts.read(uid)['epoch']
        quota = DiskQuota(self.deployment.root, self.deployment.quota,
                          lambda user, rev: self.accounts.read(user)['epoch'] == rev, portalocker.Lock)
        keys = () if isinstance(job, LibraryImport) else (job.id,)
        with self.deployment.use(uid, *keys) as owner:
            unit = WorkspaceUnitOfWork(self.deployment.scheduler, quota, owner.events)
            branch = job.branch if isinstance(job, SyncBatch) else 'main'
            if isinstance(job, ImportedBlueprintChange):
                branch = job.body.draft.branch
            return unit.run(principal=uid, epoch=epoch, workspace_id=keys[0] if keys else '',
                            branch=branch, topic=topic,
                            bytes_needed=65536 + len(canonical(job.model_dump())),
                            commit=lambda: commit(owner.host, epoch))

    def import_library(self, uid: str, request: LibraryImport) -> dict:
        """Stage the verified closure for selection. This does not touch a world."""
        job = request.model_copy(deep=True)

        def install(host, _epoch):
            library = host.library()
            if library.catalog()['revision'] != job.expected_revision:
                raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'library changed')
            # Compile the isolated closure first. An unrelated local package must
            # never satisfy an omitted dependency of a signed release.
            host.engine.compile_blueprint(job.documents)
            docs = {d['pack']['id']: d for d in job.documents}
            graph = {key: [dep['id'] for dep in d.get('requires', [])] for key, d in docs.items()}
            for key in TopologicalSorter(graph).static_order():
                library = library.edit(key, docs[key], library.catalog()['revision'])
            return host.publish_library(library)

        return self._run(uid, job, 'library.packs', install)

    def _imported(self, host, key, origin, session):
        source = host.open(key).get('source')
        if not source or not origin.isascii() or not compare_digest(source_lock(host, key, source), origin):
            raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'import source or workspace changed')
        if session.kind != 'session':
            raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'active owner session required')
        owner = Credential(**vars(session))

        def current(credential):
            return credential == owner and self.accounts.current(session, session.user_id, session.epoch)

        return BlueprintService(host, key, owner, current, verified_source=origin)

    def preview_blueprints(self, session: Principal, key: str, origin: str, draft: BlueprintDraft) -> dict:
        """An authenticated adapter verifies its upstream version before requesting review."""
        with self.deployment.use(session.user_id, key) as owner:
            service = self._imported(owner.host, key, origin, session)
            resolution = service.resolve(draft)
            if resolution['status'] != 'resolved':
                return resolution
            preview = BlueprintPreview(draft=draft, selection=resolution['selection'])
            return {**service.preview(preview), 'selection': preview.selection}

    def apply_blueprints(self, session: Principal, request: ImportedBlueprintChange) -> dict:
        job = request.model_copy(deep=True)
        return self._run(session.user_id, job, 'workspace.commit',
                         lambda host, _epoch: self._imported(host, job.id, job.source_lock, session).apply(job.body))

    def import_workspace(self, uid: str, request: ImportWorkspace) -> dict:
        job = request.model_copy(deep=True)
        options = job.options
        scopes = options.initial_nodes
        if (not scopes or not options.docs or options.binding_keys
                or any(not s or not all(ids) or len(set(ids)) != len(ids) for s, ids in scopes.items())
                or len({b.id for b in options.bridges}) != len(options.bridges)
                or any(not b.id or not b.channel or b.from_scope not in scopes or b.to_scope not in scopes
                       for b in options.bridges)):
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid import graph or bridges')
        # Bind each private row to its declared facet, scope and owner. Neither
        # endpoint is copied into the manifest or any public response.
        options.initial_bindings = {
            '/'.join(quote(part, safe='') for part in (b.facet, b.scope, b.owner, key)): b
            for key, b in options.initial_bindings.items()
        }
        options.binding_keys = sorted(options.initial_bindings)
        source = {'name': job.source, 'digest': digest(options.model_dump())}

        def install(host, epoch):
            result = host.initialize(job.id, options, source=source)
            return {**result, 'source': source, 'source_lock': source_lock(host, job.id, source)}

        return self._run(uid, job, 'workspace.created', install)

    def sync(self, uid: str, request: SyncBatch) -> dict:
        job = request.model_copy(deep=True)

        def apply(host, epoch):
            info = host.open(job.id)
            source = info.get('source')
            if (not source or not job.source_lock.isascii()
                    or not compare_digest(source_lock(host, job.id, source), job.source_lock)):
                raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'import source or workspace changed')
            host.check_layout(job.id, job.branch, job.expected_rev, job.expected_lock_id)
            actions = host.studio_at(job.id, job.branch, job.expected_rev).ops.actions
            if any(c.scope not in info['scopes'] or c.action not in actions
                   or actions[c.action].required_perm != 'system_sync' for c in job.commands):
                raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'expected a system synchronization action')
            token = AuthorityToken(principal='sync/' + source['digest'], purpose='background_sync',
                                   auth_epoch=epoch, scope_grants={
                                       c.scope: ScopeGrant(perms=['read', 'write', 'system_sync'])
                                       for c in job.commands})
            # Reject out-of-scope evidence before the runtime can silently filter it.
            if any(scope not in token.scope_grants for batch in job.overlays for scope in _overlay_scopes(batch)):
                raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'overlay outside synchronization scopes')
            req = ApplyRequest(token=token, branch=job.branch, expected_rev=job.expected_rev,
                               batch={'request_id': digest([job.source_lock, job.event_id]),
                                      'commands': job.commands, 'overlays': job.overlays,
                                      'budget': _sync_budget(job)})
            # A job cannot answer interactive barriers. Its private handle also
            # rechecks privileged bindings and drops any uncommitted continuation.
            with host.isolated(job.id) as service:
                result = service.apply(job.id, req)
                if result['status'] != 'committed':
                    raise MeanwhileError(ErrorCode.GUARD_REJECTED, 'interactive synchronization disabled')
                return result

        return self._run(uid, job, 'workspace.commit', apply)
