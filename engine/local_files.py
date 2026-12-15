"""Local storage primitives shared by the CLI and the administration service."""

from contextlib import contextmanager
import os
from pathlib import Path
import stat

if os.name == 'nt':
    import msvcrt
    import win_files
else:
    import fcntl


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def directory(name, parent=None):
    """Hold a POSIX dirfd or a Windows directory handle that prevents replacement."""
    if os.name == 'nt':
        path = Path(name) if parent is None else parent / name
        with win_files.pin(path):
            yield path
    else:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            yield fd
        finally:
            os.close(fd)


@contextmanager
def locked(folder):
    if os.name == 'nt':
        with win_files.mutex(folder):
            yield
    else:
        fcntl.flock(folder, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(folder, fcntl.LOCK_UN)


def lock_file(stream):
    # Lock the first byte (also valid beyond EOF); closing releases either lock.
    if os.name == 'nt':
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
    else:
        fcntl.flock(stream, fcntl.LOCK_EX)


def info(folder, name=None):
    if os.name == 'nt':
        return (folder if name is None else folder / name).lstat()
    return os.fstat(folder) if name is None else os.stat(name, dir_fd=folder, follow_symlinks=False)


def mkdir(folder, name):
    if os.name == 'nt':
        (folder / name).mkdir(mode=0o700)
    else:
        os.mkdir(name, mode=0o700, dir_fd=folder)


def rmdir(folder, name):
    if os.name == 'nt':
        (folder / name).rmdir()
    else:
        os.rmdir(name, dir_fd=folder)


def open_file(folder, name, flags):
    if os.name == 'nt':
        return win_files.open_file(folder / name, flags)
    return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=folder)


def replace(folder, tmp, name):
    if os.name == 'nt':
        os.replace(folder / tmp, folder / name)
    else:
        os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)


def publish_new(folder, tmp, name):
    """Publish a complete file without replacing a concurrently created destination."""
    if os.name == 'nt':
        os.rename(folder / tmp, folder / name)  # Windows rename never overwrites.
    else:
        os.link(tmp, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
        os.unlink(tmp, dir_fd=folder)


def unlink(folder, name):
    if os.name == 'nt':
        (folder / name).unlink()
    else:
        os.unlink(name, dir_fd=folder)


def sync_directory(folder):
    # Windows _commit supports writable files, not directory handles.
    if os.name != 'nt':
        os.fsync(folder)


def sync_file(path):
    with path.open('r+b' if os.name == 'nt' else 'rb') as stream:
        os.fsync(stream.fileno())
