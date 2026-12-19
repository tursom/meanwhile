"""Offline whole-store migration for closed Meanwhile v2 stores on Linux.

Use trusted directories and stop all writers. NAME.sqlite and NAME.blobdb are
hot. Either suffix plus .zst denotes a native meanwhile.store/2 archive. A
LocalWorkspaces `store` file or directory is also accepted as input. Supply the original
StoreOptions (genesis docs, roots, bridges and binding_keys) or workspace
manifest via --options on both export and restore. Keep it separately. The
archive includes private data and, for config/4, historical blueprint locks.
It excludes host accounts, approval keys and live continuations.
No v1 input or JSONL import is supported. Requires the zstd executable.
"""
import argparse
from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)
from meanwhile.contracts import StoreOptions
from tools.v2_workspace_check import inspect_history, opened, require_existing_copy


HOT = {'.sqlite': 'sqlite', '.blobdb': 'blobdb'}
SUFFIXES = ('.sqlite', '.blobdb', '.sqlite.zst', '.blobdb.zst')


def _hot(path):
    return path.with_suffix('') if path.suffix == '.zst' else path


def _path(value, *, source=False):
    path = Path(value).absolute()  # Keep links and .. visible for validation.
    hot = _hot(path)
    if '..' in path.parts or not hot.stem.strip() or hot.stem in ('.', '..') or (
            hot.suffix not in HOT and not (source and path.name == 'store')):
        raise ValueError(f'请指定 NAME.sqlite[.zst] 或 NAME.blobdb[.zst] 路径，不能含 .. 路径段：{path}')
    return path


def _present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _slot(path, *, new=False):
    hot = _hot(path)
    candidates = [hot.with_suffix(s) for s in SUFFIXES]
    sqlite_paths = [hot.with_suffix('.sqlite')]
    if hot.stem == 'store':
        candidates.append(path.with_name('store'))
        sqlite_paths.append(path.with_name('store'))
    for sqlite in sqlite_paths:
        for suffix in ('-wal', '-shm', '-journal'):
            sidecar = sqlite.with_name(sqlite.name + suffix)
            if _present(sidecar):
                raise ValueError(f'检测到 SQLite 旁文件，请确认已安全停服：{sidecar}')
    found = [p for p in candidates if _present(p)]
    if len(found) > 1:
        raise ValueError(f'同名存档冲突：{found}')
    if new and found:
        raise FileExistsError(found[0])
    if not new and found != [path]:
        raise FileNotFoundError(path)


def _folders(paths):
    folders, leases = {}, {}
    for path in paths:
        for folder in reversed(path.parents):
            info = folder.lstat()
            if (not stat.S_ISDIR(info.st_mode) or folder.name.lower().endswith('.blobdb')
                    or _present(folder / 'WORLDSTORE')):
                raise ValueError(f'路径含链接、非目录或嵌套存档：{folder}')
            if folder == path.parent:
                folders[info.st_dev, info.st_ino] = folder
            for name in ('.writer', '.accounts.lock'):
                lease = folder / name
                if _present(lease) or (name == '.accounts.lock' and _present(folder / '.story-deployment')):
                    lock = lease.lstat()
                    leases[lease] = lock.st_dev, lock.st_ino
            if _present(folder / '.switching'):
                raise ValueError(f'部署切换未完成：{folder}')
    return folders, leases


def _lock(stack, path, *, directory=False, shared=False):
    info = path.lstat()
    if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise ValueError(f'锁文件无效：{path}')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | (os.O_DIRECTORY if directory else os.O_NONBLOCK))
    stack.callback(os.close, fd)
    if not os.path.samestat(info, os.fstat(fd)):
        raise ValueError(f'锁文件已变化：{path}')
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ValueError(f'无法锁定，请先停服并关闭其他命令：{path}') from exc


@contextmanager
def _locked(source, target):
    paths = (source, target)
    folders, leases = _folders(paths)
    with ExitStack() as locks:
        for lease in sorted(leases):
            _lock(locks, lease)
        for _, folder in sorted(folders.items()):
            _lock(locks, folder, directory=True)
        if _folders(paths) != (folders, leases):
            raise ValueError('存档目录已变化')
        entries = _manifest(source)
        if entries[Path('.')][0]:
            _lock(locks, source / 'WORLDSTORE', shared=True)
        _slot(target, new=True)
        yield entries, (folders, leases)


def _manifest(path):
    """Reject links and special files before any copying or native open."""
    _slot(path)
    entries = {}

    def visit(entry):
        info = entry.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        if ((entry == path and ((path.name != 'store' and directory != (path.suffix == '.blobdb'))
                                or (not directory and not info.st_size)))
                or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))):
            raise ValueError(f'存档类型错误、空文件或含链接、特殊文件：{entry}')
        entries[entry.relative_to(path)] = (directory, info.st_dev, info.st_ino, info.st_size,
                                            info.st_mtime_ns, info.st_ctime_ns)
        if directory:
            for child in entry.iterdir():
                visit(child)

    visit(path)
    return entries


def _snapshot(source, dest, entries):
    # Both SQLite WAL and RocksDB can write during open. Only open a verified
    # private copy, including the marker and all data files, in the native API.
    for relative, (directory, device, inode, *_) in entries.items():
        src, dst = source / relative, dest / relative
        if directory:
            dst.mkdir(mode=0o700)
            continue
        digest = hashlib.sha256()
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as reader, dst.open('xb') as writer:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (device, inode):
                raise ValueError(f'源文件已变化：{src}')
            while chunk := reader.read(1024 * 1024):
                digest.update(chunk)
                writer.write(chunk)
        with dst.open('rb') as reader:
            if hashlib.file_digest(reader, 'sha256').digest() != digest.digest():
                raise ValueError(f'源档副本回读校验失败：{src}')


