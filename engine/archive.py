"""Cold storage for story slots. Callers hold locked() for the whole operation.

The logical path is always NAME.sqlite, even while only NAME.sqlite.zst exists.
"""

from compression import zstd
from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import TemporaryDirectory

import local_files as files
from timeline import DB_VERSION


APPLICATION_ID = 0x4D574C44  # MWLD
CHUNK = 1024 * 1024
MAX_SIZE = 8 * 1024**3


@contextmanager
def locked(folder):
    folder.mkdir(exist_ok=True)
    with files.directory(folder) as root, files.locked(root):
        yield


def names(folder):
    return sorted({p.name.removesuffix('.zst').removesuffix('.sqlite')
                   for p in folder.iterdir() if p.name.endswith(('.sqlite', '.sqlite.zst'))})


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if files.linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f'{path.name} 必须是普通文件，不能是链接')
    return True


def stored(path):
    cold = path.with_suffix('.sqlite.zst')
    hot_exists, cold_exists = regular(path), regular(cold)
    if hot_exists and cold_exists:
        raise ValueError(f'{path.stem} 同时存在数据库和归档，请人工核对')
    if os.name == 'nt' and (hot_exists or cold_exists):
        actual = path if hot_exists else cold
        if actual.name not in os.listdir(path.parent):
            raise ValueError(f'请使用存档原名（含大小写）：{path.stem}')
    for suffix in ('-journal', '-wal', '-shm'):
        sidecar = path.with_name(path.name + suffix)
        if regular(sidecar):
            raise ValueError(f'存在 {sidecar.name}，请先关闭数据库并确认日志已合并')
    return path if hot_exists else cold if cold_exists else None


class MissingSave(ValueError):
    pass


def existing(path):
    source = stored(path)
    if source is None:
        raise MissingSave(f'存档不存在：{path.stem}')
    return source


class UnsupportedFormat(ValueError):
    def __init__(self, version):
        self.user_version = version
        super().__init__(f'不支持的数据库格式（user_version={version}，需要 MWLD/{DB_VERSION}）')


def _check_format(db):
    # Only inspect the physical container here. Rust owns the record encoding.
    db.execute('PRAGMA trusted_schema=OFF')
    version, = db.execute('PRAGMA user_version').fetchone()
    if (version != DB_VERSION or db.execute('PRAGMA application_id').fetchone() != (APPLICATION_ID,)
            or db.execute("SELECT type FROM sqlite_schema WHERE name='records'").fetchone() != ('table',)
            or list(db.execute('PRAGMA table_xinfo(records)')) != [
                (0, 'k', 'BLOB', 1, None, 1, 0), (1, 'v', 'BLOB', 1, None, 0, 0)]):
        raise UnsupportedFormat(version)


def _check(db):
    _check_format(db)
    if (db.execute('PRAGMA integrity_check').fetchone() != ('ok',)
            or db.execute('PRAGMA foreign_key_check').fetchone() is not None):
        raise ValueError('存档完整性检查失败')


def _check_nodes(path):
    """Check references on a private file, never reopen the exclusively locked source."""
    from native_db import NativeDB
    import timeline as tree

    with closing(NativeDB(path, 'ro')) as db, db:
        db.begin()
        info = db.info()
        if not info['save_id'] or info['active'] not in info['branches']:
            raise ValueError('存档没有有效的当前分支')
        steps = {}
        for node, parent, step in tree.nodes(db):
            if node == 0:
                if parent is not None or step != 0:
                    raise ValueError('存档起点无效')
            elif parent not in steps or step != steps[parent] + 1:
                raise ValueError('存档节点父链无效')
            steps[node] = step
        if (not steps or info['next'] != max(steps) + 1
                or any(pos['head'] not in steps for pos in info['branches'].values())
                or any(node not in steps for node in info['tags'].values())):
            raise ValueError('存档节点引用无效')


@contextmanager
def _container(path, *, exclusive=False):
    options = 'mode=rw' if exclusive else 'mode=ro&immutable=1'
    try:
        with closing(sqlite3.connect(f'{path.absolute().as_uri()}?{options}', uri=True, timeout=0)) as db:
            if exclusive:
                # Also refuse SQLite users outside the CLI/admin directory lock.
                db.execute('BEGIN EXCLUSIVE')
                existing(path)
            yield db
    except sqlite3.OperationalError as exc:
        raise OSError('存档无法读写或正在使用') from exc
    except sqlite3.Error as exc:
        raise ValueError('存档数据库格式错误或已损坏') from exc


def _inspect(path, *, full=False):
    with _container(path) as db:
        if full:
            _check(db)
        else:
            _check_format(db)


