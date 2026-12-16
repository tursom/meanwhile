"""Offline migration, backup and restore of one closed native world store."""
import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory

import portalocker

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
import archive
import local_files
import meanwhile_native as native


HOT = {'.sqlite': 'sqlite', '.blobdb': 'blobdb'}


def _hot(path):
    return path.with_suffix('') if path.suffix == '.zst' else path


def _path(value):
    path = Path(value).absolute()  # Do not resolve away links before checking them.
    hot = _hot(path)
    if (hot.suffix not in HOT or not hot.stem.strip() or hot.stem in ('.', '..')
            or '..' in path.parts or (os.name == 'nt' and os.path.isreserved(path))):
        raise ValueError(f'请指定 NAME.sqlite[.zst] 或 NAME.blobdb[.zst] 路径，不能含 .. 路径段：{path}')
    return path


def _present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


@contextmanager
def _deployment_lock(lease):
    info = lease.lstat()
    if local_files.linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f'数据目录锁文件无效：{lease}')
    with local_files.directory(lease.parent) as directory:
        fd = local_files.open_file(directory, lease.name, os.O_RDWR)
    with os.fdopen(fd, 'r+b') as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError(f'数据目录锁已变化：{lease}')
        try:
            portalocker.lock(stream, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except portalocker.exceptions.LockException as exc:
            raise ValueError(f'无法独占数据目录，请先停服并关闭其他命令：{lease.parent}') from exc
        if _present(lease.parent / '.switching'):
            raise ValueError(f'部署切换未完成：{lease.parent}')
        yield


@contextmanager
def _locked(source, target):
    # The server holds a shared deployment lease even between slot operations.
    # Only inspect ancestors of the two explicit paths. Never open an account DB.
    leases = set()
    folders = {}
    for path in (source, target):
        for folder in reversed(path.parents):
            info = folder.lstat()
            if local_files.linked(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError(f'路径含链接或非目录：{folder}')
            if folder.name.lower().endswith('.blobdb'):
                raise ValueError(f'不能在 BlobDB 存档内操作：{folder}')
            lease = folder / '.accounts.lock'
            if _present(lease) or _present(folder / '.story-deployment'):
                leases.add(lease)
            if folder == path.parent:
                # Deduplicate aliases and lock in the same order in both directions.
                folders[info.st_dev, info.st_ino] = folder

    with ExitStack() as stack:
        for lease in sorted(leases):
            stack.enter_context(_deployment_lock(lease))
        for key, folder in sorted(folders.items()):
            stack.enter_context(archive.locked(folder))
            info = folder.lstat()
            if local_files.linked(info) or (info.st_dev, info.st_ino) != key:
                raise ValueError(f'存档目录已变化：{folder}')
        yield


def _slot(path, *, new=False):
    # Use the logical hot name for the engine's four-way collision, link and
    # SQLite sidecar checks. Never silently fall back to a different physical path.
    stored = archive.stored(_hot(path))
    if new:
        if stored is not None:
            raise FileExistsError(f'已有同名存档：{stored}')
    elif stored != path:
        raise FileNotFoundError(f'未找到指定格式的存档：{path}')


def _manifest(path):
    """Reject links and special files before any copying or native open."""
    _slot(path)
    entries = {}

    def visit(entry):
        info = entry.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        if (local_files.linked(info) or (entry == path and directory != (path.suffix == '.blobdb'))
                or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))):
            raise ValueError(f'存档类型错误，或含链接、特殊文件：{entry}')
        entries[entry.relative_to(path)] = (directory, info.st_dev, info.st_ino, info.st_size,
                                            info.st_mtime_ns, info.st_ctime_ns)
        if directory:
            for child in entry.iterdir():
                visit(child)

    visit(path)
    return entries


def _snapshot(source, dest, entries):
    # Opening an LSM can write logs or compact files. Give native code a private,
    # byte-verified copy, including the marker and all data files, never the original.
    for relative, (directory, device, inode, *_) in entries.items():
        src, dst = source / relative, dest / relative
        if directory:
            dst.mkdir(mode=0o700)
            continue
        digest = hashlib.sha256()
        with local_files.directory(src.parent) as parent:
            fd = local_files.open_file(parent, src.name, os.O_RDONLY)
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


