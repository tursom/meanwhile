from collections import Counter, OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from threading import Condition, Thread, TIMEOUT_MAX
from time import monotonic

from fastapi import Request
import meanwhile_v2
import msgpack
import portalocker

from meanwhile.apps.core import MeanwhileError, Scheduler, WorkspaceUnitOfWork
from meanwhile.apps.core.local import DEFAULT_BACKEND, Create, DiskQuota, LocalWorkspaces, folder, read_packs, usage
from meanwhile.apps.core.native import NativeEngine
from meanwhile.apps.core.workspace import canonical
from meanwhile.contracts import ErrorCode

from .accounts import Principal
from .events import EventBus


@dataclass
class Tenant:
    host: LocalWorkspaces
    events: EventBus
    pending: dict = field(default_factory=dict)


class Deployment:
    def __init__(self, root: Path, packs: Path, quota: int, backend: str = DEFAULT_BACKEND, *,
                 max_idle_workspaces: int = 16, workspace_idle_seconds: float = 300):
        if backend not in ('sqlite', 'blobdb'):
            raise ValueError('unknown workspace backend')
        if type(max_idle_workspaces) is not int or max_idle_workspaces < 0:
            raise ValueError('max_idle_workspaces must be a non-negative integer')
        if (type(workspace_idle_seconds) not in (int, float) or not isfinite(workspace_idle_seconds)
                or workspace_idle_seconds < 0):
            raise ValueError('workspace_idle_seconds must be finite and non-negative')
        self.root, self.packs, self.quota = root, packs, quota
        self.backend = backend
        self.scheduler = Scheduler()
        self.tenants = {}
        self.max_idle_workspaces = max_idle_workspaces
        self.workspace_idle_seconds = workspace_idle_seconds
        self.lock = Condition()
        self.active = Counter()
        self.deleting = set()
        self.closing = set()
        self.idle = OrderedDict()
        self.stopping = False
        self.sweeper = None

    def tenant(self, uid: str) -> Tenant:
        with self.lock:
            if uid not in self.tenants:
                host = LocalWorkspaces(folder(self.root, uid), NativeEngine(meanwhile_v2, msgpack),
                                       read_packs(self.packs), quota=lambda: self.quota, backend=self.backend,
                                       packs_dir=self.packs)
                self.tenants[uid] = Tenant(host, EventBus())
            return self.tenants[uid]

    @contextmanager
    def use(self, uid: str, *keys: str, deleting=False, wait_for_delete=False):
        # Pin before open and through continuation registration, including time
        # outside the writer lock (e.g. external search and inference).
        targets = [(uid, key) for key in dict.fromkeys(keys)]
        with self.lock:
            # SSE may refresh details while DELETE validates an old token. Let
            # GET see the final state; never queue mutations across a deletion.
            self.lock.wait_for(lambda: self.stopping or (
                self.closing.isdisjoint(targets) and (not wait_for_delete or self.deleting.isdisjoint(targets))))
            if self.stopping or any(t in self.deleting or (deleting and self.active[t]) for t in targets):
                raise MeanwhileError(ErrorCode.VERSION_CONFLICT, 'workspace busy')
            owner = self.tenant(uid)
            if deleting:
                self.deleting.update(targets)
            for target in targets:
                self.idle.pop(target, None)
                self.active[target] += 1
        try:
            yield owner
        finally:
            engine = owner.host.engine
            with engine.lock, self.lock:
                # Other keys may be registering replies concurrently. No one
                # can change this key's continuations after its last release.
                pending = {key for key, _ in owner.pending.copy()}
                for target in targets:
                    self.deleting.discard(target)
                    self.active[target] -= 1
                    if not self.active[target]:
                        del self.active[target]
                        key = target[1]
                        if key not in pending and key in engine.handles:
                            self.idle[target] = monotonic()
                expired, _ = self._trim()
                self.lock.notify_all()
            self._close_idle(expired)

    def _trim(self):
        # Reserve victims under the acquisition lock, but never hold it
        # through native teardown. Only users of the same path need to wait.
        expired = []
        while self.idle:
            age = monotonic() - next(iter(self.idle.values()))
            if len(self.idle) <= self.max_idle_workspaces and age < self.workspace_idle_seconds:
                return expired, min(self.workspace_idle_seconds - age, TIMEOUT_MAX)
            target, _ = self.idle.popitem(last=False)
            self.closing.add(target)
            expired.append(target)
        return expired, None

    def _close_idle(self, expired):
        for uid, key in expired:
            try:
                self.tenants[uid].host.engine.close(key)
            finally:
                with self.lock:
                    self.closing.remove((uid, key))
                    self.lock.notify_all()

    def _sweep(self):
        while True:
            with self.lock:
                if self.stopping:
                    return
                expired, delay = self._trim()
                if not expired:
                    self.lock.wait(delay)
                    continue
            self._close_idle(expired)

    def start(self):
        with self.lock:
            if self.sweeper is not None:
                raise RuntimeError('workspace sweeper already running')
            self.stopping = False
            self.sweeper = Thread(target=self._sweep, name='meanwhile-workspace-sweeper', daemon=True)
            self.sweeper.start()

    def close(self):
        with self.lock:
            self.stopping = True
            self.lock.notify_all()
            self.lock.wait_for(lambda: not self.active and not self.closing)
            self.idle.clear()
            for owner in self.tenants.values():
                owner.pending.clear()
                owner.host.engine.close_all()
            self.tenants.clear()
        if self.sweeper is not None:
            self.sweeper.join()
            self.sweeper = None


def workspace(request: Request, *keys: str, deleting=False):
    return request.app.state.deployment.use(request.state.principal.user_id, *keys, deleting=deleting,
                                            wait_for_delete=request.method == 'GET')


def tenant(request: Request) -> Tenant:
    return request.app.state.deployment.tenant(request.state.principal.user_id)


def write(request: Request, body, commit, *, key='', branch='main', archive=False,
          clone=False, preview=False, confirmed=False, principal: Principal | None = None,
          change_topic: str | None = None):
    state = request.app.state
    rule = request.state.policy
    p = principal or request.state.principal
    if rule.require_confirmation and not confirmed:
        raise MeanwhileError(ErrorCode.UNAUTHORIZED, 'confirmation required')
    deployment = state.deployment
    owner = deployment.tenant(p.user_id)
    quota = DiskQuota(deployment.root, deployment.quota,
                      lambda uid, epoch: state.accounts.current(p, uid, epoch), portalocker.Lock)
    unit = WorkspaceUnitOfWork(deployment.scheduler, quota, owner.events)
    needed = 65536 + len(canonical(body.model_dump(mode='json'))) if body else 4096
    if isinstance(body, Create):
        needed += len(canonical(owner.host.library().resolve(body.packs)))
    if rule.change_topic == 'library.packs':
        needed += len(canonical(owner.host.library().packs))
    if archive or clone:
        needed += usage(owner.host.path(key)) * (2 if clone else 1)
    if rule.change_topic == 'workspace.deleted':
        needed = 0
    return unit.run(principal=p.user_id, epoch=p.epoch, workspace_id=key, branch=branch,
                    topic=None if preview else change_topic or rule.change_topic, bytes_needed=needed,
                    archive=archive, commit=commit)
