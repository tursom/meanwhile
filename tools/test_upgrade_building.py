"""Building backfill tests. Only generated timelines inside temporary directories."""

from argparse import Namespace
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import archive
import cas
import state
import story
import timeline

if __package__:
    from . import upgrade_building as tool
else:
    import upgrade_building as tool


def turn(**extra):
    return dict(input='等一下', narration='一分钟过去了。', minutes=1, **extra)


def create(path, story_id='old-town', *, resources=True):
    snapshot = state.initial(story_id=story_id, seed=42)
    snapshot['resources'].pop('building', None)
    if not resources:
        del snapshot['resources']
    with closing(sqlite3.connect(path)) as db, db:
        timeline.schema(db)
        timeline.start(db, snapshot)


def files(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = root / 'saves'
        self.folder.mkdir()
        self.backup = root / 'backup'
        self.hot = self.folder / '甲.sqlite'
        self.enterContext(redirect_stdout(StringIO()))

    def run_tool(self, *options):
        tool.main(['--saves', str(self.folder), *options, *archive.names(self.folder)])

    def apply(self):
        self.run_tool('--apply', '--backup', str(self.backup))

    def verify(self):
        self.run_tool('--verify', '--backup', str(self.backup))

    def test_all_nodes_including_simulation_forks_undo_and_keyframe(self):
        create(self.hot)
        with closing(sqlite3.connect(self.hot)) as db, db:
            split = timeline.play(db, turn())
            timeline.mark(db, 'side', split, branch=True)
            event = dict(event_id='note', event_type='observation', projections_spec=[])
            future = timeline.play(db, turn(simulation={'events': [event]}), branch='main')
            side = timeline.play(db, turn(changes={'scenes': {'garden': {'name': '小花园'}}}), branch='side')
            timeline.mark(db, 'old', future, branch=False)
            timeline.move(db, split, branch='main')
            # Leave both an orphaned future and a reachable keyframe at step 20.
            for _ in range(timeline.INTERVAL - 1):
                timeline.play(db, turn(), branch='main')
            cas.Store(db).update('', {'unreachable': [None, True, 1]})
            self.assertTrue(timeline.reader(db, future).get('causal/events/note'))
        (self.folder / 'CURRENT').write_text('甲\n', encoding='utf-8')
        original = files(self.folder)
        self.run_tool('--dry-run')
        self.assertEqual(files(self.folder), original)
        self.assertFalse(self.backup.exists())
        self.apply()
        self.assertEqual(files(self.backup), original)
        published = files(self.folder)
        self.verify()
        self.apply()  # Already current: neither overwrite the backup nor republish.
        self.assertEqual(files(self.folder), published)
        self.assertEqual(files(self.backup), original)
        with story.database(self.hot) as db, story.database(self.backup / self.hot.name) as old:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (11,))
            self.assertEqual(timeline.active(db), timeline.active(old))
            self.assertEqual(timeline.position(db, 'main'), timeline.position(old, 'main'))
            self.assertEqual(timeline.position(db, 'side'), timeline.position(old, 'side'))
            self.assertEqual(timeline.reader(db, future).get('causal/events/note')['recorded_at'], future)
            self.assertIsNone(timeline.reader(db, side).get('causal/events/note'))
            for table in tool.offline.UNCHANGED:
                query = f'SELECT * FROM {table} ORDER BY 1'
                self.assertEqual(list(db.execute(query)), list(old.execute(query)), table)
            for left, right in zip(timeline.iter_nodes(old), timeline.iter_nodes(db), strict=True):
                node, _, _, before = left
                self.assertEqual(left[:3], right[:3])
                self.assertEqual(len(timeline._chain(old, node)), len(timeline._chain(db, node)))
                self.assertEqual(timeline.reader(db, node).root, timeline.reader(old, node).root)
                self.assertEqual(right[3]['schema_version'], 14)
                self.assertEqual(right[3]['resources'].pop('building'), {
                    'version': 1, 'enabled': True, 'policies': {s: 'commonsense' for s in before['scenes']},
                    'catalog': {}, 'templates': {'ordinary': {'kind': 'ordinary', 'name': '普通物品'}},
                    'sources': {}, 'recipes': {}, 'used': [], 'groups': {},
                    'guidance': '实际操作先查已有实体和背景；取放、消耗、晋升按动作预演。',
                })
                self.assertEqual(timeline._json(before), timeline._json(right[3]))

    def test_cold_no_resources_disabled_and_independent_domain(self):
        create(self.hot, resources=False)
        original = self.hot.stat()
        tide = self.folder / 'tide.sqlite'
        create(tide, 'tide')
        dream = self.folder / 'dream.sqlite'
        create(dream, 'chime')
        with closing(sqlite3.connect(dream)) as db, db:
            action = dict(id='sleep', type='chime.Sleep', roles={'actor': 'node:body'}, params={})
            timeline.play(db, dict(input='睡觉', narration='入梦。', advance={'event_only': True}, actions=[action]))
            asleep = timeline.load(db, 1)
            # Even a carrier cannot authorize the native workflow in a graph layer.
            asleep['characters']['traveler'].update(capabilities=['inventory.Carrier'], inventory=[])
            self.assertFalse(tool.building(asleep)['enabled'])
        with archive.locked(self.folder):
            archive.pack(dream)
        before = files(self.folder)
        self.apply()
        self.verify()
        self.assertEqual(files(self.backup), before)
        self.assertEqual(self.hot.stat().st_ino, original.st_ino)
        self.assertFalse(dream.exists())
        self.assertTrue(dream.with_suffix('.sqlite.zst').exists())
        with story.database(self.hot) as db:
            self.assertNotIn('resources', timeline.load(db, 0))
        for path in (tide, dream):
            with story.database(path) as db:
                for *_, snap in timeline.iter_nodes(db):
                    config = snap['resources']['building']
                    self.assertIs(config['enabled'], False)
                    for field in ('policies', 'templates', 'guidance', 'recipes', 'sources'):
                        self.assertFalse(config[field])

    def test_existing_child_binding_is_not_reset_or_merged(self):
        create(self.hot)
        custom = {'enabled': False, 'used': ['old'], 'groups': {'test': [1, True]}}
        with closing(sqlite3.connect(self.hot)) as db, db:
            child = state.advance(timeline.load(db, 0), turn())
            child['resources']['building'] = custom
            timeline.append(db, child)
            timeline.play(db, turn())
        self.apply()
        with story.database(self.hot) as db:
            self.assertTrue(timeline.load(db, 0)['resources']['building']['enabled'])
            for node in (1, 2):
                self.assertEqual(timeline.load(db, node)['resources']['building'], custom)

    def test_request_receipt_still_deduplicates(self):
        from story_server.service import SQLiteRepository

        create(self.hot)
        with story.database(self.hot) as db:
            version = story.version(self.hot, db, 0, timeline.load(db, 0), branch='main')
        args = Namespace(command='commit', version=version, turn=turn(), regenerate=None)
        repo = SQLiteRepository()
        with patch.multiple(story, SLOTS=self.folder, ACTIVE=self.folder / 'CURRENT'):
            result, duplicate = repo.submit('甲', 'main', args, 'request', 'digest')
            self.assertFalse(duplicate)
            self.apply()
            self.assertEqual(repo.submit('甲', 'main', args, 'request', 'digest'), (result, True))
        self.verify()

    def test_preview_ordinary_item_from_upgraded_node(self):
        create(self.hot)
        self.apply()
        with story.database(self.hot) as db:
            snap = timeline.load(db, 0)
            actor = 'character:' + snap['controlled_id']
            draft = turn(actions=[dict(id='make', type='building.Materialize', roles={'actor': actor},
                                       params={'item': 'paper', 'template': 'ordinary'}),
                                  dict(id='take', type='inventory.PickUp', roles={'actor': actor, 'item': 'item:paper'},
                                       params={})])
            after, report = story.preview_turn(snap, draft, db=db, node=0, agent_version='test')
            self.assertIn('paper', after['characters'][snap['controlled_id']]['inventory'])
            self.assertTrue(report['building']['ticket'])
            self.assertNotIn('paper', timeline.load(db, 0)['items'])

    def test_refuse_incomplete_inventory_backup_reuse_sidecar_and_writer(self):
        create(self.hot)
        original = files(self.folder)
        with self.assertRaises(ValueError):
            tool.run(self.folder, ['other'])
        wal = self.folder / '甲.sqlite-wal'
        wal.touch()
        with self.assertRaises(ValueError):
            tool.run(self.folder, ['甲'], apply=True, backup=self.backup)
        wal.unlink()
        with closing(sqlite3.connect(self.hot)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            with self.assertRaises(sqlite3.OperationalError):
                tool.run(self.folder, ['甲'], apply=True, backup=self.backup)
        self.assertFalse(self.backup.exists())
        self.backup.mkdir()
        with self.assertRaises(FileExistsError):
            tool.run(self.folder, ['甲'], apply=True, backup=self.backup)
        self.assertEqual(files(self.folder), original)

    def test_refuse_concurrent_change_before_publication(self):
        create(self.hot)
        original = self.hot.read_bytes()
        sync = tool.offline.sync_dir

        def concurrent(folder):
            sync(folder)
            if folder == self.backup:
                (self.folder / 'CURRENT').write_text('甲\n', encoding='utf-8')

        with patch.object(tool.offline, 'sync_dir', concurrent), self.assertRaisesRegex(ValueError, 'source changed'):
            tool.run(self.folder, ['甲'], apply=True, backup=self.backup)
        self.assertEqual(self.hot.read_bytes(), original)
        self.assertEqual((self.backup / self.hot.name).read_bytes(), original)

    def test_reject_wrong_versions_and_damaged_delta(self):
        with patch.object(timeline, 'DB_VERSION', 10):
            create(self.hot)
        for fault in ('database', 'snapshot', 'delta'):
            with self.subTest(fault=fault):
                if fault != 'database':
                    create(self.hot)
                    with closing(sqlite3.connect(self.hot)) as db, db:
                        if fault == 'snapshot':
                            hot = timeline.reader(db, 0).hot
                            timeline._promote(db, 0, dict(hot, schema_version=13))
                        else:
                            node = timeline.play(db, turn())
                            delta = timeline._chain(db, node)[0][3]
                            delta['result'] = '0' * 64
                            delta['sha256'] = timeline._digest([0, delta['patch'], delta['result']])
                            timeline._promote(db, node, delta)
                original = files(self.folder)
                with self.assertRaises(ValueError):
                    tool.run(self.folder, ['甲'], apply=True, backup=self.backup)
                self.assertEqual(files(self.folder), original)
                self.assertFalse(self.backup.exists())
                self.hot.unlink()

    def test_bad_rebuild_aborts_and_verify_detects_metadata_change(self):
        create(self.hot)
        original = files(self.folder)
        with patch.object(timeline, '_promote'), self.assertRaisesRegex(ValueError, 'hot frame mismatch'):
            tool.run(self.folder, ['甲'], apply=True, backup=self.backup)
        self.assertEqual(files(self.folder), original)
        self.assertFalse(self.backup.exists())
        self.apply()
        with closing(sqlite3.connect(self.hot)) as db, db:
            timeline.mark(db, 'new', 0, branch=False)
        with self.assertRaisesRegex(ValueError, 'tags'):
            tool.run(self.folder, ['甲'], checking=True, backup=self.backup)

    def test_partial_publish_rolls_back(self):
        create(self.hot)
        create(self.folder / 'b.sqlite')
        original = files(self.folder)
        replace = tool.offline.replace_slot

        def fail_second(src, dst):
            if dst == self.hot:
                raise OSError('second slot')
            replace(src, dst)

        with patch.object(tool.offline, 'replace_slot', fail_second), self.assertRaisesRegex(OSError, 'second slot'):
            tool.run(self.folder, ['b', '甲'], apply=True, backup=self.backup)
        self.assertEqual(files(self.folder), original)
        self.assertEqual(files(self.backup), original)

    def test_concurrent_replacement_of_next_slot_is_not_overwritten(self):
        create(self.hot)
        first = self.folder / 'b.sqlite'
        create(first)
        other = self.folder.parent / 'replacement.sqlite'
        create(other, 'tide')
        concurrent = other.read_bytes()
        original = files(self.folder)
        replace = tool.offline.replace_slot

        def change_next(src, dst):
            replace(src, dst)
            if dst == first and other.exists():
                replace(other, self.hot)

        with patch.object(tool.offline, 'replace_slot', change_next), self.assertRaisesRegex(ValueError, 'source changed'):
            tool.run(self.folder, ['b', '甲'], apply=True, backup=self.backup)
        self.assertEqual(files(self.folder), {**original, self.hot.name: concurrent})
        self.assertEqual(files(self.backup), original)