@contextmanager
def reserve(path, *, check=False):
    """Prevent concurrent database access while retiring a hot file."""
    stamp = _stamp(path)
    with _container(path, exclusive=True) as db:
        if check:
            _check(db)
        if os.name != 'nt':
            # Closing this descriptor also drops POSIX SQLite locks. Keep it open through publication.
            with path.open('rb') as src:
                yield src
            return
    # SQLite for Windows does not share DELETE. Close it under the directory
    # mutex, deny other readers/writers, then recheck the file and sidecars.
    import win_files
    with os.fdopen(win_files.open_file(path, os.O_RDONLY, share=win_files.SHARE_DELETE), 'rb') as src:
        if existing(path) != path or _stamp(path) != stamp:
            raise ValueError(f'存档已变化：{path.stem}')
        yield src


def _compress(src, target):
    size = os.fstat(src.fileno()).st_size
    if not 0 < size <= MAX_SIZE:
        raise ValueError('存档大小超出归档范围')
    compressor = zstd.ZstdCompressor(options={zstd.CompressionParameter.checksum_flag: 1})
    compressor.set_pledged_input_size(size)
    digest = hashlib.sha256()
    with target.open('xb') as dst:
        while chunk := src.read(CHUNK):
            digest.update(chunk)
            dst.write(compressor.compress(chunk))
        dst.write(compressor.flush())
    return digest.digest()


def _decode(source, output=None):
    """Require one complete checksummed frame, including when verifying a new archive."""
    digest = hashlib.sha256()
    decoder = zstd.ZstdDecompressor()
    with source.open('rb') as src:
        header = src.peek(18)[:18]
        size = zstd.get_frame_info(header).decompressed_size
        # Frame Header Descriptor bit 2 is the Zstandard Content_Checksum_flag.
        if not size or size > MAX_SIZE or not header[4] & 4:
            raise ValueError('归档缺少校验和或原始大小无效')
        total = 0
        while not decoder.eof:
            data = b''
            if decoder.needs_input:
                data = src.read(CHUNK)
                if not data:
                    raise ValueError('归档被截断')
            chunk = decoder.decompress(data, CHUNK)
            total += len(chunk)
            if total > size:
                raise ValueError('归档大小不符')
            digest.update(chunk)
            if output is not None:
                output.write(chunk)
        if total != size or decoder.unused_data or src.read(1):
            raise ValueError('归档大小不符或有多余数据')
    return digest.digest()


def _stamp(path):
    if path is None:
        return None
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _publish(path, staging, source, stamp):
    """Publish without replacement. A crash may leave both names, never neither."""
    target = path.with_suffix('.sqlite.zst') if source == path else path
    staging.chmod(0o600)
    files.sync_file(staging)
    if stored(path) != source or _stamp(source) != stamp:
        raise ValueError(f'存档已变化：{path.stem}')
    with files.directory(path.parent) as folder:
        os.link(staging, target)
        staging.unlink()
        files.sync_directory(folder)
        if source is not None:
            source.unlink()
            files.sync_directory(folder)


def pack(path):
    if existing(path) != path:
        raise ValueError(f'已经归档：{path.stem}')
    with TemporaryDirectory(dir=path.parent) as tmp, reserve(path, check=True) as src:
        staging = Path(tmp) / 'archive.zst'
        stamp = _stamp(path)
        try:
            digest = _compress(src, staging)
            verified = Path(tmp) / 'verified.sqlite'
            with verified.open('xb') as dst:
                if digest != _decode(staging, dst):
                    raise ValueError('归档回读与源文件不一致')
            _check_nodes(verified)
        except zstd.ZstdError as exc:
            raise ValueError(f'压缩失败：{exc}') from exc
        _publish(path, staging, path, stamp)


@contextmanager
def materialize(path, mode):
    """Yield a SQLite path. Publish cold writes only after commit and close."""
    if mode == 'rwc':
        source = stored(path)
        if source is not None:
            raise ValueError('已有同名存档')
    elif mode in ('ro', 'rw'):
        source = existing(path)
        if source == path:
            _inspect(path)
            yield path
            return
    else:
        raise ValueError('无效的数据库访问模式')

    with TemporaryDirectory(dir=path.parent) as tmp:
        staging = Path(tmp) / 'slot.sqlite'
        stamp = _stamp(source)
        if source is None:
            # Only this private staging name may be initialized as an empty file.
            staging.touch(mode=0o600, exist_ok=False)
        else:
            try:
                with staging.open('xb') as dst:
                    digest = _decode(source, dst)
            except zstd.ZstdError as exc:
                raise ValueError(f'归档损坏：{exc}') from exc
            with staging.open('rb') as src:
                if hashlib.file_digest(src, 'sha256').digest() != digest:
                    raise ValueError('解档回读与归档内容不一致')
            _inspect(staging, full=True)
            _check_nodes(staging)
        yield staging
        if mode != 'ro':
            if existing(staging) != staging:
                raise ValueError('存档暂存文件无效')
            _inspect(staging)
            if source is None:
                _check_nodes(staging)  # A schema without a committed root is not a save.
            _publish(path, staging, source, stamp)


def restore(path):
    if existing(path) == path:
        raise ValueError(f'未归档：{path.stem}')
    with materialize(path, 'rw'):
        pass


def delete(path):
    source = existing(path)
    if source == path:
        with reserve(path):
            source.unlink()
    else:
        source.unlink()
