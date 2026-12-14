"""Synthetic v6 databases only. Never select or open a workspace slot."""

from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import upgrade_v7 as upgrade
import archive
import blocks
import cas
import scenes
import state
import timeline as tree
import type_modules


def v6_snapshot():
    data = state.initial('初遇', seed=1)
    data['world']['elapsed_minutes'] = 10
    for person in data['characters'].values():
        data['scenes'][person['spatial']['scene']]['last_updated'] = 10
    data['graph']['events'] = {key: {'summary': key, 'participants': ['anna'], 'witnesses': [], 'perspectives': {}}
                               for key in ('zulu', 'alpha')}
    data['pending'] = [{'due': 40, 'task': {'scene': 'cafe', 'kind': 'lighting', 'target': None, 'value': value, 'after': 30}}
                       for value in ('亮', '暗')]
    data = state.normalize(data)
    data['schema_version'] = 6
    data['definitions']['structs'] = {'core.Old': {}}
    for person in data['characters'].values():
        profile = person['profile']
        profile['by_origin'] = {key.removeprefix('old-town:'): value for key, value in profile['by_origin'].items()}
    return data


def delta(parent, before, after):
    edits = tree._changes(before, after)
    digest = tree._digest(after)
    return {tree.MARKER: tree.DELTA, 'patch': edits, 'result': digest, 'parent': parent,
            'sha256': tree._digest([parent, edits, digest])}


