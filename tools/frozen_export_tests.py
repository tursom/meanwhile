"""Offline v2 archive regressions. Run with pytest or python -m unittest tools.frozen_export_tests."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import meanwhile_v2
import msgpack

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)
from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.local import Create, LocalWorkspaces
from meanwhile.apps.core.native import NativeEngine
from meanwhile.contracts import ErrorCode, StoreOptions
from tools import convert_world_store as migration, export_native as tool, store_workload as workload
from tools.check_native_transfer import check, history


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.folder / 'copy #1.sqlite'
        self.target = self.folder / 'new.sqlite.zst'
        with workload.opened(self.source, 'sqlite', create=True):
            pass

    def tearDown(self):
        self.assertFalse(list(self.folder.rglob('.convert-*')))

    def export(self):
        return tool.export(self.source, self.target, options=workload.OPTIONS)

    def test_cli_read_only_and_no_overwrite(self):
        self.source.chmod(0o400)
        before, stamp = self.source.read_bytes(), self.source.stat()
        options = self.folder / 'options.json'
        options.write_text(workload.OPTIONS.model_dump_json())
        args = [sys.executable, '-B', tool.__file__, self.source, self.target, '--options', options]
        result = subprocess.run(args, cwd=self.folder, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        stream = subprocess.check_output(['zstd', '-qdc', self.target])
        self.assertTrue(stream.startswith(b'meanwhile.store/2\0'))
        self.assertEqual(json.loads(result.stdout), dict(format='meanwhile.store/2',
                         sha256=hashlib.sha256(stream).hexdigest()))
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        original = self.target.read_bytes()
        with self.assertRaises(FileExistsError):
            self.export()
        with self.assertRaises(FileExistsError):
            tool.export(self.target, self.target, options=workload.OPTIONS)
        with self.assertRaises(ValueError):
            tool.export(self.source, self.folder / 'retired.jsonl')
        self.assertEqual(self.target.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(self.source.stat().st_mtime_ns, stamp.st_mtime_ns)
        self.assertEqual(self.source.stat().st_ctime_ns, stamp.st_ctime_ns)
        self.assertEqual(set(self.folder.iterdir()), {self.source, self.target, options})

    def test_all_history_including_undo_receipts_and_private_content(self):
        first = workload.request(1, 'a', '原文\r\n\0', '坐下')
        second = workload.request(2, 'z', '雪\nprivate', '站起')
        denied = workload.query(3)
        denied['token']['scope_grants'].clear()
        with workload.opened(self.source, 'sqlite') as db:
            one, two = db.apply('bench', first), db.apply('bench', second)
            db.manage('bench', dict(cmd='undo', branch='main', expected_rev=3))
            db.manage('bench', dict(cmd='create_branch', name='idle', from_branch='main', at=2))
            db.manage('bench', dict(cmd='tag', name='before undo', branch='main', at=3))
            catalog = db.manage('bench', dict(cmd='list_branches'))
            views = [db.query('bench', workload.query(i)) for i in (2, 3, 4)]
            workload.check_page(views[2], 4, '原文\r\n\0', '坐下')
            expected = history(db)
            with self.assertRaises(MeanwhileError) as hidden:
                db.query('bench', denied)
            self.assertEqual(hidden.exception.code, ErrorCode.NOT_FOUND)
        restored = self.folder / 'restored.sqlite'
        with patch.object(NativeEngine, 'apply', side_effect=AssertionError('must not replay to export')):
            digest = self.export()['sha256']
            migration.convert(self.target, restored, options=workload.OPTIONS, expect_digest=digest)
        with workload.opened(restored, 'sqlite') as db:
            self.assertEqual(db.manage('bench', dict(cmd='list_branches')), catalog)
            self.assertEqual(history(db), expected)
            self.assertEqual([db.query('bench', workload.query(i)) for i in (2, 3, 4)], views)
            self.assertEqual(db.apply('bench', first), {**one, 'replayed': True})
            self.assertEqual(db.apply('bench', second), {**two, 'replayed': True})
            with self.assertRaises(MeanwhileError) as caught:
                db.query('bench', denied)
            self.assertEqual(caught.exception.code, hidden.exception.code)

    def test_workspace_manifest_and_pack_bridge_locks(self):
        engine = NativeEngine(meanwhile_v2, msgpack)
        host = LocalWorkspaces(self.folder / 'host', engine, [workload.DOC])
        host.create(Create(id='demo', packs=['bench'], initial_nodes={'s': ['page']}))
        engine.close('demo')
        folder = host.path('demo')
        before = {p: p.read_bytes() for p in folder.rglob('*') if p.is_file()}
        options = migration.read_options(folder / 'manifest.json')
        tool.export(folder / 'store', self.target, options=options)
        self.assertEqual({p: p.read_bytes() for p in folder.rglob('*') if p.is_file()}, before)
        destination = self.folder / 'restored.sqlite'
        bridges = [dict(id='link', from_scope='s', to_scope='other', channel='events', allowed_fields=['body'])]
        for wrong in (StoreOptions(), StoreOptions(docs=options.docs, bridges=bridges)):
            with self.assertRaises(MeanwhileError) as error:
                migration.convert(self.target, destination, options=wrong)
            self.assertEqual(error.exception.code, ErrorCode.VERSION_CONFLICT)
            self.assertFalse(destination.exists())
        migration.convert(self.target, destination, options=options)
        with migration._opened(destination, options) as db:
            workload.check_commit(db.apply('store', workload.request(1, 'new', 'after restore')), 2)

    def test_every_view_and_receipt_across_page_boundaries(self):
        for count, diverse in ((0, False), (65, False), (130, True)):
            with self.subTest(count=count), TemporaryDirectory(dir=self.folder) as directory:
                stats = check(Path(directory), count, diverse)
                self.assertEqual(stats['verified_nodes'], count + 2)
                self.assertEqual(stats['verified_receipts'], count)

    def test_corruption_never_publishes_or_leaves_temp(self):
        self.export()
        stream = subprocess.check_output(['zstd', '-qdc', self.target])
        for broken in (b'meanwhile.transfer/1\n', stream[:10], stream[:-1], stream + b'\0',
                       stream[:-32] + bytes(32), stream.replace(b'config/3', b'config/2', 1)):
            with self.subTest(length=len(broken)), TemporaryDirectory(dir=self.folder) as output:
                target = Path(output) / 'failed.blobdb.zst'
                self.target.write_bytes(subprocess.check_output(['zstd', '-qc'], input=broken))
                with self.assertRaises(MeanwhileError):
                    tool.export(self.target, target, options=workload.OPTIONS)
                self.assertEqual(list(Path(output).iterdir()), [])

    def test_sidecars_missing_and_foreign_input(self):
        with self.assertRaises(FileNotFoundError):
            tool.export(self.folder / 'missing.sqlite', self.target)
        for suffix in ('-wal', '-shm', '-journal'):
            path = self.source.with_name(self.source.name + suffix)
            with self.assertRaises(ValueError):
                tool.export(self.source, path)
            path.touch()
            with self.assertRaises(ValueError):
                self.export()
            path.unlink()
        self.source.write_bytes(b'{"format":"meanwhile.transfer/1"}\n')
        with self.assertRaises(MeanwhileError):
            self.export()
        self.assertEqual(list(self.folder.iterdir()), [self.source])

    def test_refuse_changed_source_before_publish(self):
        write = migration._transfer

        def change(*args):
            result = write(*args)
            stamp = self.source.stat().st_mtime_ns
            os.utime(self.source, ns=(stamp, stamp + 10**10))
            return result

        with patch.object(migration, '_transfer', change), self.assertRaisesRegex(ValueError, '源档'):
            self.export()
        self.assertEqual(list(self.folder.iterdir()), [self.source])

    def test_failure_during_readback_and_racing_destination(self):
        with patch.object(hashlib, 'file_digest', return_value=hashlib.sha256()), self.assertRaisesRegex(
                ValueError, '回读'):
            self.export()
        self.assertEqual(list(self.folder.iterdir()), [self.source])
        publish = os.link

        def race(src, dst):
            self.target.write_bytes(b'created by another process')
            publish(src, dst)

        with patch.object(os, 'link', race), self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual(self.target.read_bytes(), b'created by another process')
        self.assertEqual(set(self.folder.iterdir()), {self.source, self.target})


if __name__ == '__main__':
    unittest.main()