def _archive_digest(path):
    # Hash the stable, ordered v2 KV stream, independent of zstd version/level.
    # Native restore checks its framing, embedded checksum and configuration.
    with path.open('rb') as source, subprocess.Popen(
            ['zstd', '-qdc'], stdin=source, stdout=subprocess.PIPE) as process:
        digest = hashlib.file_digest(process.stdout, 'sha256').hexdigest()
        if process.wait():
            raise ValueError('归档解压失败')
        return digest


@contextmanager
def _opened(path, options):
    with opened(f'{HOT[path.suffix]}:{path}', options) as engine:
        yield engine
    _slot(path)


def _transfer(snapshot, target, options, expect_digest):
    work = snapshot.parent
    cold = snapshot.suffix == '.zst'
    archive = snapshot if cold else work / 'archive.sqlite.zst'
    # Restore requires a persistent store with the matching pack and bridge lock.
    driver = work / 'driver.sqlite' if cold else snapshot
    restored = work / ('target' + _hot(target).suffix)
    if not cold:
        require_existing_copy(f'{HOT[snapshot.suffix]}:{snapshot}', options)
    # A blank restore driver has no imported graph. Check the binding keys
    # against the actual restored store below, never against the driver.
    driver_options = options.model_copy(update={'binding_keys': []}) if cold else options
    with _opened(driver, driver_options) as db:
        if not cold:
            db.manage('store', dict(cmd='archive', archive_path=str(archive)))
        digest = _archive_digest(archive)
        if expect_digest is not None and digest != expect_digest:
            raise ValueError('源档摘要与预期不一致')
        db.manage('store', dict(cmd='restore', archive_path=str(archive),
                                target_uri=f'{HOT[restored.suffix]}:{restored}'))
    # Even for cold -> cold, restore, close, reopen and read back every KV.
    check = work / 'check.zst'
    _manifest(restored)
    with _opened(restored, options) as db:
        if options.roots is not None:
            inspect_history(db, options)
        else:
            db.manage('store', {'cmd': 'list_branches'})
        db.manage('store', dict(cmd='archive', archive_path=str(check)))
    if _archive_digest(check) != digest:
        raise ValueError('目标回读摘要与源档不一致')
    return (archive if target.suffix == '.zst' else restored), digest


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish_blob(staging, target):
    # POSIX rename can silently replace a racing empty directory. Fail closed
    # on filesystems without Linux renameat2(RENAME_NOREPLACE).
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    at_fdcwd, no_replace = -100, 1
    if rename(at_fdcwd, os.fsencode(staging), at_fdcwd, os.fsencode(target), no_replace):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


def _prepare(staging):
    for relative, (directory, *_) in reversed(_manifest(staging).items()):
        entry = staging / relative
        entry.chmod(0o700 if directory else 0o600)
        _sync(entry)


def _publish(staging, target):
    _slot(target, new=True)
    if target.suffix == '.blobdb':
        _publish_blob(staging, target)
    else:
        os.link(staging, target)
        staging.unlink()
    _sync(target.parent)


def convert(source, target, *, expect_digest=None, options=None):
    """Return the SHA-256 of the native archive stream after no-replace publication."""
    source, target = _path(source, source=True), _path(target)
    options = StoreOptions() if options is None else StoreOptions.model_validate(options)
    if options.initial_nodes or options.initial_components or options.initial_edges or options.initial_bindings:
        raise ValueError('迁移时禁止初始化节点、组件、边或绑定')
    with _locked(source, target) as (entries, locked), TemporaryDirectory(dir=target.parent, prefix='.convert-') as work:
        suffix = '.sqlite.zst' if source.suffix == '.zst' else '.blobdb' if entries[Path('.')][0] else '.sqlite'
        snapshot = Path(work) / ('source' + suffix)
        _snapshot(source, snapshot, entries)
        staging, digest = _transfer(snapshot, target, options, expect_digest)
        _prepare(staging)
        if _folders((source, target)) != locked:
            raise ValueError('存档目录或锁文件已变化')
        if _manifest(source) != entries:
            raise ValueError('源档在转换期间发生变化')
        _publish(staging, target)
    return digest


def read_options(path):
    if path is None:
        return StoreOptions()
    data = json.loads(path.read_bytes())
    if isinstance(data, dict) and {'docs', 'id', 'scopes'} <= data.keys():
        data = {k: v for k, v in data.items() if k not in ('id', 'instance_id', 'scopes', 'storage', 'source', 'roots_origin')}
    return StoreOptions.model_validate(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('source', help='已关闭的 v2 存储或归档')
    parser.add_argument('target', help='新 NAME.sqlite[.zst] 或 NAME.blobdb[.zst] 路径，父目录须存在')
    parser.add_argument('--options', type=Path, help='原始蓝图和桥接配置 JSON 或工作区 manifest.json')
    parser.add_argument('--expect-digest', help='恢复前核对备份时记录的 SHA-256')
    args = parser.parse_args(argv)
    try:
        print(convert(args.source, args.target, expect_digest=args.expect_digest, options=read_options(args.options)))
    except Exception as exc:
        print(f'转换失败：{exc}。请先核对源和目标现状，勿盲目重试。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