def insert(db, node, parent, frame, before=None):
    payload = frame if before is None else delta(parent, before, frame)
    db.execute('INSERT INTO nodes VALUES (?,?,?,?)', (node, parent, frame['step'], tree._json(payload)))


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(upgrade, 'SLOTS', self.folder))
        self.path = self.folder / '测试.sqlite'
        (self.folder / 'CURRENT').write_text('其他\n')
        self.data = v6_snapshot()
        with closing(sqlite3.connect(self.path)) as db, db:
            tree.schema(db)
            db.execute('PRAGMA user_version=2')
            db.execute('INSERT INTO nodes VALUES (0,NULL,0,?)', (json.dumps(self.data, indent=2),))
            tree.initialize(db, 0)

    def mixed(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO turn_receipts VALUES ('r1','abc','original')")
            first = deepcopy(self.data)
            first['step'] = 1
            first['turn']['narration'] = '故事开头' * 100
            hot = blocks.pack(db, first)
            hot['$simulation'] = True
            hot['$pulse'] = 15
            hot['$serial'] = 37
            hot[blocks.ROOT] = cas.Store(db).update(hot[blocks.ROOT], {
                'causal/events/a': {'visible': True, 'fields': {'x': 'Text'}}, '@watch/a/1': 'tick'})
            # A copied history may skip ids. Node zero has no derived summary.
            insert(db, 7, 0, hot)
            for step in range(2, 22):
                after = deepcopy(hot)
                after['step'] = step
                after['turn']['narration'] = f'主线 {step}'
                insert(db, step + 6, step + 5, after, None if step in (3, 20) else hot)
                if step == 3:
                    fork = after
                hot = after
            tree.move(db, 27)
            tree.mark(db, '旧标记', 8, branch=False)
            db.execute("INSERT INTO branches VALUES ('旁支',9)")
            tree.checkout(db, '旁支')
            side = deepcopy(fork)
            side.update(step=4, controlled_id='anna')
            scenes.sync_location(first | {'controlled_id': 'anna', 'world': side['world']})
            side['turn']['narration'] = '换人'
            side[blocks.ROOT] = cas.Store(db).update(side[blocks.ROOT], {'causal/events/a': {'side': True}})
            insert(db, 28, 9, side, fork)
            insert(db, 29, 27, {**hot, 'step': 22}, hot)
            tree.move(db, 29, branch='main')
            tree.move(db, 27, branch='main')  # Keep the abandoned child.
            insert(db, 30, 28, {**side, 'step': 5}, side)
            tree.move(db, 30)
            return upgrade._metadata(db)

    def test_unpartitioned_no_indexes_or_identity_and_idempotence(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DROP INDEX parent_nodes')
            for table in ('cas_objects', 'summaries', 'save_identity', 'branch_revisions', 'turn_receipts'):
                db.execute('DROP TABLE ' + table)
            identity = tree._digest(db.execute('SELECT snapshot FROM nodes WHERE id=0').fetchone()[0])
        original = self.path.read_bytes()
        with redirect_stdout(StringIO()) as output:
            upgrade.main(['测试'])
        self.assertIn('dry-run', output.getvalue())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(len(list(self.folder.iterdir())), 2)
        with redirect_stdout(StringIO()):
            upgrade.main(['测试', '--apply'])
        backup, = self.folder.glob('测试.sqlite.v6-*.bak')
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.folder / 'CURRENT').read_text(), '其他\n')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(tree.position(db, 'main'), ('main', 0, (identity, 0)))
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (3,))
            self.assertEqual(db.execute('SELECT * FROM turn_receipts').fetchall(), [])
            self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='parent_nodes'").fetchone())
            self.assertEqual(tree.summary(db, 0)['step'], 0)
            self.assertTrue(tree.reader(db, 0).root)
            self.check_state(tree.load(db, 0))
        stamp = archive._stamp(self.path)
        self.assertIn('已是 v7', upgrade.upgrade('测试', apply=True))
        self.assertEqual(archive._stamp(self.path), stamp)
        self.assertEqual(list(self.folder.glob('*.bak')), [backup])

    def check_state(self, result):
        self.assertEqual(result['schema_version'], 7)
        self.assertEqual(list(result['graph']['events']), ['zulu', 'alpha'])
        expected = deepcopy(self.data)
        upgrade.convert_frame(expected)
        expected.update(step=result['step'], controlled_id=result['controlled_id'])
        scenes.sync_location(expected)
        expected['turn']['narration'] = result['turn']['narration']
        self.assertEqual(tree._json(result, sort_keys=True), tree._json(expected, sort_keys=True))

    def test_partitioned_root_matches_native_v7_and_is_idempotent(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            tree._promote(db, 0, blocks.pack(db, self.data))
        with patch.object(blocks, 'pack', side_effect=AssertionError):
            upgrade.upgrade('测试', apply=True)
        with closing(sqlite3.connect(self.path)) as db, closing(sqlite3.connect(':memory:')) as scratch:
            cas.schema(scratch)
            result = tree.load(db, 0)
            self.check_state(result)
            self.assertEqual(tree.reader(db, 0).hot, blocks.pack(scratch, result))
        stamp = archive._stamp(self.path)
        self.assertIn('已是 v7', upgrade.upgrade('测试', apply=True))
        self.assertEqual(archive._stamp(self.path), stamp)
        self.assertEqual(len(list(self.folder.glob('*.bak'))), 1)

    def test_shared_root_keeps_expired_pulse_stamp(self):
        self.data['characters']['anna']['intimacy'] = {
            'willingness': 'willing', 'tension': None, 'physical_comfort': None, 'extensions': {}}
        with closing(sqlite3.connect(self.path)) as db, db:
            hot = blocks.pack(db, self.data)
            tree._promote(db, 0, hot)
            insert(db, 1, 0, {**hot, 'step': 1, '$pulse': 1}, hot)
            tree.move(db, 1)
        upgrade.upgrade('测试', apply=True)
        with closing(sqlite3.connect(self.path)) as db:
            first, second = tree.reader(db, 0), tree.reader(db, 1)
            self.assertEqual(first.root, second.root)
            self.assertEqual(second.get('characters/anna')['intimacy']['$pulse'], 0)
            self.assertEqual(first.full()['characters']['anna']['intimacy']['willingness'], 'willing')
            self.assertIsNone(second.full()['characters']['anna']['intimacy']['willingness'])

    def test_reject_conflicting_registry_record(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            hot = blocks.pack(db, self.data)
            hot[blocks.ROOT] = cas.Store(db).update(hot[blocks.ROOT], {'definitions': {'existing': True}})
            tree._promote(db, 0, hot)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '节点 0.*CAS') as caught:
            upgrade.upgrade('测试', apply=True)
        self.assertIn('定义分块摘要', str(caught.exception.__cause__))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.folder.glob('*.bak')))

    def test_record_rename_and_collision(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            hot = blocks.pack(db, self.data)
            hot[blocks.ROOT] = cas.Store(db).update(hot[blocks.ROOT], {'old': 1, 'other': 2})
            tree._promote(db, 0, hot)
        original = self.path.read_bytes()
        with patch.object(upgrade, 'record_path', side_effect=lambda path: 'other' if path == 'old' else path):
            with self.assertRaisesRegex(ValueError, '节点 0.*CAS') as caught:
                upgrade.upgrade('测试', apply=True)
            self.assertIn('改名冲突', str(caught.exception.__cause__))
        self.assertEqual(self.path.read_bytes(), original)
        with patch.object(upgrade, 'record_path', side_effect=lambda path: 'new' if path == 'old' else path):
            upgrade.upgrade('测试', apply=True)
        with closing(sqlite3.connect(self.path)) as db:
            view = tree.reader(db, 0)
            self.assertIsNone(view.get('old'))
            self.assertEqual(view.get('new'), 1)
            self.assertEqual(view.get('other'), 2)

    def test_cli_hides_record_paths(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            tree._promote(db, 0, blocks.pack(db, self.data))
        error = ValueError('private/path')
        with patch.object(upgrade, 'convert_record', side_effect=error), redirect_stderr(StringIO()) as output:
            with self.assertRaises(SystemExit):
                upgrade.main(['测试', '--dry-run'])
        self.assertIn('节点 0', output.getvalue())
        self.assertNotIn('private/path', output.getvalue())

    def test_mixed_timeline_all_nodes_and_simulation(self):
        metadata = self.mixed()
        before = self.path.read_bytes()
        self.assertIn('dry-run', upgrade.upgrade('测试'))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(list(self.folder.glob('*.bak')))
        with patch.object(state, 'advance', side_effect=AssertionError), \
                patch.object(tree, 'play', side_effect=AssertionError):
            upgrade.upgrade('测试', apply=True)
        backup, = self.folder.glob('*.bak')
        with closing(sqlite3.connect(self.path)) as db, closing(sqlite3.connect(backup)) as old:
            self.assertEqual(upgrade._metadata(db), metadata)
            self.assertEqual(db.execute('SELECT * FROM turn_receipts').fetchall(), [('r1', 'abc', 'original')])
            self.assertEqual(tree.active(db)[:2], ('旁支', 30))
            self.assertEqual(tree.position(db, 'main')[1], 27)
            self.assertEqual(db.execute('SELECT * FROM tags').fetchall(), [('旧标记', 8)])
            frames = [n for n, raw in db.execute('SELECT id,snapshot FROM nodes ORDER BY id')
                      if blocks.ROOT in json.loads(raw)]
            self.assertEqual(frames, [0, 7, 9, 26])
            original = cas.Store(old)
            for node, _, step, result in tree.iter_nodes(db):
                self.check_state(result)
                self.assertEqual(tree.summary(db, node)['turn']['narration'], result['turn']['narration'][:256])
                view = tree.reader(db, node)
                self.assertNotIn('definitions', view.hot)
                self.assertEqual(view.hot['$types'], type_modules.digest(result['definitions']))
                if not node:
                    continue
                side = node in (28, 30)
                self.assertEqual(result['controlled_id'], 'anna' if side else 'tursom')
                previous = upgrade._restore(tree._chain(old, node))
                self.assertNotEqual(view.hot['$types'], previous['$types'])
                records = {path: upgrade.convert_record(path, value, previous['story_id'])
                           for path, value in original.items(previous[blocks.ROOT])}
                self.assertEqual(tree._json(dict(view.items('')), sort_keys=True), tree._json(records, sort_keys=True))
                self.assertEqual(view.hot['turn'], previous['turn'])
                self.assertTrue(view.hot['$simulation'])
                self.assertEqual(view.hot['$pulse'], 15)
                self.assertEqual(view.hot['$serial'], 37)
                self.assertEqual(view.get('@watch/a/1'), 'tick')
                self.assertEqual(view.get('causal/events/a'), {'side': True} if side else
                                 {'visible': True, 'fields': {'x': 'Text'}})
                self.assertEqual([m['event'] for m in view.memories('anna')], ['zulu', 'alpha'])
                if not side and 2 <= step <= 21:
                    self.assertEqual(result['turn']['narration'], f'主线 {step}')

    def test_unpartitioned_delta_checks_original_before_defaults(self):
        del self.data['turn']['start_clock']
        after = deepcopy(self.data)
        after['step'] = 1
        after['characters']['anna']['pose'] = '在窗边'
        with closing(sqlite3.connect(self.path)) as db, db:
            tree._promote(db, 0, self.data)
            insert(db, 2, 0, after, self.data)
            tree.move(db, 2)
        upgrade.upgrade('测试', apply=True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(tree.load(db, 2)['characters']['anna']['pose'], '在窗边')
            chain = tree._chain(db, 2)
            self.assertEqual(len(chain), 2)
            self.assertNotIn('definitions', chain[0][3]['patch'])
            self.assertIn(blocks.ROOT, chain[0][3]['patch'])
            self.assertIn(blocks.ROOT, chain[-1][3])
            self.assertNotIn('characters', chain[-1][3])

    def test_damaged_abandoned_delta_blocks_publication(self):
        self.mixed()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE nodes SET snapshot=json_set(snapshot, '$.sha256', 'bad') WHERE id=29")
        original = self.path.read_bytes()
        for apply in (False, True):
            with self.assertRaisesRegex(ValueError, '节点 29'):
                upgrade.upgrade('测试', apply=apply)
            self.assertEqual(original, self.path.read_bytes())
            self.assertFalse(list(self.folder.glob('*.bak')))

    def test_valid_envelope_with_invalid_result(self):
        broken = delta(0, self.data, {**self.data, 'step': 1})
        broken['result'] = '0' * 64
        broken['sha256'] = tree._digest([0, broken['patch'], broken['result']])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO nodes VALUES (1,0,1,?)', (tree._json(broken),))
        with self.assertRaisesRegex(ValueError, '节点 1.*增量') as caught:
            upgrade.upgrade('测试')
        self.assertIn('还原状态校验', str(caught.exception.__cause__))

    def test_missing_index_not_repaired_by_packing_ancestor(self):
        self.mixed()
        with closing(sqlite3.connect(self.path)) as db, db:
            # Node zero would recreate this index value in the staged database.
            row = db.execute('DELETE FROM cas_objects WHERE data=?', (b'"zulu"',))
            self.assertEqual(row.rowcount, 1)
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '节点 7.*CAS') as caught:
            upgrade.upgrade('测试', apply=True)
        self.assertIn('Missing CAS', str(caught.exception.__cause__))
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(list(self.folder.glob('*.bak')))

    def test_corrupt_hidden_record_checked_before_conversion(self):
        self.mixed()
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute('UPDATE cas_objects SET data=? WHERE data=?', (b'"bad"', b'"tick"'))
            self.assertEqual(row.rowcount, 1)
        with patch.object(upgrade, 'convert_record', side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, '节点 7.*CAS') as caught:
                upgrade.upgrade('测试')
        self.assertIn('CAS hash mismatch', str(caught.exception.__cause__))

    def test_missing_simulation_object_not_visible_in_full_snapshot(self):
        self.mixed()
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute('DELETE FROM cas_objects WHERE data=?', (b'{"side":true}',))
            self.assertEqual(row.rowcount, 1)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '节点 28.*CAS'):
            upgrade.upgrade('测试', apply=True)
        self.assertEqual(original, self.path.read_bytes())
        self.assertFalse(list(self.folder.glob('*.bak')))

    def test_source_replaced_during_staging(self):
        verify = upgrade._verify
        replacement = self.folder / 'other.sqlite'
        replacement.write_bytes(self.path.read_bytes())
        with closing(sqlite3.connect(replacement)) as db, db:
            tree.move(db, 0)
        expected = replacement.read_bytes()

        def changed(*args):
            verify(*args)
            os.replace(replacement, self.path)

        with patch.object(upgrade, '_verify', side_effect=changed), self.assertRaisesRegex(ValueError, '源档已变化'):
            upgrade.upgrade('测试', apply=True)
        self.assertEqual(self.path.read_bytes(), expected)

    def test_unsupported_and_mixed_versions(self):
        for version in (5, 7, 8):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('INSERT OR REPLACE INTO nodes VALUES (1,0,1,?)',
                           (tree._json({**self.data, 'step': 1, 'schema_version': version}),))
            before = self.path.read_bytes()
            with self.assertRaisesRegex(ValueError, '节点 1'):
                upgrade.upgrade('测试', apply=True)
            self.assertEqual(before, self.path.read_bytes())

    def test_wrong_database_version_never_publishes(self):
        for version in (0, 1, 3, 4):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(f'PRAGMA user_version={version}')
                db.execute('INSERT OR REPLACE INTO summaries VALUES (0,?)', ('{}',))
            before = self.path.read_bytes()
            with self.assertRaises(ValueError):
                upgrade.upgrade('测试', apply=True)
            self.assertEqual(before, self.path.read_bytes())
            self.assertFalse(list(self.folder.glob('*.bak')))

    def test_publication_failure_and_readback_rollback(self):
        before = self.path.read_bytes()
        with patch.object(os, 'replace', side_effect=OSError('replace')), self.assertRaises(OSError):
            upgrade.upgrade('测试', apply=True)
        self.assertEqual(before, self.path.read_bytes())
        verify = upgrade._verify

        def damaged(path, metadata, expected):
            if path == self.path:
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE nodes SET snapshot=json_set(snapshot, '$.turn.input', 'bad')")
            verify(path, metadata, expected)

        with patch.object(upgrade, '_verify', side_effect=damaged), self.assertRaisesRegex(ValueError, '回读'):
            upgrade.upgrade('测试', apply=True)
        self.assertEqual(archive.existing(self.path), self.path)
        self.assertEqual(before, self.path.read_bytes())
        backups = list(self.folder.glob('*.bak'))
        self.assertEqual(len(backups), 2)
        for backup in backups:
            self.assertTrue(archive.regular(backup))
            self.assertEqual(before, backup.read_bytes())

    def test_explicit_target_and_exclusive_access(self):
        for args in ([], ['--apply'], ['测试', '--app'], ['../测试', '--apply'], ['测试', '--dry-run', '--apply']):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                upgrade.main(args)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(sqlite3.OperationalError):
                upgrade.upgrade('测试', apply=True)
        for suffix in ('-journal', '-shm', '-wal', '.zst'):
            other = Path(str(self.path) + suffix)
            other.touch()
            with self.assertRaises(ValueError):
                upgrade.upgrade('测试', apply=True)
            other.unlink()
        (self.folder / '链接.sqlite').symlink_to(self.path)
        with self.assertRaises(ValueError):
            upgrade.upgrade('链接', apply=True)
        self.assertFalse(list(self.folder.glob('*.bak')))


if __name__ == '__main__':
    unittest.main()
