"""Local capacity controls for the single-process Story service.

Pass authenticated account IDs, not credential IDs. Authorization (including
revalidation inside the callable and at publication) belongs to the caller.
"""

import asyncio
from collections import Counter, OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import math
import os
from pathlib import Path
import shutil
import stat
from threading import Lock

from anyio import CancelScope, CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from fastapi import HTTPException

import local_files


def _limit(name, default, *, minimum=1):
    value = os.getenv(name, str(default))
    if not value.isdecimal() or int(value) < minimum:
        raise ValueError(f'{name} must be an integer >= {minimum}')
    return int(value)


def _seconds(name, default):
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        value = 0
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be a positive finite duration')
    return value


class _Pool:
    """All queue transitions are synchronous on the owning asyncio loop."""

    def __init__(self, workers, per_user):
        self.limiter = CapacityLimiter(workers)
        self.per_user = per_user
        self.running = Counter()
        self.tasks = set()
        self.waiting: OrderedDict[str, deque[asyncio.Event]] = OrderedDict()
        self.last = None

    def grant(self, user):
        self.running[user] += 1
        self.last = user

    def release(self, user):
        self.running[user] -= 1
        if not self.running[user]:
            del self.running[user]
        # The last account may have queued again before a peer arrived.
        if self.last in self.waiting:
            self.waiting.move_to_end(self.last)
        for candidate, queue in self.waiting.items():
            if self.running[candidate] < self.per_user:
                self.grant(candidate)
                queue.popleft().set()
                if not queue:
                    del self.waiting[candidate]
                return

    async def acquire(self, user, user_queue, total_queue, timeout):
        if self.running.total() < self.limiter.total_tokens and self.running[user] < self.per_user:
            self.grant(user)
            return
        if (len(self.waiting.get(user, ())) >= user_queue
                or sum(map(len, self.waiting.values())) >= total_queue):
            raise HTTPException(429, 'Compute queue full')
        ready = asyncio.Event()
        queue = self.waiting.setdefault(user, deque())
        queue.append(ready)
        try:
            async with asyncio.timeout(timeout):
                await ready.wait()
        except (asyncio.CancelledError, TimeoutError) as exc:
            if ready.is_set():  # Cancelled after dispatch but before resuming.
                self.release(user)
            else:
                queue.remove(ready)
                if not queue:
                    del self.waiting[user]
            if isinstance(exc, TimeoutError):
                raise HTTPException(429, 'Compute queue timeout') from None
            raise


