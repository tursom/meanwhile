from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock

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
    def __init__(self, root: Path, packs: Path, quota: int, backend: str = DEFAULT_BACKEND):
        if backend not in ('sqlite', 'blobdb'):
            raise ValueError('unknown workspace backend')
        self.root, self.packs, self.quota = root, packs, quota
        self.backend = backend
        self.scheduler = Scheduler()
        self.tenants = {}
        self.lock = Lock()

    def tenant(self, uid: str) -> Tenant:
        with self.lock:
            if uid not in self.tenants:
                host = LocalWorkspaces(folder(self.root, uid), NativeEngine(meanwhile_v2, msgpack),
                                       read_packs(self.packs), quota=lambda: self.quota, backend=self.backend)
                self.tenants[uid] = Tenant(host, EventBus())
            return self.tenants[uid]

    def close(self):
        with self.lock:
            for owner in self.tenants.values():
                owner.pending.clear()
                owner.host.engine.close_all()
            self.tenants.clear()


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
