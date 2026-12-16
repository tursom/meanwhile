"""Only in the frozen v14/12 tree: python -B -m unittest tools.frozen_export_tests"""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

if __package__:
    from . import export_native as tool
else:
    import export_native as tool

from runtime import game, store
import state
import timeline


def turn(**extra):
    return dict(input='wait\nagain', minutes=1, narration='稍后。', **extra)


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.folder / 'copy #1.sqlite'
        self.target = self.folder / 'new.jsonl'
        with closing(sqlite3.connect(self.source)) as db, db:
            timeline.schema(db)
            timeline.start(db, state.initial(seed=42))
            self.identity, = db.execute('SELECT id FROM save_identity').fetchone()

    def read(self, count, receipts):
        raw = self.target.read_bytes()
        self.assertNotIn(b'\r', raw)
        self.assertTrue(raw.endswith(b'\n'))
        lines = raw.splitlines(keepends=True)
        self.assertEqual(len(lines), 2 + count + receipts)
        header, *rows, footer = [json.loads(line.decode('utf-8')) for line in lines]
        self.assertEqual(footer, dict(nodes=count, receipts=receipts,
                                      sha256=hashlib.sha256(b''.join(lines[:-1])).hexdigest()))
        for row in rows[:count]:
            self.assertEqual(set(row), {'node', 'parent', 'step', 'state', 'private', 'summary'})
        return header, rows[:count], rows[count:], footer

    def test_cli_read_only_no_preferences_and_no_overwrite(self):
        before = self.source.read_bytes()
        stamp = self.source.stat().st_mtime_ns
        args = [sys.executable, '-B', tool.__file__, self.source, self.target]
        result = subprocess.run(args, cwd=self.folder, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        header, nodes, _, footer = self.read(1, 0)
        self.assertEqual(json.loads(result.stdout), footer)
        self.assertEqual(header, dict(format='meanwhile.transfer/1', save_id=self.identity, active='main',
                                      active_revision=0, branches={'main': dict(head=0, revision=0)},
                                      tags={}, preferences={}))
        self.assertEqual(nodes[0]['private'][game.MANIFEST], game.FORMAT)
        self.assertIsNone(nodes[0]['parent'])
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        original = self.target.read_bytes()
        with self.assertRaises(FileExistsError):
            tool.export(self.source, self.target)
        with self.assertRaises(FileExistsError):
            tool.export(self.source, self.source)
        self.assertEqual(self.target.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(self.source.stat().st_mtime_ns, stamp)
        self.assertEqual(set(self.folder.iterdir()), {self.source, self.target})

    def test_all_history_including_detached_leaf_receipts_and_private_memories(self):
        event = dict(summary='shared', participants=['anna'], witnesses=['tursom'], perspectives={'anna': 'secret'})
        simulation = dict(event_id='later', event_type='observation', projections_spec=[])
        results = [dict(request_id='a', digest='1' * 64, result=dict(branch='side', node=3, step=2, text='a\r\n')),
                   dict(request_id='z', digest='2' * 64, result=dict(branch='main', node=2, step=2,
                        rendered='原文\n', text='old version\n原文\n\n', outcomes=[True, 1, None]))]
        with closing(sqlite3.connect(self.source)) as db, db:
            timeline.init_narration_length(db, '800-1200')
            db.execute("INSERT INTO save_preferences VALUES ('other','001')")
            timeline.play(db, turn(graph={'events': {'meeting': event}},
                                   schedule=[dict(kind='lighting', scene='cafe', after=100, value='暗')]))
            timeline.mark(db, 'tag', 1, branch=False)
            timeline.mark(db, 'side', 1, branch=True)
            timeline.play(db, turn(simulation={'schedule': [dict(task_id='later', due_time=99, event=simulation)]}),
                          branch='main')
            timeline.play(db, turn(graph={'events': {'meeting': None}}), branch='side')
            timeline.move(db, 1, branch='main')  # node 2 is now completely unreferenced
            for _ in range(timeline.INTERVAL):
                timeline.play(db, turn(), branch='main')
            timeline.mark(db, 'idle', 3, branch=True, activate=False)
            for receipt in reversed(results):
                db.execute('INSERT INTO turn_receipts VALUES (?,?,?)',
                           (receipt['request_id'], receipt['digest'], json.dumps(receipt['result'])))
            expected = list(timeline.iter_nodes(db))
            summaries = [timeline.summary(db, n) for n, *_ in expected]
        with patch.object(timeline, 'play', side_effect=AssertionError('must not replay turns')):
            tool.export(self.source, self.target)
        header, nodes, receipts, _ = self.read(len(expected), 2)
        self.assertEqual(header, dict(format='meanwhile.transfer/1', save_id=self.identity, active='side',
                        active_revision=3, branches={'side': dict(head=3, revision=1), 'idle': dict(head=3, revision=0),
                        'main': dict(head=3 + timeline.INTERVAL, revision=3 + timeline.INTERVAL)},
                        tags={'tag': 1}, preferences={'narration_length': '800-1200', 'other': '001'}))
        self.assertEqual(receipts, results)
        for row, (node, parent, step, facts), summary in zip(nodes, expected, summaries, strict=True):
            self.assertEqual((row['node'], row['parent'], row['step']), (node, parent, step))
            self.assertEqual(timeline._json(row['state']), timeline._json(facts))
            self.assertEqual(row['summary'], summary)
            self.assertNotIn('$blocks', row['private'])
        self.assertTrue(nodes[1]['state']['pending'])
        self.assertTrue(nodes[1]['state']['resources']['catalog'])
        self.assertNotIn('meeting', nodes[3]['state']['graph']['events'])
        self.assertFalse(any(key.startswith('@scope/actors/') for key in nodes[0]['private']))
        accounts = {v['subject']: v['summary'] for k, v in nodes[3]['private'].items() if '/episodes/' in k}
        self.assertEqual(accounts, {'anna': 'secret', 'tursom': 'shared'})
        self.assertEqual(nodes[3]['private']['$serial'], 2)
        self.assertTrue(nodes[2]['private']['$simulation'])
        self.assertIn('scheduled/later', nodes[2]['private'])
        self.assertIn('@schedule/000000000000000099/later', nodes[2]['private'])
        self.assertNotIn('scheduled/later', nodes[4]['private'])

    def test_program_generations_pending_and_opaque_records_by_original_key(self):
        pending = {'pending': {'token': {'frozen': [None, True, 1], 'timestamp': 77}}}
        with closing(sqlite3.connect(self.source)) as db, db:
            program = store.TimelineStore(db)
            program.create('bound', 'plan', {'A': {'value': 1}}, pending, {'scopes': [{'id': 'A', 'gen': 1}]})
            program.publish('bound', 1, {'A': {'value': 2}}, {}, {'scopes': [{'id': 'A', 'gen': 2}]})
            program.rewind('bound', 1, 2)
            view = timeline.reader(db, 2)
            extra = {'opaque/\n雪': [False, 0, None], '@scope/custom': {'nested': {'': 'x'}}}
            root = view.store.update(view.root, extra)
            timeline._promote(db, 2, {**view.hot, '$blocks': root})
            view.store.update('', {'unreachable': 1})
            tags = dict(db.execute('SELECT name,node FROM tags'))
        tool.export(self.source, self.target)
        header, nodes, _, _ = self.read(3, 0)
        self.assertEqual(header['tags'], tags)
        self.assertEqual(header['branches']['bound'], dict(head=1, revision=3))
        self.assertNotIn(store.ARTIFACT, nodes[0]['private'])
        for gen in (1, 2):
            private = nodes[gen]['private']
            self.assertEqual(private[store.ARTIFACT], 'plan')
            self.assertEqual(private[store.EXEC], pending if gen == 1 else {})
            self.assertEqual(private[store.META], {'scopes': [{'id': 'A', 'gen': gen}]})
            self.assertEqual(private[store.CONTENT + 'A'], [gen, {'value': gen}])
            self.assertNotIn('unreachable', private)
            self.assertNotIn(store.PREFIX, json.dumps(nodes[gen]['state']))
        for key, value in extra.items():
            self.assertEqual(nodes[2]['private'][key], value)
            self.assertNotIn(key, nodes[1]['private'])

    def test_sparse_ids_from_legacy_copy_are_not_renumbered(self):
        copy = self.folder / 'sparse.sqlite'
        with closing(sqlite3.connect(self.source)) as db, db, closing(sqlite3.connect(copy)) as dest, dest:
            timeline.play(db, turn())
            timeline.move(db, 0)
            timeline.play(db, turn())
            timeline.play(db, turn())
            timeline.schema(dest)
            timeline.export(db, dest, 3)
        tool.export(copy, self.target)
        header, nodes, _, _ = self.read(3, 0)
        self.assertEqual(header['branches']['main'], dict(head=3, revision=0))
        self.assertEqual([(n['node'], n['parent'], n['step']) for n in nodes],
                         [(0, None, 0), (2, 0, 1), (3, 2, 2)])

    def test_corruption_never_publishes_or_leaves_temp(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            timeline.play(db, turn())
            timeline.move(db, 0)
        clean = self.source.read_bytes()
        for sql in ('PRAGMA user_version=11', 'CREATE TABLE other(x)', "INSERT INTO tags VALUES ('bad',99)",
                    'DELETE FROM summaries WHERE id=1', "UPDATE nodes SET snapshot='{}' WHERE id=1",
                    "INSERT INTO turn_receipts VALUES ('r','digest','[]')",
                    "INSERT INTO turn_receipts VALUES ('r','digest','{\"x\":1,\"x\":2}')",
                    "INSERT INTO turn_receipts VALUES ('r','digest','{\"x\":NaN}')",
                    "UPDATE active SET revision=-1", 'DELETE FROM cas_objects'):
            with self.subTest(sql=sql), TemporaryDirectory(dir=self.folder) as output:
                self.source.write_bytes(clean)
                with closing(sqlite3.connect(self.source)) as db, db:
                    db.execute('PRAGMA foreign_keys=OFF')
                    db.execute(sql)
                with self.assertRaises((ValueError, sqlite3.Error)):
                    tool.export(self.source, Path(output) / 'bad.jsonl')
                self.assertEqual(list(Path(output).iterdir()), [])

    def test_sidecars_wal_and_missing_input(self):
        with self.assertRaises(ValueError):
            tool.export(self.folder / 'missing', self.target)
        for suffix in ('-wal', '-shm', '-journal'):
            path = self.source.with_name(self.source.name + suffix)
            with self.assertRaises(ValueError):
                tool.export(self.source, path)
            path.touch()
            with self.assertRaises(ValueError):
                tool.export(self.source, self.target)
            path.unlink()
        with closing(sqlite3.connect(self.source)) as db:
            db.execute('PRAGMA journal_mode=WAL')
        with self.assertRaisesRegex(ValueError, 'rollback-journal'):
            tool.export(self.source, self.target)
        self.assertEqual(list(self.folder.iterdir()), [self.source])

    def test_refuse_changed_source_before_publish(self):
        write = tool._write

        def change(db, stream):
            self.assertEqual(db.execute('PRAGMA query_only').fetchone(), (1,))
            footer = write(db, stream)
            stamp = self.source.stat().st_mtime_ns
            os.utime(self.source, ns=(stamp, stamp + 10**10))
            return footer

        with patch.object(tool, '_write', change), self.assertRaisesRegex(ValueError, 'source changed'):
            tool.export(self.source, self.target)
        self.assertEqual(list(self.folder.iterdir()), [self.source])

    def test_failure_during_readback_and_racing_destination(self):
        with patch.object(hashlib, 'file_digest', return_value=hashlib.sha256()), self.assertRaisesRegex(
                ValueError, 'readback'):
            tool.export(self.source, self.target)
        self.assertEqual(list(self.folder.iterdir()), [self.source])
        publish = tool.local_files.publish_new

        def race(folder, tmp, name):
            self.target.write_bytes(b'created by another process')
            publish(folder, tmp, name)

        with patch.object(tool.local_files, 'publish_new', race), self.assertRaises(FileExistsError):
            tool.export(self.source, self.target)
        self.assertEqual(self.target.read_bytes(), b'created by another process')
        self.assertEqual(set(self.folder.iterdir()), {self.source, self.target})


if __name__ == '__main__':
    unittest.main()
