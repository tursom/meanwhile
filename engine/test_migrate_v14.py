"""Offline format upgrade. All source files, archives and backups are temporary."""

from contextlib import closing, redirect_stdout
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
import cas
import state
import story
import timeline as tree

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'tools'), *sys.path]):
    import migrate_v14 as migration


def turn(n):
    return {'input': f'action {n}', 'narration': f'reply {n}', 'minutes': 1}


def legacy(path, *, fork=False):
    with closing(sqlite3.connect(path)) as db, db:
        tree.schema(db)
        tree.start(db, state.initial(seed=42))
        tree.play(db, turn(1))
        if fork:
            tree.mark(db, 'side', 1, branch=True)
            for n in range(2, 22):
                tree.play(db, turn(n), branch='main')
                if n in (2, 5):
                    tree.play(db, turn(n + 100), branch='side')
            tree.mark(db, 'checkpoint', 2, branch=False)
            tree.move(db, 2, branch='main')  # The old future remains addressable.
            last, = db.execute('SELECT max(id) FROM nodes').fetchone()
            for table in ('nodes', 'summaries'):
                db.execute(f'UPDATE {table} SET id=999 WHERE id=?', (last,))
        db.execute("INSERT INTO turn_receipts VALUES ('request','digest','opaque result')")
        cas.Store(db).update('', {'unreachable': [None, True, 1]})
        expected = list(tree.iter_nodes(db))
        frames = {node: tree.reader(db, node).hot for node, *_ in expected}
        for hot in frames.values():
            hot['schema_version'] = 13
            del hot['evolution']
            hot['$simulation'] = True
        for node, parent, _, _ in expected:
            payload = frames[node]
            raw, = db.execute('SELECT snapshot FROM nodes WHERE id=?', (node,)).fetchone()
            if tree.MARKER in json.loads(raw):
                changes = tree._changes(frames[parent], payload)
                result = tree._digest(payload)
                payload = {tree.MARKER: tree.DELTA, 'parent': parent, 'patch': changes,
                           'result': result, 'sha256': tree._digest([parent, changes, result])}
            db.execute('UPDATE nodes SET snapshot=? WHERE id=?', (tree._json(payload), node))
        db.execute('PRAGMA user_version=10')
        return expected, frames


def files(folder):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


class MigrationTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = root / 'saves'
        self.folder.mkdir()
        self.backup = root / 'backup'
        self.hot = self.folder / '甲.sqlite'
        self.names = ['甲']
        self.enterContext(redirect_stdout(StringIO()))

    def apply(self):
        migration.run(self.folder, self.names, apply=True, backup=self.backup)

    def verify(self):
        migration.run(self.folder, self.names, checking=True, backup=self.backup)

    def cold(self):
        path = self.folder / 'new.sqlite'
        legacy(path)
        cold = path.with_suffix('.sqlite.zst')
        with path.open('rb') as stream:
            archive._compress(stream, cold)
        path.unlink()
        self.names.append('new')
        return cold

    def test_affection_old_scale_and_branch_history(self):
        with closing(sqlite3.connect(self.hot)) as db, db:
            tree.schema(db)
            root = state.initial('初遇', seed=42)
            tree.start(db, root)
            root['definitions']['types']['social.Affection'].update(
                min=-150, max=150, thresholds={'-150': '负向', '0': '中性', '1': '正向', '150': '满值'})
            root['relationships']['anna->tursom']['affection'] = 150
            base = tree.blocks.pack(db, root)
            tree._promote(db, 0, base)
            tree.mark(db, 'side', 0, branch=True)
            root['turn'] = {**root['turn'], 'narration': '历史回合。'}
            for branch, value in [('main', -130), ('side', 85)]:
                root['step'] = 1
                root['relationships']['anna->tursom']['affection'] = value
                tree._append(db, 0, base, tree.blocks.pack(db, root), False, branch=branch)
        original = files(self.folder)
        migration.run(self.folder, self.names, affection=True)
        self.assertEqual(files(self.folder), original)
        migration.run(self.folder, self.names, affection=True, apply=True, backup=self.backup)
        self.assertEqual(files(self.backup), original)
        migration.run(self.folder, self.names, affection=True, checking=True, backup=self.backup)
        with closing(sqlite3.connect(self.hot)) as db:
            self.assertEqual([s['relationships']['anna->tursom']['affection'] for *_, s in tree.iter_nodes(db)],
                             [100, -100, 85])
            self.assertEqual(tree.active(db)[:2], ('side', 2))

    def test_historical_nodes_and_cold_round_trip(self):
        expected, frames = legacy(self.hot, fork=True)
        cold = self.cold()
        (self.folder / 'CURRENT').write_bytes(b'new\n')
        original = files(self.folder)
        with self.assertRaises(ValueError), story.database(self.hot):
            self.fail('v10 must not open in the new runtime')
        migration.run(self.folder, self.names)
        self.assertEqual(files(self.folder), original)
        self.apply()
        self.assertEqual(files(self.backup), original)
        published = files(self.folder)
        self.verify()
        self.assertEqual(files(self.folder), published)
        self.assertEqual(published.keys(), original.keys())
        self.assertTrue(cold.exists())
        with story.database(cold.with_suffix('')) as db:
            self.assertEqual(tree.load(db, 1)['evolution'], {})
        with story.database(self.hot) as db, closing(sqlite3.connect(self.backup / self.hot.name)) as old:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (11,))
            self.assertEqual(expected, list(tree.iter_nodes(db)))
            for node, frame in frames.items():
                self.assertEqual(tree.reader(db, node).hot, dict(frame, schema_version=14, evolution={}))
            for table in ('active', 'branches', 'tags', 'save_identity', 'branch_revisions',
                          'turn_receipts', 'summaries', 'cas_objects'):
                sql = f'SELECT * FROM {table} ORDER BY 1'
                self.assertEqual(list(db.execute(sql)), list(old.execute(sql)))
            self.assertEqual(tree.active(db)[0], 'side')
            self.assertEqual(tree.position(db, 'main')[1], 2)
        with self.assertRaisesRegex(ValueError, 'user_version'):
            migration.run(self.folder, self.names)

    def test_verify_detects_metadata_change(self):
        legacy(self.hot)
        self.apply()
        with closing(sqlite3.connect(self.hot)) as db, db:
            db.execute("UPDATE turn_receipts SET result='different'")
        with self.assertRaisesRegex(ValueError, 'turn_receipts'):
            self.verify()

    @unittest.skipUnless(os.name == 'nt', 'Windows DELETE sharing')
    def test_replace_hot_slot_keeps_reservation_on_old_file(self):
        legacy(self.hot)
        original = self.hot.read_bytes()
        staged = self.folder / 'staged.sqlite'
        staged.write_bytes(b'replacement')
        with archive.locked(self.folder), archive.reserve(self.hot) as reserved:
            migration.replace_slot(staged, self.hot)
            self.assertEqual(reserved.read(), original)
            self.assertEqual(self.hot.read_bytes(), b'replacement')
            self.assertFalse(staged.exists())

    def test_reject_unknown_versions_bad_cas_and_invalid_old_results(self):
        legacy(self.hot)
        original = self.hot.read_bytes()
        for sql in ('PRAGMA user_version=9',
                    "UPDATE nodes SET snapshot=json_set(snapshot,'$.schema_version',13.0) WHERE id=0",
                    "UPDATE nodes SET snapshot=json_set(snapshot,'$.evolution',null) WHERE id=0",
                    'DELETE FROM summaries WHERE id=1', 'DELETE FROM cas_objects', None):
            with self.subTest(sql=sql):
                self.hot.write_bytes(original)
                with closing(sqlite3.connect(self.hot)) as db, db:
                    if sql:
                        db.execute(sql)
                    else:
                        raw, = db.execute('SELECT snapshot FROM nodes WHERE id=1').fetchone()
                        delta = json.loads(raw)
                        delta['result'] = '0' * 64
                        delta['sha256'] = tree._digest([0, delta['patch'], delta['result']])
                        db.execute('UPDATE nodes SET snapshot=? WHERE id=1', (tree._json(delta),))
                damaged = files(self.folder)
                with self.assertRaises(ValueError):
                    self.apply()
                self.assertEqual(files(self.folder), damaged)
                self.assertFalse(self.backup.exists())

    def test_refuse_unsafe_sources_and_backup_reuse(self):
        legacy(self.hot)
        with self.assertRaises(ValueError):
            migration.run(self.folder, ['甲', 'missing'], apply=True, backup=self.backup)
        sidecar = self.folder / '甲.sqlite-wal'
        sidecar.touch()
        with self.assertRaises(ValueError):
            self.apply()
        sidecar.unlink()
        with closing(sqlite3.connect(self.hot)) as owner:
            owner.execute('BEGIN IMMEDIATE')
            with self.assertRaises(sqlite3.OperationalError):
                self.apply()
        self.backup.mkdir()
        original = files(self.folder)
        with self.assertRaises(FileExistsError):
            self.apply()
        self.assertEqual(files(self.folder), original)
        self.assertFalse(files(self.backup))

    def test_trailing_archive_data_aborts_batch(self):
        legacy(self.hot)
        cold = self.cold()
        with cold.open('ab') as stream:
            stream.write(b'extra')
        original = files(self.folder)
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(files(self.folder), original)

    def test_unchanged_sources_required_until_publication(self):
        legacy(self.hot)
        original = self.hot.read_bytes()
        sync = migration.sync_dir

        def changed(folder):
            sync(folder)
            if folder == self.backup:
                (self.folder / 'CURRENT').write_text('甲\n', encoding='utf-8')

        with patch.object(migration, 'sync_dir', changed), self.assertRaisesRegex(ValueError, 'source changed'):
            self.apply()
        self.assertEqual(self.hot.read_bytes(), original)
        self.assertEqual(files(self.backup), {self.hot.name: original})

    def test_rollback_after_first_replacement(self):
        legacy(self.hot)
        self.cold()
        original = files(self.folder)
        replace = migration.replace_slot

        def fail_second(source, destination):
            if destination == self.hot:
                raise OSError('injected failure')
            return replace(source, destination)

        with patch.object(migration, 'replace_slot', fail_second), self.assertRaisesRegex(OSError, 'injected'):
            self.apply()
        self.assertEqual(files(self.folder), original)
        self.assertEqual(files(self.backup), original)
