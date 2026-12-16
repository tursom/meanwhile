"""Filesystem boundary for private, directory-backed BlobDB saves.

Callers serialize publication with the saves directory lock. The native owner
also holds WORLDSTORE exclusively until its last reader releases the database.
"""
from collections import OrderedDict
from contextlib import contextmanager
import os
import stat
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from threading import Lock
from weakref import WeakSet

import local_files as files


MARKER = b'meanwhile.lsm/1 blobdb\n'

_pools = WeakSet()
_guard = Lock()


class HandlePool:
    """Bound the number of idle RocksDB owners per application, across users.

    Retain only a transaction-free read-only owner. Requests always open their
    own native handle and snapshot. Eviction cannot close an active request.
    """

    def __init__(self):
        value = os.environ.get('STORY_BLOBDB_IDLE_SLOTS', '8')
        if not value.isdecimal() or not 0 <= int(value) <= 1024:
            raise ValueError('STORY_BLOBDB_IDLE_SLOTS 必须是 0 到 1024 的整数')
        self.limit = int(value)
        self._idle = OrderedDict()
        with _guard:
            _pools.add(self)

    def retain(self, path):
        with _guard:
            if not self.limit:
                return
            if path in self._idle:
                self._idle.move_to_end(path)
                return
            self._idle[path] = require_native().World(path, mode='blobdb-ro')
            if len(self._idle) > self.limit:
                self._idle.popitem(last=False)[1].close()

    def close(self):
        with _guard:
            self.limit = 0
            while self._idle:
                self._idle.popitem()[1].close()
            _pools.discard(self)


def release(path):
    """Run under the slot directory lock before requesting exclusive access."""
    with _guard:
        for pool in list(_pools):
            owner = pool._idle.pop(path, None)
            if owner is not None:
                owner.close()


def available():
    import meanwhile_native
    return (hasattr(meanwhile_native, 'copy_store') and hasattr(meanwhile_native, 'store_digest')
            and hasattr(meanwhile_native.World, 'lsm'))


def require_native():
    import meanwhile_native
    if not available():
        raise ValueError('BlobDB 存档需要支持 python,lsm 的新版 Native 扩展')
    return meanwhile_native


def _directory(path):
    info = path.lstat()
    if files.linked(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError('BlobDB 存档目录类型无效或为链接')


def _regular(path):
    info = path.lstat()
    if files.linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('BlobDB 只允许无链接的普通文件')
    return info.st_size


def inspect(path, *, sync=False):
    """Reject unexpected containers, links and unsafe entries before native open."""
    _directory(path)
    if {p.name for p in path.iterdir()} != {'WORLDSTORE', 'data'}:
        raise ValueError('BlobDB 存档目录内容无效')
    marker, data = path / 'WORLDSTORE', path / 'data'
    size = _regular(marker)
    if size != len(MARKER) or marker.read_bytes() != MARKER:
        raise ValueError('BlobDB 存档标记无效')
    _directory(data)
    _regular(data / 'CURRENT')
    for entry in data.iterdir():
        try:
            size += _regular(entry)
        except FileNotFoundError:
            # A live RocksDB may retire obsolete files during compaction.
            if sync:
                raise
            continue
        if sync:
            files.sync_file(entry)
    if sync:
        files.sync_file(marker)
        for folder in (data, path):
            with files.directory(folder) as fd:
                files.sync_directory(fd)
    return size


@contextmanager
def reserve(path):
    """Refuse to retire an open store. Never wait under the directory lock."""
    release(path)
    inspect(path)
    marker = path / 'WORLDSTORE'
    if os.name == 'nt':
        import win_files
        with os.fdopen(win_files.open_file(marker, os.O_RDONLY, share=win_files.SHARE_DELETE), 'rb'):
            yield
    else:
        import fcntl
        with marker.open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield


def publish(staging, target):
    """Sync a closed private store and rename without replacing a destination."""
    inspect(staging, sync=True)
    staging.chmod(0o700)
    if os.name == 'nt':
        staging.rename(target)  # Windows rename never replaces a destination.
    else:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        src, dest = os.fsencode(staging), os.fsencode(target)
        if sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
            result = libc.renameat2(-100, src, -100, dest, 1)  # AT_FDCWD, RENAME_NOREPLACE
        elif sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
            result = libc.renamex_np(src, dest, 4)  # RENAME_EXCL
        else:
            raise OSError('文件系统不支持 BlobDB 目录的独占发布')
        if result:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
    with files.directory(target.parent) as folder:
        files.sync_directory(folder)


def retire(path):
    """Remove the public name first. A crash cannot leave a half-deleted slot."""
    with TemporaryDirectory(dir=path.parent) as tmp:
        path.rename(Path(tmp) / 'retired')
        with files.directory(path.parent) as folder:
            files.sync_directory(folder)
