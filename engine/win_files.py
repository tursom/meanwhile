"""Windows local filesystem operations; imported only on Windows."""

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as w
import msvcrt
import os
import stat


_kernel = ct.WinDLL('kernel32', use_last_error=True)


def _api(name, result, *args):
    fn = getattr(_kernel, name)
    fn.argtypes, fn.restype = args, result
    return fn


_open = _api('CreateFileW', w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
_info = _api('GetFileInformationByHandleEx', w.BOOL, w.HANDLE, ct.c_int, w.LPVOID, w.DWORD)
_set_info = _api('SetFileInformationByHandle', w.BOOL, w.HANDLE, ct.c_int, w.LPVOID, w.DWORD)
_close = _api('CloseHandle', w.BOOL, w.HANDLE)
_mutex = _api('CreateMutexW', w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
_wait = _api('WaitForSingleObject', w.DWORD, w.HANDLE, w.DWORD)
_release = _api('ReleaseMutex', w.BOOL, w.HANDLE)

READ, WRITE = 0x80000000, 0x40000000
SHARE_READ, SHARE_WRITE, SHARE_DELETE = 1, 2, 4
CREATE_NEW, OPEN_EXISTING, OPEN_ALWAYS = 1, 3, 4
OPEN_REPARSE_POINT, BACKUP_SEMANTICS = 0x00200000, 0x02000000


class _RenameInfo(ct.Structure):
    _fields_ = [('Flags', w.DWORD), ('RootDirectory', w.HANDLE), ('FileNameLength', w.DWORD),
                ('FileName', w.WCHAR * 1)]


def replace_reserved(source, target):
    """Replace an open, DELETE-shared target without dropping its reservation."""
    # MoveFileEx (os.replace) cannot replace an open target, even with SHARE_DELETE.
    name = str(target.absolute()).encode('utf-16-le')
    buf = ct.create_string_buffer(ct.sizeof(_RenameInfo) + len(name))
    info = _RenameInfo.from_buffer(buf)
    info.Flags = 0x1 | 0x2  # FILE_RENAME_FLAG_REPLACE_IF_EXISTS | FILE_RENAME_FLAG_POSIX_SEMANTICS
    info.FileNameLength = len(name)
    ct.memmove(ct.addressof(buf) + _RenameInfo.FileName.offset, name, len(name))
    handle = _handle(source, 0x10000 | 0x80, 0)  # DELETE | FILE_READ_ATTRIBUTES
    try:
        if not _set_info(handle, 22, buf, ct.sizeof(buf)):  # FileRenameInfoEx
            raise ct.WinError(ct.get_last_error())
    finally:
        _close(handle)


def _handle(path, access, share, disposition=OPEN_EXISTING, *, directory=False):
    if os.path.isreserved(path.name):
        raise ValueError(f'Windows 保留文件名：{path.name}')
    flags = OPEN_REPARSE_POINT | (BACKUP_SEMANTICS if directory else 0)
    handle = _open(str(path), access, share, None, disposition, flags, None)
    if handle == w.HANDLE(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        # Inspect the opened object itself, never follow a junction or symlink.
        attributes = (w.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
        if not _info(handle, 9, attributes, ct.sizeof(attributes)):
            raise ct.WinError(ct.get_last_error())
        if (attributes[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or bool(attributes[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != directory):
            raise ValueError(f'文件类型无效或为重解析点：{path.name}')
        return handle
    except BaseException:
        _close(handle)
        raise


@contextmanager
def pin(path):
    handle = _handle(path, 0x80, SHARE_READ | SHARE_WRITE, directory=True)  # FILE_READ_ATTRIBUTES
    try:
        yield
    finally:
        _close(handle)


@contextmanager
def mutex(folder):
    info = folder.stat()
    name = f'Global\\Meanwhile-{info.st_dev:x}-{info.st_ino:x}'
    handle = _mutex(None, False, name)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    try:
        result = _wait(handle, 0xffffffff)
        if result not in (0, 0x80):  # acquired, or abandoned by a terminated process
            raise ct.WinError(ct.get_last_error())
        try:
            yield
        finally:
            _release(handle)
    finally:
        _close(handle)


def open_file(path, flags, *, share=None):
    access = READ | WRITE if flags & os.O_RDWR else WRITE if flags & os.O_WRONLY else READ
    disposition = CREATE_NEW if flags & os.O_EXCL else OPEN_ALWAYS if flags & os.O_CREAT else OPEN_EXISTING
    if share is None:
        # Readers may outlive atomic replacement. Writers must pin the stable lock file.
        share = SHARE_READ | SHARE_WRITE | (SHARE_DELETE if access == READ else 0)
    handle = _handle(path, access | 0x80, share, disposition)
    try:
        return msvcrt.open_osfhandle(handle, os.O_BINARY | (flags & (os.O_WRONLY | os.O_RDWR)))
    except BaseException:
        _close(handle)
        raise
