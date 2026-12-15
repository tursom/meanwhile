"""Offline 14/11 -> 14/12 migration. Never open the workspace's save directory."""

from contextlib import closing, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import archive
import cas
from runtime import game
import state
import story
import timeline as tree

with patch.object(sys, 'path', [str(Path(__file__).resolve().parents[1] / 'tools'), *sys.path]):
    import migrate_scopes as tool


def turn(**extra):
    return dict(input='wait', narration='A minute passes.', minutes=1, **extra)


def legacy(path, *, fork=False):
    # Make real facts and topology, then encode only the old ordered event
    # indexes in a clean object pool. No old reader in the current engine.
    with closing(sqlite3.connect(':memory:')) as db, closing(sqlite3.connect(path)) as old, old:
        tree.schema(db)
        tree.start(db, state.initial(seed=42))
        event = dict(summary='shared', participants=['anna'], witnesses=['tursom'], perspectives={'anna': 'private'})
        tree.play(db, turn(graph={'events': {'meeting': event}}))
        if fork:
            tree.mark(db, 'side', 1, branch=True)
            sim = dict(event_id='note', event_type='observation', projections_spec=[])
            tree.play(db, turn(simulation={'events': [sim]}), branch='main')
            tree.play(db, turn(graph={'events': {'meeting': None}}), branch='side')
            tree.mark(db, 'checkpoint', 2, branch=False)
            tree.play(db, turn(graph={'events': {'other': dict(summary='only main', participants=['anna'])}}),
                      branch='main')
            tree.play(db, turn(), branch='side')
            for _ in range(tree.INTERVAL - 3):
                tree.play(db, turn(), branch='main')
            tree.move(db, 2, branch='main')
            for table in ('nodes', 'summaries'):
                db.execute(f'UPDATE {table} SET id=999 WHERE id=(SELECT max(id) FROM {table})')
        db.execute("INSERT INTO turn_receipts VALUES ('key','digest','opaque result')")
        expected = list(tree.iter_nodes(db))
        db.commit()
        db.backup(old)
        old.execute('DELETE FROM cas_objects')
        store = cas.Store(old)
        frames = {}
        for node, parent, _, _ in expected:
            view = tree.reader(db, node)
            records = {k: v for k, v in view.items('') if not k.startswith('@scope/')}
            for key, (seq, event) in view.items('events/'):
                for who in event['participants'] + event['witnesses']:
                    records[f'@memory/{who}/{seq:020}'] = key.removeprefix('events/')
            hot = frames[node] = {**view.hot, '$blocks': store.update('', records)}
            payload = tree._chain(db, node)[0][3]
            if tree.MARKER in payload:
                changes = tree._changes(frames[parent], hot)
                result = tree._digest(hot)
                payload.update(patch=changes, result=result, sha256=tree._digest([parent, changes, result]))
            else:
                payload = hot
            tree._promote(old, node, payload)
        store.update('', {'unreachable': [True, 1, None]})
        old.execute('PRAGMA user_version=11')
        return expected


