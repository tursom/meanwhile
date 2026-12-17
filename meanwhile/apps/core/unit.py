"""The sole write boundary shared by the local and HTTP hosts."""
from collections.abc import Callable
from contextlib import contextmanager
from threading import BoundedSemaphore, RLock

from meanwhile.apps.ports import EventBusPort, QuotaPort
from meanwhile.contracts import ErrorCode

from .workspace import MeanwhileError, digest


class Scheduler:
    def __init__(self, concurrent: int = 8):
        self.capacity = BoundedSemaphore(concurrent)
        self.locks = [RLock() for _ in range(127)]

    @contextmanager
    def writer(self, principal: str):
        # A copy or library edit may touch several workspaces of the same owner.
        with self.locks[hash(principal) % len(self.locks)]:
            if not self.capacity.acquire(timeout=5):
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'write queue full')
            try:
                yield
            finally:
                self.capacity.release()


class WorkspaceUnitOfWork:
    def __init__(self, scheduler: Scheduler, quota: QuotaPort, events: EventBusPort):
        self.scheduler, self.quota, self.events = scheduler, quota, events

    def run(self, *, principal: str, epoch: int, workspace_id: str, branch: str,
            topic: str | None, bytes_needed: int, commit: Callable[[], dict],
            archive: bool = False) -> dict:
        with self.scheduler.writer(principal):
            with self.quota.reserve_disk(principal, bytes_needed, archive=archive):
                if not self.quota.check_auth_epoch(principal, epoch):
                    raise MeanwhileError(ErrorCode.AUTH_EPOCH_EXPIRED, 'credentials changed')
                result = commit()
            if (topic and result.get('status', 'committed') == 'committed'
                    and not result.get('replayed') and not result.get('preview')):
                version = result.get('view_version')
                if isinstance(version, list):
                    version = 'sha256:' + bytes(version).hex()
                rev = result.get('revision', 0)
                try:
                    self.events.publish(topic=topic, workspace_id=result.get('id', workspace_id)
                                        if topic == 'workspace.created' else workspace_id,
                                        branch=result.get('branch', branch),
                                        revision=rev if isinstance(rev, int) else 0,
                                        view_version=version or digest([topic, workspace_id, branch, rev]))
                except Exception as exc:
                    raise MeanwhileError(ErrorCode.INTERNAL_ERROR, 'event publication failed',
                                         written=True) from exc
            return result
