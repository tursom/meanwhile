"""Real SQLite/BlobDB conversion using the release extension, never the live deployment."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import convert_world_store as tool
import archive
import blob_slots
from native_db import NativeDB


def image(path):
    files = sorted(path.rglob('*')) if path.is_dir() else [path]
    return {p.relative_to(path): hashlib.sha256(p.read_bytes()).digest() for p in files if p.is_file()}


@unittest.skipUnless(blob_slots.available(), 'requires python,lsm')
class NativeConversion(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.root / 'source.sqlite'
        with closing(NativeDB(self.source, 'rwc')) as db, db:
            db.begin(write=True)
            db._call('start', save_id='example', state={'step': 0, 'payload': os.urandom(32768).hex()},
                     private={'personal': 'secret'})
            db._call('fork', name='side', node=0)
            db.store_receipt('sample', 'hash', {'node': 0, 'branch': 'main', 'rendered': '保留回执'})
        self.digest = tool.native.store_digest(self.source, 'sqlite')

    def test_all_physical_formats(self):
        extensions = ['sqlite', 'blobdb', 'sqlite.zst', 'blobdb.zst']
        for i, ext in enumerate(extensions):
            original = self.root / f'original-{i}.{ext}'
            self.assertEqual(tool.convert(self.source, original), self.digest)
            before = image(original)
            for j, new in enumerate(extensions):
                with self.subTest(source=ext, target=new):
                    target = self.root / f'copy-{i}-{j}.{new}'
                    self.assertEqual(tool.convert(original, target, expect_digest=self.digest), self.digest)
                    self.assertEqual(image(original), before)
                    with archive.materialize(tool._hot(target), 'ro') as path, closing(NativeDB(path, 'ro')) as db:
                        self.assertEqual(db.info()['branches']['side']['head'], 0)
                        self.assertEqual(db.receipt('sample')['rendered'], '保留回执')
                        self.assertEqual(db._call('check_timeline'), 1)

    def test_cli_expected_digest_and_owner_lifetime(self):
        target = self.root / 'new.blobdb'
        cmd = [sys.executable, '-B', tool.__file__, self.source, target, '--expect-digest']
        self.assertNotEqual(subprocess.run([*cmd, 'wrong'], capture_output=True).returncode, 0)
        self.assertFalse(target.exists())
        self.assertEqual(subprocess.check_output([*cmd, self.digest], text=True).strip(), self.digest)
        other = self.root / 'other.blobdb'
        tool.convert(self.source, other)
        with patch.dict(os.environ, STORY_BLOBDB_IDLE_SLOTS='1'), closing(blob_slots.HandlePool()) as pool:
            pool.retain(target)
            with self.assertRaises(tool.native.ConflictError):
                tool.native.store_digest(target, 'blobdb')
            pool.retain(other)
            self.assertEqual(tool.native.store_digest(target, 'blobdb'), self.digest)
            with self.assertRaises(tool.native.ConflictError):
                tool.native.store_digest(other, 'blobdb')
        self.assertEqual(tool.native.store_digest(other, 'blobdb'), self.digest)