@contextmanager
def _image(path):
    # Both cold suffixes carry a SQLite image. Decode only the private copy.
    if path.suffix == '.zst':
        with archive.materialize(_hot(path), 'ro') as image:
            yield image
    else:
        if path.suffix == '.sqlite':
            archive._inspect(path, full=True)
        yield path


def _digest(path):
    _slot(path)
    with _image(path) as image:
        result = native.store_digest(str(image), HOT[image.suffix])
    _slot(path)  # Reopening must leave a closed, self-contained store.
    return result


def _publish(staging, target):
    if target.suffix == '.blobdb':
        _slot(target, new=True)
        archive.publish_blob(staging, target)
    else:
        staging.chmod(0o600)
        local_files.sync_file(staging)
        _slot(target, new=True)
        with local_files.directory(target.parent) as folder:
            os.link(staging, target)
            staging.unlink()  # Only remove our private name, never a published path.
            local_files.sync_directory(folder)


def convert(source, target, *, expect_digest=None):
    """Return the logical digest after publishing a verified new store."""
    source, target = _path(source), _path(target)
    with _locked(source, target), ExitStack() as locks:
        entries = _manifest(source)
        if source.suffix == '.blobdb':
            # A shared marker lock excludes the native owner's exclusive lock.
            marker = locks.enter_context((source / 'WORLDSTORE').open('rb'))
            try:
                portalocker.lock(marker, portalocker.LOCK_SH | portalocker.LOCK_NB)
            except portalocker.exceptions.LockException as exc:
                raise ValueError(f'无法锁定 BlobDB，请先关闭所有连接：{source}') from exc
        _slot(target, new=True)
        if not all(callable(getattr(native, name, None)) for name in ('copy_store', 'store_digest')):
            raise RuntimeError('请安装提供 copy_store 和 store_digest 的配套 meanwhile_native 扩展')
        if target.suffix == '.blobdb' and not callable(getattr(archive, 'publish_blob', None)):
            raise RuntimeError('请使用提供 archive.publish_blob 的配套引擎')

        with TemporaryDirectory(dir=target.parent, prefix='.convert-') as work:
            snapshot = Path(work) / ('source.sqlite.zst' if source.suffix == '.zst' else 'source' + source.suffix)
            staging = Path(work) / ('target.sqlite' if target.suffix == '.zst' else 'target' + target.suffix)
            _snapshot(source, snapshot, entries)
            with _image(snapshot) as image:
                backend = HOT[image.suffix]
                digest = native.store_digest(str(image), backend)
                if not isinstance(digest, str) or not digest.strip():
                    raise ValueError('原生扩展返回的源档摘要无效')
                if expect_digest is not None and digest != expect_digest:
                    raise ValueError('源档摘要与预期不一致')
                copied = native.copy_store(str(image), str(staging), backend, HOT[staging.suffix])
                if copied != digest:
                    raise ValueError('复制摘要与源档不一致')
            if target.suffix == '.zst':
                _slot(staging)
                archive.pack(staging)  # Only retire our own temporary SQLite image.
                staging = staging.with_suffix('.sqlite.zst')
            if _digest(staging) != digest:
                raise ValueError('目标回读摘要与源档不一致')
            if _manifest(source) != entries:
                raise ValueError('源档在转换期间发生变化')
            _publish(staging, target)
    return digest


def main(argv=None):
    parser = argparse.ArgumentParser(description='停服后在可信本机复制或转换存档，保留源档，禁止覆盖')
    parser.add_argument('source', help='已有 NAME.sqlite[.zst] 或 NAME.blobdb[.zst] 存档')
    parser.add_argument('target', help='新 NAME.sqlite[.zst] 或 NAME.blobdb[.zst] 路径，父目录须存在')
    parser.add_argument('--expect-digest', help='恢复前核对备份时记录的逻辑摘要')
    args = parser.parse_args(argv)
    try:
        print(convert(args.source, args.target, expect_digest=args.expect_digest))
    except Exception as exc:
        print(f'转换失败：{exc}。请先核对源和目标现状，勿盲目重试。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
