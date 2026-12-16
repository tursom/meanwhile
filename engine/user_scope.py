"""Request-local access to the authenticated user's storage, also for worker threads."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import sys
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from blob_slots import HandlePool
    from story_server.accounts import Accounts, Principal


def _ensure_private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or path.is_junction()
            or (os.name != 'nt' and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
        raise PermissionError('用户目录权限或类型不安全')


@dataclass(frozen=True)
class UserStorage:
    accounts: 'Accounts'
    principal: 'Principal'
    features: frozenset[str] = frozenset()
    disk_check: Callable | None = None
    blob_pool: 'HandlePool | None' = None

    def __post_init__(self):
        if (self.deployment_id != self.accounts.deployment_id or not self.user_id
                or self.user_id in {'.', '..'} or Path(self.user_id).name != self.user_id):
            raise ValueError('用户身份不匹配')
        for folder in (self.root.parent, self.root, self.saves, self.private, self.root / 'workshop'):
            _ensure_private(folder)

    @property
    def user_id(self):
        return self.principal.user_id

    @property
    def deployment_id(self):
        return self.principal.deployment_id

    @property
    def root(self):
        return self.accounts.root / 'users' / self.user_id

    @property
    def saves(self):
        return self.root / 'saves'

    @property
    def private(self):
        return self.root / 'player_content'

    def recheck(self):
        self.accounts.recheck(self.principal)

    def publication(self):
        return self.accounts.guard(self.principal)

    def check_space(self, extra=0):
        if self.disk_check:
            self.disk_check(self.root, extra)

    def reserve(self, size, *, archive=False):
        from story_server.capacity import disk_reservation
        return disk_reservation(self.root, size, archive=archive)


_current: ContextVar[UserStorage | None] = ContextVar('story_user_storage', default=None)
current = _current.get


@contextmanager
def bind(storage: UserStorage):
    with _current.set(storage):
        yield storage


@contextmanager
def offline():
    """A local command is an independent session, never a fallback after HTTP failure."""
    repo = str(Path(__file__).resolve().parents[1])
    if repo not in sys.path:
        sys.path.insert(0, repo)
    from story_server.accounts import AccountError, Accounts
    try:
        with Accounts.open() as accounts, accounts.offline() as p:
            with bind(UserStorage(accounts, p)) as storage, storage.publication():
                yield storage
    except AccountError as exc:
        raise ValueError(exc.detail) from None