def files(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


class ScopeMigrationTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = root / 'isolated'
        self.folder.mkdir()
        self.backup = root / 'private'
        self.hot = self.folder / 'test.sqlite'
        self.names = ['test']
        self.enterContext(redirect_stdout(StringIO()))

    def apply(self):
        tool.run(self.folder, self.names, apply=True, backup=self.backup)

    def verify(self):
        tool.run(self.folder, self.names, checking=True, backup=self.backup)

    def cold(self):
        path = self.folder / 'a.sqlite.zst'
        with self.hot.open('rb') as src:
            archive._compress(src, path)
        self.names.append('a')
        return path

    def test_every_node_real_parent_and_world_facts(self):
        expected = legacy(self.hot, fork=True)
        original = files(self.folder)
        with self.assertRaises(ValueError), story.database(self.hot):
            self.fail('legacy slot accepted')
        with tool.readonly(self.hot) as db, self.assertRaises(ValueError):
            tree.reader(db, 0)
        parents = []

        def upgrade(db, old, parent):
            parents.append(parent and parent['$blocks'])
            result = real(db, old, parent)
            old.clear()  # _forward and the delta base must be private.
            if parent:
                parent.clear()
            return result

        real = game.upgrade
        with patch.object(game, 'upgrade', upgrade):
            self.apply()
        self.assertEqual(files(self.backup), original)
        with story.database(self.hot) as db, tool.readonly(self.backup / self.hot.name) as before:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (12,))
            self.assertEqual(tree._json(list(tree.iter_nodes(db))), tree._json(expected))
            self.assertEqual(parents, [tree.reader(db, p).root if p is not None else None for _, p, *_ in expected])
            self.assertEqual(tree.position(db, 'main'), tree.position(before, 'main'))
            self.assertEqual(tree.position(db, 'side'), tree.position(before, 'side'))
            self.assertEqual(tree.active(db), tree.active(before))
            self.assertEqual(tree.reader(db, 2).get('causal/events/note')['recorded_at'], 2)
            self.assertIsNone(tree.reader(db, 3).get('causal/events/note'))
            for node, *_ in expected:
                view = tree.reader(db, node)
                self.assertEqual(len(tree._chain(before, node)), len(tree._chain(db, node)))
                self.assertEqual(view.get(game.MANIFEST), game.FORMAT)
                self.assertFalse(list(view.items('@memory/')))
            self.assertEqual(tree.reader(db, 5).memories('anna')[-1]['summary'], 'private')
            self.assertEqual(tree.reader(db, 5).memories('tursom')[-1]['summary'], 'shared')
            self.assertEqual(tree.reader(db, 999).memories('anna')[-1]['summary'], 'only main')
            episodes = list(tree.reader(db, 5).items('@scope/actors/anna/'))
            self.assertTrue(episodes[-1][1]['imported'])
            self.assertEqual(episodes[-1][1]['turn'], 1)
        self.verify()
        with self.assertRaisesRegex(ValueError, 'user_version'):
            tool.run(self.folder, self.names)

    def test_default_rehearsal_and_cold_publication(self):
        legacy(self.hot)
        cold = self.cold()
        marker = self.folder / 'CURRENT'
        marker.write_bytes(b'a\n')
        original = files(self.folder)
        stamps = tool.inventory(self.folder, self.names)
        tool.main(['--saves', str(self.folder), *self.names])
        self.assertEqual(tool.inventory(self.folder, self.names), stamps)
        self.assertEqual(files(self.folder), original)
        self.assertFalse(self.backup.exists())
        self.apply()
        self.assertEqual(files(self.backup), original)
        self.assertEqual(archive._stamp(marker), stamps['CURRENT'])
        if os.name != 'nt':
            self.assertEqual(self.backup.stat().st_mode & 0o777, 0o700)
            for file in [*self.backup.iterdir(), cold, self.hot]:
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        published = files(self.folder)
        self.verify()
        self.assertEqual(files(self.folder), published)
        with story.database(cold.with_suffix('')) as db:
            self.assertEqual(tree.reader(db, 1).memories('anna')[-1]['summary'], 'private')
        marker.write_bytes(b'test\n')
        with self.assertRaisesRegex(ValueError, 'CURRENT'):
            self.verify()

    def test_reject_paired_unknown_and_corrupt_sources_before_backup(self):
        legacy(self.hot)
        self.cold()
        original = self.hot.read_bytes()
        for sql, error in [('CREATE TABLE v8_native_nodes(node,head)', 'paired v8'),
                           ('CREATE TABLE v8_commits(cid)', 'paired v8'),
                           ('CREATE TABLE unknown(id)', 'unsupported'),
                           ('PRAGMA user_version=10', 'user_version'),
                           ('PRAGMA user_version=12', 'user_version'),
                           ("UPDATE nodes SET snapshot=json_set(snapshot,'$.schema_version',13) WHERE id=0", '.'),
                           ('DELETE FROM summaries WHERE id=1', '.'), ('DELETE FROM cas_objects', 'CAS'),
                           ('DELETE FROM save_identity', 'identity'), (None, '.')]:
            with self.subTest(sql=sql):
                self.hot.write_bytes(original)
                with closing(sqlite3.connect(self.hot)) as db, db:
                    if sql:
                        db.execute(sql)
                    else:
                        delta = tree._chain(db, 1)[0][3]
                        delta['result'] = '0' * 64
                        delta['sha256'] = tree._digest([0, delta['patch'], delta['result']])
                        tree._promote(db, 1, delta)
                damaged = files(self.folder)
                with self.assertRaisesRegex(ValueError, error):
                    self.apply()
                self.assertEqual(files(self.folder), damaged)
                self.assertFalse(self.backup.exists())

    def test_failed_replay_releases_read_lock_before_cleanup(self):
        legacy(self.hot)
        with closing(sqlite3.connect(self.hot)) as source, closing(sqlite3.connect(self.hot, timeout=0)) as probe:
            with source:
                source.execute("UPDATE nodes SET snapshot=json_set(snapshot,'$.schema_version',13) WHERE id=0")
            try:
                tool.rebuild(source, self.folder / 'staged.sqlite')
            except ValueError:
                # Probe while the traceback still holds the failed replay's locals.
                probe.execute('BEGIN EXCLUSIVE')
            else:
                self.fail('invalid snapshot accepted')

    def test_bad_upgrade_cannot_publish(self):
        legacy(self.hot)
        original = files(self.folder)
        real = game.upgrade

        def faulty(db, old, parent):
            hot = real(db, old, parent)
            if edit:
                hot['$blocks'] = cas.Store(db).update(hot['$blocks'], edit)
            else:
                hot['$serial'] += 1
            return hot

        for edit in ({}, {'@memory/bad': 'bad'}, {'causal/events/unexpected': True}, {game.MANIFEST: None}):
            with self.subTest(edit=edit), patch.object(game, 'upgrade', faulty), self.assertRaises(ValueError):
                self.apply()
            self.assertEqual(files(self.folder), original)
            self.assertFalse(self.backup.exists())

    def test_never_discard_an_unrecognized_account(self):
        legacy(self.hot)
        original = self.hot.read_bytes()
        for key in ('@memory/anna/00000000000000000099', '@scope/manifest'):
            self.hot.write_bytes(original)
            with closing(sqlite3.connect(self.hot)) as db, db:
                hot = tree._materialize(tree._chain(db, 0))
                hot['$blocks'] = cas.Store(db).update(hot['$blocks'], {key: 'unexpected'})
                tree._promote(db, 0, hot)
            damaged = files(self.folder)
            with self.assertRaisesRegex(ValueError, 'memory index|unexpected scopes'):
                self.apply()
            self.assertEqual(files(self.folder), damaged)
            self.assertFalse(self.backup.exists())

    def test_verify_detects_receipt_scope_and_object_changes(self):
        legacy(self.hot)
        self.apply()
        published = self.hot.read_bytes()
        for fault in ('turn_receipts', 'nodes', 'cas_objects'):
            with self.subTest(fault=fault):
                self.hot.write_bytes(published)
                with closing(sqlite3.connect(self.hot)) as db, db:
                    if fault == 'turn_receipts':
                        db.execute("UPDATE turn_receipts SET result='different'")
                    elif fault == 'nodes':
                        view = tree.reader(db, 1)
                        key, episode = next(view.items('@scope/actors/anna/'))
                        root = view.store.update(view.root, {key: dict(episode, summary='wrong')})
                        payload = tree._chain(db, 1)[0][3]
                        payload['patch']['$blocks'] = [root]
                        payload['result'] = tree._digest({**view.hot, '$blocks': root})
                        payload['sha256'] = tree._digest([0, payload['patch'], payload['result']])
                        tree._promote(db, 1, payload)
                    else:
                        cas.Store(db).update('', {'extra': 1})
                with self.assertRaisesRegex(ValueError, fault):
                    self.verify()

    def test_inventory_locks_backups_and_archives(self):
        legacy(self.hot)
        with self.assertRaises(ValueError):
            tool.run(self.folder, ['other'])
        for options in (dict(apply=True), dict(backup=self.backup), dict(apply=True, backup=self.folder / 'bad')):
            with self.assertRaises(ValueError):
                tool.run(self.folder, self.names, **options)
        for suffix in ('-wal', '-shm', '-journal', '.zst'):
            bad = self.folder / (self.hot.name + suffix)
            bad.touch()
            with self.assertRaises(ValueError):
                self.apply()
            bad.unlink()
        with closing(sqlite3.connect(self.hot)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            with self.assertRaises(sqlite3.OperationalError):
                self.apply()
        self.assertFalse(self.backup.exists())
        self.backup.mkdir()
        with self.assertRaises(FileExistsError):
            self.apply()
        self.backup.rmdir()
        with self.cold().open('ab') as stream:
            stream.write(b'extra')
        damaged = files(self.folder)
        with self.assertRaises(ValueError):
            self.apply()
        self.assertEqual(files(self.folder), damaged)
        self.assertFalse(self.backup.exists())

    def test_rollback_after_first_slot(self):
        legacy(self.hot)
        self.cold()
        original = files(self.folder)
        replace = tool.replace_slot

        def fail(src, dst):
            if dst == self.hot:
                raise OSError('injected failure')
            replace(src, dst)

        with patch.object(tool, 'replace_slot', fail), self.assertRaisesRegex(OSError, 'injected'):
            self.apply()
        self.assertEqual(files(self.folder), original)
        self.assertEqual(files(self.backup), original)

    def test_backup_changed_before_publish(self):
        legacy(self.hot)
        original = files(self.folder)
        sync = tool.sync_dir

        def race(folder):
            sync(folder)
            if folder == self.backup:
                (self.backup / self.hot.name).write_bytes(b'changed')

        with patch.object(tool, 'sync_dir', race), self.assertRaisesRegex(ValueError, 'backup changed'):
            self.apply()
        self.assertEqual(files(self.folder), original)

    def test_concurrent_replacement_not_overwritten(self):
        legacy(self.hot)
        first = self.cold()
        original = files(self.folder)
        other = self.folder.parent / 'external'
        other.write_bytes(b'concurrent')
        replace = tool.replace_slot

        def race(src, dst):
            replace(src, dst)
            if dst == first and other.exists():
                replace(other, self.hot)

        with patch.object(tool, 'replace_slot', race), self.assertRaisesRegex(ValueError, 'source changed'):
            self.apply()
        self.assertEqual(files(self.folder), {**original, self.hot.name: b'concurrent'})
        self.assertEqual(files(self.backup), original)