class Scheduler:
    """One fair compute pool per app/event loop; SSE never takes a worker."""

    def __init__(self, workers: int):
        if type(workers) is not int or workers < 1:
            raise ValueError('workers must be a positive integer')
        self.workers = workers
        self.per_user = _limit('STORY_COMPUTE_PER_USER', max(1, workers // 2))
        self.user_queue = _limit('STORY_COMPUTE_QUEUE_PER_USER', 8, minimum=0)
        self.total_queue = _limit('STORY_COMPUTE_QUEUE', 128, minimum=0)
        self.queue_timeout = _seconds('STORY_COMPUTE_QUEUE_SECONDS', 30)
        self.timeout = _seconds('STORY_COMPUTE_TIMEOUT_SECONDS', 120)
        self._pool = RunVar[_Pool]('story_compute')
        self._sse_limit = _limit('STORY_SSE_LIMIT', 256)
        self._sse_per_user = _limit('STORY_SSE_PER_USER', 4)
        self._sse = Counter()
        self._sse_lock = Lock()

    async def run[T](self, user_id: str, func: Callable[[], T]) -> T:
        """Run in the request's context. Workers can poll anyio.from_thread.check_cancelled()."""
        if not user_id:
            raise ValueError('user_id required')
        pool = self._pool.get(None)
        if pool is None:
            pool = _Pool(self.workers, self.per_user)
            self._pool.set(pool)
        await pool.acquire(user_id, self.user_queue, self.total_queue, self.queue_timeout)
        scope = CancelScope()

        async def execute():
            with scope:
                return await to_thread.run_sync(func, limiter=pool.limiter)

        def finished(task):
            pool.tasks.remove(task)
            pool.release(user_id)
            if not task.cancelled():
                task.exception()  # Also observe failures after a client disconnect.

        # A thread cannot be forcibly stopped. Signal cancellation cooperatively,
        # but charge both slots until the worker actually exits.
        task = asyncio.create_task(execute())
        pool.tasks.add(task)
        task.add_done_callback(finished)
        try:
            done, _ = await asyncio.wait([task], timeout=self.timeout)
        except asyncio.CancelledError:
            scope.cancel()
            raise
        if not done:
            scope.cancel()
            raise HTTPException(504, 'Compute timeout')
        return task.result()

    @contextmanager
    def subscribe(self, user_id: str) -> Iterator[None]:
        if not user_id:
            raise ValueError('user_id required')
        with self._sse_lock:
            if self._sse[user_id] >= self._sse_per_user or self._sse.total() >= self._sse_limit:
                raise HTTPException(429, 'Too many event streams')
            self._sse[user_id] += 1
        try:
            yield
        finally:
            with self._sse_lock:
                self._sse[user_id] -= 1
                if not self._sse[user_id]:
                    del self._sse[user_id]


@dataclass(frozen=True, eq=False)
class _Reservation:
    root: Path
    size: int
    baseline: int
    borrowed: bool


_disk_lock = Lock()
_reservations: set[_Reservation] = set()
_current = ContextVar[_Reservation | None]('story_disk_reservation', default=None)
_GIB = 1024 ** 3


def _bytes(folder):
    """Logical bytes, including hidden staging files and leftovers from a crash."""
    total = 0
    for name in os.listdir(folder):
        try:
            info = local_files.info(folder, name)
            if local_files.linked(info):
                continue  # Never traverse a symlink or junction.
            if stat.S_ISDIR(info.st_mode):
                with local_files.directory(name, folder) as child:
                    total += _bytes(child)
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
        except FileNotFoundError:
            continue  # A temporary file was removed during the scan.
    return total


def _usage(root):
    try:
        with local_files.directory(root.parent) as users:
            with local_files.directory(root.name, users) as folder:
                usage = {root: _bytes(folder)}
                free = shutil.disk_usage(root).free
            # Only the deployment's dedicated users/ directory is in scope.
            if root.parent.name == 'users':
                for name in os.listdir(users):
                    if name == root.name:
                        continue
                    info = local_files.info(users, name)
                    if stat.S_ISDIR(info.st_mode) and not local_files.linked(info):
                        with local_files.directory(name, users) as peer:
                            usage[root.parent / name] = _bytes(peer)
            return usage, free
    except (OSError, ValueError, RecursionError):
        raise HTTPException(507, 'Cannot verify storage capacity') from None


def _check(root, extra, *, archive=False, current=None):
    if type(extra) is not int or extra < 0:
        raise ValueError('Expected a nonnegative byte count')
    usage, free = _usage(root)
    own = usage[root]
    held = [r for r in _reservations if r.root.parent == root.parent]
    counts = Counter(r.root for r in held)
    outstanding = Counter()
    for claim in held:
        if claim is current:
            continue
        # A single reservation bounds its root at baseline + size. Only the
        # unmaterialized part still needs space. Overlapping writers in one
        # root cannot safely attribute growth, so keep their full promises.
        staged = 0
        if counts[claim.root] == 1:
            staged = max(0, usage.get(claim.root, 0) - claim.baseline)
        outstanding[claim.root] += max(0, claim.size - staged)
    pending = outstanding.total() + extra
    if (sum(usage.values()) + pending > _limit('STORY_DISK_GLOBAL_BYTES', 100 * _GIB, minimum=0)
            or free < pending + _limit('STORY_DISK_HEADROOM_BYTES', _GIB, minimum=0)):
        raise HTTPException(507, 'Insufficient storage')

    if current and own + extra > current.baseline + current.size:
        raise HTTPException(507, 'Reserved peak exceeded')
    user_limit = _limit('STORY_DISK_USER_BYTES', 10 * _GIB, minimum=0)
    if own + extra + outstanding[root] <= user_limit:
        return _Reservation(root, extra, own, False)
    if current and current.borrowed:
        return current
    if archive:
        loans = [r for r in held if r.borrowed]
        if (len(loans) < _limit('STORY_ARCHIVE_SLOTS', 2, minimum=0)
                and sum(r.size for r in loans) + extra <= _limit('STORY_ARCHIVE_BYTES', 2 * _GIB, minimum=0)):
            return _Reservation(root, extra, own, True)
    raise HTTPException(507, 'Storage quota exceeded')


@contextmanager
def disk_reservation(user_root: Path, size: int, *, archive=False) -> Iterator[None]:
    """Reserve additional peak bytes before staging under users/<id>/.

    No files are created or removed here. The caller bounds writes, checks
    before publication and cleans up on failure. Use archive=True only for
    compression and require a strictly smaller replacement before swapping.
    Reads, deletion and cleanup need no reservation.
    """
    with _disk_lock:
        claim = _check(user_root.absolute(), size, archive=archive)
        _reservations.add(claim)
    token = _current.set(claim)
    try:
        yield
    finally:
        _current.reset(token)
        with _disk_lock:
            _reservations.remove(claim)


def disk_check(user_root: Path, extra: int = 0) -> None:
    """Recount staged bytes plus any still unwritten extra, before atomic publication."""
    root = user_root.absolute()
    with _disk_lock:
        claim = _current.get()
        if claim not in _reservations or claim.root != root:
            claim = None
        _check(root, extra, current=claim)
