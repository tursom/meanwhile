"""Synthetic v5 databases only. Never select or open a workspace slot."""

from contextlib import closing, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import archive
import blocks
import cas
import scenes
import state
import timeline as tree
import type_modules
import upgrade_v6 as upgrade
from type_modules import builtin_definitions


def v5_snapshot():
    data = state.initial('初遇', seed=1)
    data['world']['elapsed_minutes'] = 10
    for person in data['characters'].values():
        data['scenes'][person['spatial']['scene']]['last_updated'] = 10
    anna = data['characters']['anna']
    anna['body']['stamina'] = {'capacity': 87, 'current': 61}
    anna['intimacy'] = {'willingness': 'unsure', 'tension': 14, 'physical_comfort': 76}
    rel = data['relationships']['anna->tursom']
    rel.update(affection=-5, trust=12)
    for owner in (data['world'], anna, anna['intimacy'], data['items']['suitcase'], rel, data['scenes']['cafe']):
        owner['extensions'] = {
            'flag': {'label': '标记', 'type': 'Boolean', 'value': False, 'importance': 'critical',
                     'audience': 'self' if owner is anna['intimacy'] else 'observable'},
            'hide': {'label': '记录', 'type': 'Integer', 'value': 7, 'importance': 'low', 'audience': 'hidden'},
            'quiet': {'label': '安静', 'type': 'Text', 'value': '静默', 'remaining_minutes': 5}}
    graph = data['graph']
    graph['events'] = {key: {'summary': key, 'participants': ['anna'], 'witnesses': [], 'perspectives': {}}
                       for key in ('zulu', 'alpha')}
    amount = dict(type='Integer', label='数量', audience='public', importance='high', unit='枚')
    visible = dict(type='Boolean', label='可见', audience='source', importance='low')
    graph['node_types'] = {'Token': {'fields': {'amount': amount}}}
    graph['edge_types'] = {'Owns': {'source': 'Character', 'target': 'Token', 'fields': {'visible': visible}}}
    graph['nodes'] = {'coin': {'type': 'Token', 'properties': {'amount': 9}}}
    graph['edges'] = {'owns': {'type': 'Owns', 'source': 'character:anna', 'target': 'node:coin',
                               'properties': {'visible': True}}}
    data['turn']['graph'] = {'node_types': {**graph['node_types'], 'Gone': None}, 'edge_types': graph['edge_types']}
    data['turn']['changes'] = {'world': {'extensions': deepcopy(data['world']['extensions'])},
                               'definitions': {'opaque': [1, True, None]}, 'components': {'old': None}}
    data['pending'] = [{'due': 40, 'task': {'scene': 'cafe', 'kind': 'lighting', 'target': None, 'value': value, 'after': 30}}
                       for value in ('亮', '暗')]
    data = state.normalize(data)
    data['schema_version'] = 5
    for obj in (data, data['turn']):
        del obj['definitions'], obj['components']
    return data


