"""Full-store copies, including history outside every branch and tag."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import meanwhile_native as native


def call(db, op, **fields):
    return json.loads(db.execute(json.dumps(dict(op=op, **fields))))


def raw_digest(path):
    digest = hashlib.sha256(b'meanwhile/world-store/1\0')
    with closing(sqlite3.connect(path)) as db:
        for row in db.execute('SELECT k,v FROM records ORDER BY k'):
            for field in row:
                digest.update(len(field).to_bytes(8, 'big'))
                digest.update(field)
    return digest.hexdigest()


class StoreCopyTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.source = self.root / '原档.sqlite'
        with closing(native.World(self.source, create=True)) as db:
            base = call(db, 'start', save_id='original', state={'step': 0},
                        private={'secret': 'initial'})['branches']['main']
            call(db, 'commit', turn=dict(branch='main', expected=base, request_id='one',
                 edits=[dict(op='set_private', path=['secret'], value='detached')],
                 summary={'step': 1}, result={'rendered': '雨', 'text': '《雨》\n'}))
            call(db, 'undo', branch='main', expected={'head': 1, 'revision': 1})
            call(db, 'fork', name='side', node=0)
            call(db, 'tag', name='start', node=0)
            call(db, 'checkout', branch='side')
            self.info = call(db, 'preference', name='length', value='short')
            self.receipt = call(db, 'receipt', request_id='one')

    def check_world(self, path, backend):
        db = native.World(path, mode='ro') if backend == 'sqlite' else native.World.lsm(path, backend)
        with closing(db):
            self.assertEqual(call(db, 'info'), self.info)
            self.assertEqual(call(db, 'check_timeline'), 2)
            self.assertEqual(call(db, 'receipt', request_id='one'), self.receipt)
            self.assertEqual(call(db, 'read', node=1, section='private', path=['secret']), 'detached')

    def test_sqlite_snapshot_and_new_path_only(self):
        expected = raw_digest(self.source)
        with closing(sqlite3.connect(self.source)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.execute('DELETE FROM records')
            self.assertEqual(native.store_digest(path=self.source, backend='sqlite'), expected)
            dest = self.root / 'copy'
            digest = native.copy_store(source_path=str(self.source), target_path=dest,
                                       source_backend='sqlite', target_backend='sqlite')
            self.assertEqual(digest, expected)
            self.assertEqual(raw_digest(dest), expected)
            self.check_world(dest, 'sqlite')
            writer.rollback()
        empty = self.root / 'empty'
        empty.touch()
        for path in (self.source, dest, empty, self.root):
            with self.assertRaises(ValueError):
                native.copy_store(self.source, path, 'sqlite', 'sqlite')
        self.assertEqual(empty.stat().st_size, 0)
        self.assertEqual(raw_digest(self.source), expected)
        self.assertEqual(raw_digest(dest), expected)

    @unittest.skipUnless(hasattr(native.World, 'lsm'), 'requires lsm')
    def test_multibatch_roundtrip_and_exclusive_blobdb(self):
        # Unknown keys, prefix pairs, an oversized record, and an exact batch boundary.
        before = native.store_digest(self.source, 'sqlite')
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executemany('INSERT INTO records VALUES (?,?)',
                           ((b'\0' + i.to_bytes(2, 'big'), b'v') for i in range(4096)))
            db.executemany('INSERT INTO records VALUES (?,?)', [
                (b'\0\xff\xff', b''), (b'\0\xff\xff\0', b'after'),
                (b'\xff', bytes(4 * 1024 * 1024 + 1)), (b'\xff\0', b'last')])
        expected = raw_digest(self.source)
        self.assertNotEqual(before, expected)
        src = self.source
        for i, (old, new) in enumerate([('sqlite', 'blobdb'), ('blobdb', 'blobdb'),
                                         ('blobdb', 'sqlite')]):
            dest = self.root / f'copy-{i}'
            with self.subTest(source=old, target=new):
                self.assertEqual(native.copy_store(src, dest, old, new), expected)
                self.assertEqual(native.store_digest(dest, new), expected)
                self.check_world(dest, new)
                with self.assertRaises(ValueError):
                    native.copy_store(src, dest, old, new)
                if new == 'blobdb':
                    self.assertTrue(any((dest / 'data').glob('*.blob')))
                    with closing(native.World.lsm(dest, 'blobdb')):
                        with self.assertRaises(native.ConflictError):
                            native.store_digest(dest, new)
                        blocked = self.root / 'blocked'
                        with self.assertRaises(native.ConflictError):
                            native.copy_store(dest, blocked, new, 'sqlite')
                        self.assertFalse(blocked.exists())
            src = dest
        self.assertEqual(raw_digest(src), expected)
        self.assertEqual(raw_digest(self.source), expected)

    def test_invalid_source_or_backend(self):
        missing = self.root / 'missing'
        with self.assertRaises(ValueError):
            native.store_digest(missing, 'sqlite')
        with self.assertRaises(ValueError):
            native.copy_store(self.source, missing, 'sqlite', 'rocksdb')
        with self.assertRaises(ValueError):
            native.copy_store(self.source, missing, 'unknown', 'sqlite')
        self.assertFalse(missing.exists())
        for i, change in enumerate([
            "DELETE FROM records WHERE k=x'4e0000000000000001'",  # detached node
            "DELETE FROM records WHERE substr(k,1,1)=x'42'",     # missing block links
            "UPDATE records SET v=x'00' WHERE substr(k,1,1)=x'42'",
            "UPDATE records SET v=x'00' WHERE substr(k,1,1)=x'52'",
        ]):
            with self.subTest(change=change):
                damaged = self.root / f'damaged-{i}'
                native.copy_store(self.source, damaged, 'sqlite', 'sqlite')
                with closing(sqlite3.connect(damaged)) as db, db:
                    self.assertGreater(db.execute(change).rowcount, 0)
                with self.assertRaises(ValueError):
                    native.store_digest(damaged, 'sqlite')
                with self.assertRaises(ValueError):
                    native.copy_store(damaged, self.root / f'bad-copy-{i}', 'sqlite', 'sqlite')
