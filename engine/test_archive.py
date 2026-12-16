"""Exercise both entry points against fresh temporary slots, never the live saves."""

from compression import zstd
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import archive
from native_db import NativeDB
import story

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'admin'), *sys.path]):
    import engine_bridge as admin


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.marker = self.folder / 'CURRENT'
        self.enterContext(patch.multiple(story, SLOTS=self.folder, ACTIVE=self.marker))
        self.assertIs(admin.engine_story, story)
        self.cli('new', '甲')
        self.hot = self.folder / '甲.sqlite'
        self.cold = self.folder / '甲.sqlite.zst'

    def cli(self, *args, turn=None):
        output = StringIO()
        with (patch.object(sys, 'argv', ['story.py', *args]), redirect_stdout(output),
              patch.object(sys, 'stdin', StringIO(json.dumps(turn)))):
            story.main()
        return output.getvalue()

    def show(self, *args):
        return json.loads(self.cli('show', *args, '--json'))

    def test_version_agrees_across_native_view_and_summary(self):
        with story.database(self.hot) as db:
            self.assertIsInstance(db, NativeDB)
            view = story.tree.reader(db, 0)
            token = story.version(self.hot, db, 0, view.full())
            for metadata in (view.hot, story.tree.summary(db, 0)):
                self.assertEqual(story.version(self.hot, db, 0, metadata), token)

    def test_round_trip_current_and_transparent_reads(self):
        receipt = {'branch': 'main', 'node': 0, 'rendered': '合成回执'}
        with story.database(self.hot, 'rw') as db, db:
            db.begin(write=True)
            db.store_receipt('request', 'digest', receipt)
        self.cli('fork', '另一线')
        self.cli('tag', '起点')
        before = self.show()
        raw = self.hot.read_bytes()
        with patch.object(archive, 'CHUNK', 256):
            self.cli('archive', '甲')
            self.assertEqual(zstd.decompress(self.cold.read_bytes()), raw)
            self.assertEqual(self.show('甲', '--tag', '起点'), before)
        self.assertIn('* 甲', self.cli('list'))
        self.assertIn('[已归档]', self.cli('list'))
        self.assertIn('另一线', self.cli('branches'))
        self.assertEqual(self.marker.read_text(), '甲\n')
        with self.assertRaises(ValueError):
            self.show('--node', '9')
        self.assertEqual(set(self.folder.iterdir()), {self.cold, self.marker})
        self.cli('copy', '乙')
        self.assertEqual(self.show('乙')['snapshot'], before['snapshot'])
        with story.database(self.folder / '乙.sqlite') as db:
            self.assertIsNone(db.receipt('request'))
        self.assertFalse(self.hot.exists())
        self.cli('restore', '甲')
        self.assertFalse(self.cold.exists())
        self.assertEqual(self.hot.read_bytes(), raw)
        with story.database(self.hot) as db:
            self.assertEqual(db.receipt('request', 'digest'), receipt)

    def test_branch_receipt_survives_archive_and_restores_without_resettling(self):
        self.cli('fork', '支线')
        draft = {'input': '收下找零', 'narration': '找零到账。', 'minutes': 1,
                 'payments': [{'from': 'external', 'to': 'anna', 'amount': 10, 'reason': '找零'}]}
        with story.database(self.hot, 'rw') as db, db:
            db.begin(write=True)
            args = dict(branch='支线', expected=db.info()['branches']['支线'], request_id='payment')
            result = db.play(draft, **args)['result']
            info = db.info()
            cash = db.read(0, 'characters', 'anna', 'cash')
        self.cli('archive', '甲')
        with story.database(self.hot) as db:
            self.assertEqual(db.receipt('payment'), result)
            self.assertEqual(db.info(), info)
        self.assertFalse(self.hot.exists())
        self.cli('restore', '甲')
        with story.database(self.hot, 'rw') as db:
            replay = db.play(draft, **args)
            self.assertTrue(replay['replayed'])
            self.assertEqual(replay['result'], result)
            self.assertEqual(db.info(), info)
            self.assertEqual(db.read(info['branches']['支线']['head'], 'characters', 'anna', 'cash'), cash + 10)
            self.assertEqual(db.read(info['branches']['main']['head'], 'characters', 'anna', 'cash'), cash)

    def test_reject_old_database_hot_and_cold(self):
        with closing(sqlite3.connect(self.hot)) as db, db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (story.tree.DB_VERSION,))
            db.execute('PRAGMA user_version=6')
        raw = self.hot.read_bytes()
        with self.assertRaisesRegex(ValueError, '不支持的数据库格式'):
            self.show()
        with self.assertRaisesRegex(ValueError, '不支持的数据库格式'):
            self.cli('archive', '甲')
        self.assertEqual(self.hot.read_bytes(), raw)
        blob = zstd.compress(raw, options={zstd.CompressionParameter.checksum_flag: 1})
        self.cold.write_bytes(blob)
        self.hot.unlink()
        with self.assertRaisesRegex(ValueError, '不支持的数据库格式'):
            self.show()
        with self.assertRaisesRegex(ValueError, '不支持的数据库格式'):
            self.cli('restore', '甲')
        self.assertEqual(self.cold.read_bytes(), blob)
        self.assertFalse(self.hot.exists())

    def test_inactive_switch_and_visit(self):
        self.cli('copy', '乙')
        self.cli('new', '丙', '--story', 'herbalist')
        self.cli('archive', '乙')
        self.cli('archive', '--inactive')
        self.assertTrue(self.cold.exists())
        self.assertTrue((self.folder / '丙.sqlite').exists())
        self.assertEqual(self.marker.read_text(), '丙\n')
        self.cli('visit', '甲', 'anna', '--as', 'guest', '--version', self.show()['version'])
        self.assertTrue(self.cold.exists())
        self.cli('switch', '甲')
        self.assertTrue(self.hot.exists())
        self.assertFalse(self.cold.exists())
        self.assertEqual(self.marker.read_text(), '甲\n')
        for args in ((), ('甲', '--inactive')):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                self.cli('archive', *args)

    def test_write_only_promotes_after_commit(self):
        token = self.show()['version']
        self.cli('archive', '甲')
        blob = self.cold.read_bytes()
        turn = {'input': '测试', 'narration': '测试回复', 'minutes': 1}
        with self.assertRaises(ValueError):
            self.cli('commit', 'stale', turn=turn)
        self.assertEqual(self.cold.read_bytes(), blob)
        self.assertFalse(self.hot.exists())
        with self.assertRaisesRegex(RuntimeError, 'abort'), archive.locked(self.folder), \
                story.database(self.hot, 'rw') as db, db:
            db.begin(write=True)
            db.play(turn, branch='main', expected=db.info()['branches']['main'], request_id='aborted')
            self.assertEqual(db.receipt('aborted')['node'], 1)
            raise RuntimeError('abort')
        self.assertEqual(self.cold.read_bytes(), blob)
        self.assertEqual(set(self.folder.iterdir()), {self.cold, self.marker})
        with story.database(self.hot) as db:
            self.assertIsNone(db.receipt('aborted'))
            self.assertEqual(list(story.tree.nodes(db)), [(0, None, 0)])
        self.cli('commit', token, turn=turn)
        self.assertFalse(self.cold.exists())
        self.assertEqual(self.show()['snapshot']['step'], 1)

    def test_admin_operations(self):
        self.cli('archive', '甲')
        item, = admin.list_saves()['saves']
        self.assertTrue(item['archived'] and item['active'])
        self.assertTrue(admin.get_save_detail('甲')['archived'])
        self.assertEqual(admin.get_save_node('甲', 0)['version'], self.show()['version'])
        self.assertEqual(admin.diff_save_nodes('甲', 0, 0)['diffs'], [])
        with self.assertRaises(ValueError):
            admin.copy_save('甲', '失败', 99)
        self.assertFalse((self.folder / '失败.sqlite').exists())
        admin.copy_save('甲', '副本')
        self.assertTrue(self.cold.exists())
        with self.assertRaises(ValueError):
            admin.checkout_branch('甲', '不存在')
        self.assertTrue(self.cold.exists())
        self.assertFalse(admin.fork_branch('甲', '支线')['archived'])
        self.cli('archive', '甲')
        admin.switch_save('副本')
        admin.switch_save('甲')
        self.assertTrue(self.hot.exists())
        self.cli('archive', '甲')
        self.assertIsNone(admin.delete_save('甲')['active_slot'])
        self.assertFalse(self.cold.exists() or self.marker.exists())
        self.assertEqual(admin.delete_save('副本')['saves'], [])

    def test_collisions_and_ambiguous_storage(self):
        raw = self.hot.read_bytes()
        self.cli('archive', '甲')
        blob = self.cold.read_bytes()
        for op, args in ((self.cli, ('new', '甲')), (self.cli, ('copy', '甲')),
                         (admin.copy_save, ('甲', '甲')), (admin.create_new_save, ('甲', 'old-town'))):
            with self.assertRaises(ValueError):
                op(*args)
        self.hot.write_bytes(raw)
        self.assertIn('同时存在', admin.list_saves()['saves'][0]['error'])
        for op in (self.show, admin.switch_save, admin.delete_save, admin.get_save_detail):
            with self.assertRaises(ValueError):
                op('甲')
        self.assertEqual(self.hot.read_bytes(), raw)
        self.assertEqual(self.cold.read_bytes(), blob)

    def test_links_and_sidecars(self):
        raw = self.hot.read_bytes()
        for name in ('甲.sqlite-journal', '甲.sqlite-wal', '甲.sqlite-shm'):
            sidecar = self.folder / name
            sidecar.write_bytes(b'pending')
            with self.assertRaises(ValueError):
                self.cli('archive', '甲')
            with self.assertRaises(ValueError):
                admin.delete_save('甲')
            self.assertEqual(sidecar.read_bytes(), b'pending')
            sidecar.unlink()
        for name in ('乙.sqlite', '乙.sqlite.zst', '乙.sqlite-wal'):
            link = self.folder / name
            link.symlink_to(self.hot)
            for op in (admin.switch_save, admin.delete_save, self.show):
                with self.assertRaises(ValueError):
                    op('乙')
            link.unlink()
            link.symlink_to('missing')
            with self.assertRaises(ValueError):
                self.cli('copy', '乙')
            link.unlink()
        self.marker.unlink()
        self.marker.symlink_to(self.hot)
        with self.assertRaises(ValueError):
            self.cli('archive', '--inactive')
        with self.assertRaises(ValueError):
            admin.switch_save('甲')
        self.assertEqual(self.hot.read_bytes(), raw)

    def test_external_sqlite_lock(self):
        with closing(sqlite3.connect(self.hot)) as other:
            other.execute('BEGIN IMMEDIATE')
            with self.assertRaises(OSError):
                self.cli('archive', '甲')
            with self.assertRaises(OSError):
                admin.delete_save('甲')
        self.assertTrue(self.hot.exists())
        self.assertFalse(self.cold.exists())

    def test_invalid_native_container_or_references(self):
        original = self.hot.read_bytes()
        for change in ('PRAGMA application_id=0', 'ALTER TABLE records RENAME TO nodes',
                       'ALTER TABLE records RENAME COLUMN v TO data',
                       "UPDATE records SET v=x'00' WHERE k=x'43'", "DELETE FROM records WHERE k=x'4e30'",
                       "UPDATE records SET v=x'00' WHERE k=x'4e30'"):
            with self.subTest(change=change):
                self.hot.write_bytes(original)
                with closing(sqlite3.connect(self.hot)) as db, db:
                    db.execute(change)
                raw = self.hot.read_bytes()
                with self.assertRaises(ValueError):
                    archive.pack(self.hot)
                self.assertEqual(self.hot.read_bytes(), raw)
                blob = zstd.compress(raw, options={zstd.CompressionParameter.checksum_flag: 1})
                self.cold.write_bytes(blob)
                self.hot.unlink()
                with self.assertRaises(ValueError):
                    archive.restore(self.hot)
                self.assertFalse(self.hot.exists())
                self.assertEqual(self.cold.read_bytes(), blob)
                self.cold.unlink()

    def test_archive_checks_whole_lineage_even_with_readable_head(self):
        for who in ('anna', 'tursom'):
            self.cli('control', who, '--version', self.show()['version'])
        head = self.show()
        with closing(sqlite3.connect(self.hot)) as db, db:
            self.assertEqual(db.execute('DELETE FROM records WHERE k=?', (b'N1',)).rowcount, 1)
        raw = self.hot.read_bytes()
        self.assertEqual(self.show(), head)
        with self.assertRaises(ValueError):
            self.cli('archive', '甲')
        self.assertEqual(self.hot.read_bytes(), raw)
        self.assertFalse(self.cold.exists())
        blob = zstd.compress(raw, options={zstd.CompressionParameter.checksum_flag: 1})
        self.cold.write_bytes(blob)
        self.hot.unlink()
        with self.assertRaises(ValueError):
            self.cli('restore', '甲')
        self.assertEqual(self.cold.read_bytes(), blob)
        self.assertFalse(self.hot.exists())

    def test_only_private_staging_may_start_empty(self):
        target = self.folder / '新 档.sqlite'
        with self.assertRaises(archive.UnsupportedFormat):
            with archive.materialize(target, 'rwc') as staging:
                self.assertNotEqual(staging, target)
                self.assertEqual(staging.stat().st_size, 0)
        self.assertFalse(target.exists())
        with self.assertRaises(ValueError):
            with story.database(target, 'rwc') as db, db:
                story.tree.schema(db)
        self.assertFalse(target.exists())
        target.touch(exist_ok=False)
        with self.assertRaisesRegex(ValueError, '已有同名存档'):
            admin.copy_save('甲', '新 档')
        self.assertEqual(target.stat().st_size, 0)

    def test_unmerged_journal_blocks_restore_and_copy(self):
        self.cli('archive', '甲')
        blob = self.cold.read_bytes()
        (self.folder / '甲.sqlite-wal').write_bytes(b'pending')
        for op, args in ((self.cli, ('restore', '甲')), (admin.switch_save, ('甲',)),
                         (admin.copy_save, ('甲', '乙')), (admin.delete_save, ('甲',))):
            with self.assertRaises(ValueError):
                op(*args)
        self.assertEqual(self.cold.read_bytes(), blob)
        self.assertFalse(self.hot.exists())

    def test_corrupt_frames_and_database(self):
        self.cli('archive', '甲')
        blob = self.cold.read_bytes()
        self.cli('new', '乙')
        invalid = zstd.compress(b'not sqlite', options={zstd.CompressionParameter.checksum_flag: 1})
        for data in (b'', blob[:-1], blob[:-1] + bytes([blob[-1] ^ 1]), blob + blob, invalid):
            self.cold.write_bytes(data)
            for op, args in ((self.cli, ('restore', '甲')), (admin.switch_save, ('甲',)), (self.show, ('甲',))):
                with self.assertRaises(ValueError):
                    op(*args)
            self.assertEqual(self.cold.read_bytes(), data)
            self.assertFalse(self.hot.exists())
            self.assertEqual(self.marker.read_text(), '乙\n')
            self.assertFalse(any(p.is_dir() for p in self.folder.iterdir()))
        self.assertEqual(len(admin.list_saves()['saves']), 2)

    def test_publish_failures_and_changed_source(self):
        raw = self.hot.read_bytes()
        with patch.object(archive, '_decode', return_value=b'wrong'), self.assertRaises(ValueError):
            self.cli('archive', '甲')
        with patch.object(os, 'link', side_effect=OSError), self.assertRaises(OSError):
            self.cli('archive', '甲')
        self.assertEqual(self.hot.read_bytes(), raw)
        self.cli('archive', '甲')
        blob = self.cold.read_bytes()
        with patch.object(os, 'link', side_effect=OSError), self.assertRaises(OSError):
            self.cli('restore', '甲')
        self.assertEqual(self.cold.read_bytes(), blob)
        with archive.locked(self.folder), self.assertRaises(ValueError):
            with story.database(self.hot, 'rw'):
                self.cold.write_bytes(b'changed')
        self.assertEqual(self.cold.read_bytes(), b'changed')
        self.assertEqual(set(self.folder.iterdir()), {self.cold, self.marker})