def v5_hot(db, frame):
    # Build the shared v5 records using the current encoder. Copy only the v5
    # root so the fixture cannot accidentally supply the registry object.
    with closing(sqlite3.connect(':memory:')) as scratch:
        cas.schema(scratch)
        current = dict(frame, schema_version=6, definitions=builtin_definitions(), components={},
                       turn=dict(frame['turn'], definitions={}, components={}))
        hot = blocks.pack(scratch, current)
        del hot['$types'], hot['components'], hot['turn']['definitions'], hot['turn']['components']
        hot['schema_version'] = 5
        store = cas.Store(scratch)
        hot[blocks.ROOT] = store.update(hot[blocks.ROOT], {'definitions': None})
        store.copy_to(hot[blocks.ROOT], db)
        return hot


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(upgrade, 'SLOTS', self.folder))
        self.path = self.folder / '测试.sqlite'
        (self.folder / 'CURRENT').write_text('其他\n')
        self.data = v5_snapshot()
        with closing(sqlite3.connect(self.path)) as db, db:
            tree.schema(db)
            db.execute('INSERT INTO nodes VALUES (0,NULL,0,?)', (json.dumps(self.data, indent=2),))
            tree.initialize(db, 0)

    def mixed(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE turn_receipts (request_id TEXT PRIMARY KEY, digest TEXT, result TEXT)')
            db.execute("INSERT INTO turn_receipts VALUES ('r1','abc','original')")
            first = deepcopy(self.data)
            first['step'] = 1
            first['turn']['narration'] = '故事开头' * 100
            hot = v5_hot(db, first)
            hot['$simulation'] = True
            hot['$pulse'] = 15
            hot['$serial'] = 37
            hot[blocks.ROOT] = cas.Store(db).update(hot[blocks.ROOT], {
                'causal/events/a': {'visible': True, 'fields': {'x': 'Text'}}, '@watch/a/1': 'tick'})
            # A copied history may skip ids. Node zero has no derived summary.
            db.execute('INSERT INTO nodes VALUES (7,0,1,?)', (tree._json(hot),))
            tree.move(db, 7)
            for step in range(2, 22):
                after = deepcopy(hot)
                after['step'] = step
                after['turn']['narration'] = f'主线 {step}'
                tree._append(db, step + 5, hot, after, step > 2)
                hot = after
            tree.mark(db, '旧标记', 8, branch=False)
            tree.mark(db, '旁支', 9, branch=True)
            fork = tree.reader(db, 9).hot
            side = deepcopy(fork)
            side.update(step=4, controlled_id='anna')
            scenes.sync_location(first | {'controlled_id': 'anna', 'world': side['world']})
            side['turn']['narration'] = '换人'
            side[blocks.ROOT] = cas.Store(db).update(side[blocks.ROOT], {'causal/events/a': {'side': True}})
            tree._append(db, 9, fork, side, False)  # 28
            tree._append(db, 27, hot, {**hot, 'step': 22}, True, branch='main')  # 29
            tree.move(db, 27, branch='main')  # Keep the abandoned child.
            tree._append(db, 28, side, {**side, 'step': 5}, True)  # 30
            return upgrade._metadata(db)

    def test_unpartitioned_no_indexes_or_identity_and_idempotence(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ('cas_objects', 'summaries', 'save_identity'):
                db.execute('DROP TABLE ' + table)
            identity = tree.position(db, 'main')
        original = self.path.read_bytes()
        with redirect_stdout(StringIO()) as output:
            upgrade.main(['测试'])
        self.assertIn('dry-run', output.getvalue())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(len(list(self.folder.iterdir())), 2)
        with redirect_stdout(StringIO()):
            upgrade.main(['测试', '--apply'])
        backup, = self.folder.glob('测试.sqlite.v5-*.bak')
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.folder / 'CURRENT').read_text(), '其他\n')
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(tree.position(db, 'main'), identity)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (2,))
            self.assertIsNone(tree.reader(db, 0))
            self.check_state(tree.load(db, 0))
        stamp = archive._stamp(self.path)
        self.assertIn('已是 v6', upgrade.upgrade('测试', apply=True))
        self.assertEqual(archive._stamp(self.path), stamp)
        self.assertEqual(list(self.folder.glob('*.bak')), [backup])

    def check_state(self, result):
        self.assertEqual(result['schema_version'], 6)
        self.assertEqual(result['definitions'], builtin_definitions())
        self.assertEqual(result['components'], {})
        self.assertEqual(result['turn']['definitions'], {})
        self.assertEqual(result['turn']['components'], {})
        self.assertEqual(list(result['graph']['events']), ['zulu', 'alpha'])
        expected = deepcopy(self.data)
        expected.update(step=result['step'], controlled_id=result['controlled_id'], schema_version=6,
                        definitions=builtin_definitions(), components={})
        scenes.sync_location(expected)
        expected['turn'].update(narration=result['turn']['narration'], definitions={}, components={})
        self.assertEqual(tree._json(result, sort_keys=True), tree._json(expected, sort_keys=True))

    def test_partitioned_root_matches_native_v6_and_is_idempotent(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            tree._promote(db, 0, v5_hot(db, self.data))
        upgrade.upgrade('测试', apply=True)
        with closing(sqlite3.connect(self.path)) as db, closing(sqlite3.connect(':memory:')) as scratch:
            cas.schema(scratch)
            result = tree.load(db, 0)
            self.check_state(result)
            self.assertEqual(tree.reader(db, 0).hot, blocks.pack(scratch, result))
        stamp = archive._stamp(self.path)
        self.assertIn('已是 v6', upgrade.upgrade('测试', apply=True))
        self.assertEqual(archive._stamp(self.path), stamp)
        self.assertEqual(len(list(self.folder.glob('*.bak'))), 1)

    def test_reject_conflicting_registry_record(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            hot = v5_hot(db, self.data)
            hot[blocks.ROOT] = cas.Store(db).update(hot[blocks.ROOT], {'definitions': {'existing': True}})
            tree._promote(db, 0, hot)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, '节点 0.*定义分块冲突'):
            upgrade.upgrade('测试', apply=True)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(list(self.folder.glob('*.bak')))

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
            self.assertEqual(frames, [7, 9, 26])
            original = cas.Store(old)
            definitions = builtin_definitions()
            for node, _, step, result in tree.iter_nodes(db):
                self.check_state(result)
                self.assertEqual(tree.summary(db, node)['turn']['narration'], result['turn']['narration'][:256])
                if not node:
                    continue
                side = node in (28, 30)
                self.assertEqual(result['controlled_id'], 'anna' if side else 'tursom')
                view = tree.reader(db, node)
                self.assertNotIn('definitions', view.hot)
                self.assertEqual(view.hot['$types'], type_modules.digest(definitions))
                self.assertEqual(view.hot['components'], {})
                self.assertEqual(view.get('definitions'), definitions)
                previous = tree._materialize(tree._chain(old, node))
                records = dict(original.items(previous[blocks.ROOT]))
                self.assertNotIn('definitions', records)
                self.assertEqual(tree._json(dict(view.items('')), sort_keys=True),
                                 tree._json({**records, 'definitions': definitions}, sort_keys=True))
                self.assertEqual(view.hot['turn'], dict(previous['turn'], definitions={}, components={}))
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
        after['world']['extensions']['flag']['audience'] = 'hidden'
        edits = tree._changes(self.data, after)
        digest = tree._digest(after)
        delta = {tree.MARKER: tree.DELTA, 'patch': edits, 'result': digest, 'parent': 0,
                 'sha256': tree._digest([0, edits, digest])}
        with closing(sqlite3.connect(self.path)) as db, db:
            tree._promote(db, 0, self.data)
            db.execute('INSERT INTO nodes VALUES (2,0,1,?)', (tree._json(delta),))
            tree.move(db, 2)
        upgrade.upgrade('测试', apply=True)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(tree.load(db, 2)['world']['extensions']['flag']['audience'], 'hidden')
            chain = tree._chain(db, 2)
            self.assertEqual(len(chain), 2)
            self.assertNotIn('definitions', chain[0][3]['patch'])
            self.assertEqual(chain[-1][3]['definitions'], builtin_definitions())
            self.assertNotIn('start_clock', chain[-1][3]['turn'])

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
        for version in (4, 6, 7):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('INSERT OR REPLACE INTO nodes VALUES (1,0,1,?)',
                           (tree._json({**self.data, 'step': 1, 'schema_version': version}),))
            before = self.path.read_bytes()
            with self.assertRaisesRegex(ValueError, '节点 1'):
                upgrade.upgrade('测试', apply=True)
            self.assertEqual(before, self.path.read_bytes())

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
