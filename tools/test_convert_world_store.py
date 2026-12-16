"""Synthetic stores only. Exercise real archive, locking and publication code."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import io
from itertools import product
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import portalocker

if __package__:
    from . import convert_world_store as tool
else:
    import convert_world_store as tool


SUFFIXES = ('.sqlite', '.blobdb', '.sqlite.zst', '.blobdb.zst')
PAYLOAD = b'\0synthetic record\xff' * 512
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


def write_image(path, backend, value=PAYLOAD):
    if os.path.lexists(path):
        raise FileExistsError(path)
    if backend == 'blobdb':
        path.mkdir()
        (path / 'WORLDSTORE').write_bytes(b'meanwhile.lsm/1 blobdb\n')
        (path / 'data').mkdir()
        (path / 'data/CURRENT').write_bytes(b'MANIFEST-000001\n')
        (path / 'data/000001.blob').write_bytes(value)
    elif backend == 'sqlite':
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('PRAGMA application_id=0x4d574c44')
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE records(k BLOB NOT NULL PRIMARY KEY, v BLOB NOT NULL)')
            db.execute('INSERT INTO records VALUES (?, ?)', (b'key', value))
    else:
        raise AssertionError(backend)


def read_image(path, backend='sqlite'):
    path = Path(path)
    if backend == 'blobdb':
        return (path / 'data/000001.blob').read_bytes()
    if backend != 'sqlite':
        raise AssertionError(backend)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute('SELECT v FROM records').fetchone()[0]


def store_digest(path, backend):
    if backend == 'blobdb':
        # Emulate RocksDB making changes just by opening a store.
        (Path(path) / 'data/LOG').write_bytes(b'opened')
    return hashlib.sha256(read_image(path, backend)).hexdigest()


def copy_store(source, target, source_backend, target_backend):
    value = read_image(source, source_backend)
    write_image(Path(target), target_backend, value)
    return hashlib.sha256(value).hexdigest()


class ConversionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.out = self.root / 'out'
        self.out.mkdir()
        self.source = self.root / '原档.sqlite'
        self.target = self.out / '新档.sqlite'
        write_image(self.source, 'sqlite')
        self.original = self.source.read_bytes()
        self.native = Mock(copy_store=Mock(side_effect=copy_store), store_digest=Mock(side_effect=store_digest))
        self.enterContext(patch.object(tool, 'native', self.native))
        # Only the native timeline reader is substituted in the archive layer.
        self.enterContext(patch.object(tool.archive, '_check_nodes', side_effect=read_image))

    def tearDown(self):
        self.assertFalse(list(self.root.rglob('.convert-*')))
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_all_formats_and_private_copy(self):
        marker = self.root / 'CURRENT'
        marker.write_bytes(b'original')
        for src, dst in product(SUFFIXES, repeat=2):
            with self.subTest(source=src, target=dst):
                name = f'档 {SUFFIXES.index(src)}-{SUFFIXES.index(dst)}'
                source, target = self.root / (name + src), self.out / (name + dst)
                if src.endswith('.zst'):
                    with self.source.open('rb') as stream:
                        tool.archive._compress(stream, source)
                else:
                    write_image(source, src[1:])
                before = tool._manifest(source)
                self.assertEqual(tool.convert(source, target, expect_digest=DIGEST), DIGEST)
                self.assertEqual(before, tool._manifest(source))
                snap, stage, src_kind, dst_kind = self.native.copy_store.call_args.args
                self.assertTrue(Path(snap).is_relative_to(self.out))
                self.assertEqual(Path(stage).parent.parent, self.out)
                self.assertNotEqual(Path(stage), target)
                self.assertEqual(src_kind, 'blobdb' if src == '.blobdb' else 'sqlite')
                self.assertEqual(dst_kind, 'blobdb' if dst == '.blobdb' else 'sqlite')
                if dst.endswith('.zst'):
                    with TemporaryDirectory(dir=self.root) as tmp:
                        image = Path(tmp) / 'probe.sqlite'
                        with image.open('xb') as writer:
                            tool.archive._decode(target, writer)
                        self.assertEqual(read_image(image), PAYLOAD)
                else:
                    self.assertEqual(read_image(target, dst_kind), PAYLOAD)
                if os.name != 'nt':
                    self.assertEqual(target.stat().st_mode & 0o777, 0o700 if dst == '.blobdb' else 0o600)
        self.assertEqual(marker.read_bytes(), b'original')

    def test_cli_and_expected_digest(self):
        out, err = io.StringIO(), io.StringIO()
        args = [str(self.source), str(self.target), '--expect-digest']
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(tool.main(args + ['wrong']), 1)
            self.assertIn('预期', err.getvalue())
            self.native.copy_store.assert_not_called()
            self.assertFalse(self.target.exists())
            self.assertEqual(tool.main(args + [DIGEST]), 0)
        self.assertEqual(out.getvalue(), DIGEST + '\n')

    def test_four_suffix_collisions_both_ends(self):
        for a, b in product(SUFFIXES, repeat=2):
            with self.subTest(existing=a, requested=b), TemporaryDirectory(dir=self.out) as folder:
                existing = Path(folder) / ('slot' + a)
                if a == '.blobdb':
                    write_image(existing, 'blobdb')
                else:
                    existing.write_bytes(b'keep')
                before = tool._manifest(existing)
                with self.assertRaises((OSError, ValueError)):
                    tool.convert(self.source, Path(folder) / ('slot' + b))
                self.assertEqual(tool._manifest(existing), before)
        for suffix in SUFFIXES:
            with self.assertRaises((OSError, ValueError)):
                tool.convert(self.source, self.source.with_suffix(suffix))
        self.source.with_suffix('.blobdb.zst').touch()
        with self.assertRaises(ValueError):
            tool.convert(self.source, self.target)
        self.native.store_digest.assert_not_called()

    def test_paths_sidecars_and_missing_extension(self):
        for path in ('bad.db', 'bad.zst', 'bad.sqlite.zst.zst', '.sqlite', 'out/../bad.sqlite', 'missing/a.sqlite'):
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                tool.convert(self.source, self.root / path)
        self.assertFalse((self.root / 'missing').exists())
        with self.assertRaises(FileNotFoundError):
            tool.convert(self.source.with_suffix('.sqlite.zst'), self.target)
        for path, suffix in product((self.source, self.target), ('-wal', '-shm', '-journal')):
            log = path.with_name(path.name + suffix)
            log.write_bytes(b'keep')
            with self.assertRaises(ValueError):
                tool.convert(self.source, self.target.with_suffix('.blobdb'))
            self.assertEqual(log.read_bytes(), b'keep')
            log.unlink()
        with patch.object(tool, 'native', object()), self.assertRaisesRegex(RuntimeError, 'copy_store'):
            tool.convert(self.source, self.target)
        self.native.store_digest.assert_not_called()

    @unittest.skipIf(os.name == 'nt', 'creating symlinks may require privileges')
    def test_links_and_nested_stores(self):
        blob = self.root / 'closed.blobdb'
        write_image(blob, 'blobdb')
        alias = self.root / 'alias'
        alias.symlink_to(self.out, target_is_directory=True)
        link = self.root / 'link.sqlite'
        link.symlink_to(self.source)
        self.target.symlink_to(self.out / 'missing')
        for source, target in [(link, self.out / 'ok.sqlite'), (self.source, alias / 'new.sqlite'),
                               (self.source, self.target), (blob, blob / 'data/new.sqlite')]:
            with self.assertRaises((OSError, ValueError)):
                tool.convert(source, target)
        self.assertTrue(self.target.is_symlink())
        (blob / 'data/ref').symlink_to(self.source)
        with self.assertRaises(ValueError):
            tool.convert(blob, self.out / 'copy.blobdb')
        os.link(self.source, self.root / 'hard.sqlite')
        with self.assertRaises(ValueError):
            tool.convert(self.source, self.out / 'hard-copy.sqlite')
        self.native.store_digest.assert_not_called()

    def test_deployment_leases_and_directory_lock_order(self):
        leases = [folder / '.accounts.lock' for folder in (self.root, self.out)]
        for lease in leases:
            lease.touch(mode=0o600)
            with lease.open('r+b') as stream:
                portalocker.lock(stream, portalocker.LOCK_SH | portalocker.LOCK_NB)
                with self.assertRaisesRegex(ValueError, '停服'):
                    tool.convert(self.source, self.target)
        self.native.store_digest.assert_not_called()
        with patch.object(tool.archive, 'locked', wraps=tool.archive.locked) as locked:
            tool.convert(self.source, self.target)
            order = locked.call_args_list.copy()
            self.assertEqual(len(order), 2)
            locked.reset_mock()
            tool.convert(self.target, self.root / 'return.sqlite')
            self.assertEqual(locked.call_args_list, order)
            locked.reset_mock()
            tool.convert(self.source, self.root / 'other.sqlite')
            locked.assert_called_once_with(self.root)

    def test_invalid_deployment_and_busy_blob(self):
        blob = self.root / 'busy.blobdb'
        write_image(blob, 'blobdb')
        with (blob / 'WORLDSTORE').open('r+b') as marker:
            portalocker.lock(marker, portalocker.LOCK_EX | portalocker.LOCK_NB)
            with self.assertRaises((portalocker.exceptions.LockException, OSError, ValueError)):
                tool.convert(blob, self.target)
        (self.root / '.story-deployment').touch()
        with self.assertRaises(FileNotFoundError):
            tool.convert(self.source, self.target)
        lease = self.root / '.accounts.lock'
        self.assertFalse(lease.exists())
        lease.touch(mode=0o600)
        (self.root / '.switching').touch()
        with self.assertRaisesRegex(ValueError, '切换未完成'):
            tool.convert(self.source, self.target)
        os.link(lease, self.root / 'lease-alias')
        with self.assertRaisesRegex(ValueError, '锁文件无效'):
            tool.convert(self.source, self.target)
        self.native.store_digest.assert_not_called()

    def test_corrupt_archive_and_bad_container(self):
        cold = self.root / 'bad.blobdb.zst'
        with self.source.open('rb') as stream:
            tool.archive._compress(stream, cold)
        cold.write_bytes(cold.read_bytes()[:-1])
        bad = self.root / 'bad-schema.sqlite'
        bad.touch()
        for path in (cold, bad):
            with self.assertRaises(ValueError):
                tool.convert(path, self.target)
        self.assertFalse(self.target.exists())
        self.native.store_digest.assert_not_called()

    def test_bad_snapshot_and_staged_sidecar(self):
        with patch.object(hashlib, 'file_digest', return_value=hashlib.sha256(b'corrupt')):
            with self.assertRaisesRegex(ValueError, '副本回读'):
                tool.convert(self.source, self.target)
        self.native.store_digest.assert_not_called()
        self.assertFalse(self.target.exists())

        def reopen(path, backend):
            result = store_digest(path, backend)
            if Path(path).name == 'target.sqlite':
                Path(str(path) + '-wal').touch()
            return result

        self.native.store_digest.side_effect = reopen
        with self.assertRaisesRegex(ValueError, '-wal'):
            tool.convert(self.source, self.target)
        self.assertFalse(self.target.exists())

    def test_private_staging_and_lease_held_during_copy(self):
        lease = self.root / '.accounts.lock'
        lease.touch(mode=0o600)

        def check(*args):
            snapshot, staging = map(Path, args[:2])
            self.assertFalse(staging.exists())
            self.assertFalse(self.target.exists())
            self.assertEqual(staging.parent, snapshot.parent)
            if os.name != 'nt':
                self.assertEqual(staging.parent.stat().st_mode & 0o777, 0o700)
            with lease.open('r+b') as stream, self.assertRaises(portalocker.exceptions.LockException):
                portalocker.lock(stream, portalocker.LOCK_SH | portalocker.LOCK_NB)
            return copy_store(*args)

        self.native.copy_store.side_effect = check
        self.assertEqual(tool.convert(self.source, self.target), DIGEST)
        with lease.open('r+b') as stream:
            portalocker.lock(stream, portalocker.LOCK_SH | portalocker.LOCK_NB)

    def test_partial_copy_bad_digest_and_reread_failure(self):
        def fail(*args):
            copy_store(*args)
            raise RuntimeError('partial')

        for effect in (fail, lambda *args: 'wrong', copy_store):
            self.native.copy_store.side_effect = effect
            self.native.store_digest.side_effect = [DIGEST, 'wrong']
            with self.assertRaises((RuntimeError, ValueError)):
                tool.convert(self.source, self.target)
            self.assertFalse(self.target.exists())

    def test_source_change_or_late_format_conflict(self):
        for path in (self.root / 'working.sqlite', self.target.with_suffix('.blobdb.zst')):
            source = self.root / 'working.sqlite'
            source.write_bytes(self.original)

            def interfere(*args):
                result = copy_store(*args)
                path.write_bytes(b'concurrent')
                return result

            self.native.copy_store.side_effect = interfere
            with self.assertRaises((OSError, ValueError)):
                tool.convert(source, self.target)
            self.assertEqual(path.read_bytes(), b'concurrent')
            self.assertFalse(self.target.exists())

    def test_atomic_no_replace_even_after_last_check(self):
        real_link = os.link

        def race(src, dst):
            dst.write_bytes(b'concurrent')
            real_link(src, dst)

        with patch.object(os, 'link', side_effect=race), self.assertRaises(FileExistsError):
            tool.convert(self.source, self.target)
        self.assertEqual(self.target.read_bytes(), b'concurrent')
        publish = tool.archive.publish_blob
        blob = self.out / 'occupied.blobdb'

        def race_blob(src, dst):
            dst.mkdir()
            publish(src, dst)

        with patch.object(tool.archive, 'publish_blob', side_effect=race_blob), self.assertRaises(OSError):
            tool.convert(self.source, blob)
        self.assertEqual(list(blob.iterdir()), [])

    def test_sync_failure_before_and_after_publication(self):
        for function in ('sync_file', 'sync_directory'):
            with patch.object(tool.local_files, function, side_effect=OSError('sync failed')):
                with self.assertRaisesRegex(OSError, 'sync failed'):
                    tool.convert(self.source, self.target)
            self.assertEqual(self.target.exists(), function == 'sync_directory')
        self.assertEqual(read_image(self.target), PAYLOAD)


if __name__ == '__main__':
    unittest.main()
