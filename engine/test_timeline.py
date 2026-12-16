"""Native facts, immutable history and atomic reference changes in private slots."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import meanwhile_native
from meanwhile_native import ConflictError
from native_db import NativeDB, VersionConflict, temporary
import state
import timeline as tree


def turn(step):
    return {'input': f'动作 {step}', 'narration': f'回应 {step}', 'minutes': 1}


class TimelineTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'test.sqlite'
        self.db = self.enterContext(closing(NativeDB(self.path, 'rwc')))
        self.root = state.initial(seed=1)
        with self.db:
            tree.schema(self.db)
            tree.start(self.db, self.root)

    def reopen(self, mode='rw'):
        self.db.close()
        self.db = self.enterContext(closing(NativeDB(self.path, mode)))

    def records(self):
        # Public references alone cannot detect leaked, unreferenced writes.
        with closing(sqlite3.connect(self.path)) as raw:
            return dict(raw.execute('SELECT k,v FROM records'))

    def play(self, count):
        states = [self.root]
        with self.db:
            self.db.begin(write=True)
            for step in range(1, count + 1):
                states.append(state.advance(states[-1], turn(step)))
                self.assertEqual(tree.play(self.db, turn(step)), step)
        return states

    def test_rendered_context_diff(self):
        before = {'room': {'x': 1, 'y': 2}, 'observers': ['a'], 'items': {'a.b': {'c': None}}}
        after = {'room': {'x': None, 'y': 2}, 'observers': [], 'items': {'a.b': {}}}
        self.assertEqual(tree.context_changes(before, after), {
            'changed': {'room': {'x': None}, 'observers': []}, 'removed': [['items', 'a.b', 'c']]})

    def test_native_container_and_explicit_branch_revisions(self):
        self.assertEqual(tree.DB_VERSION, 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA application_id').fetchone(), (0x4D574C44,))
            self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (tree.DB_VERSION,))
            self.assertEqual(list(db.execute("SELECT name FROM sqlite_schema WHERE type='table'")), [('records',)])
            self.assertEqual(list(db.execute('PRAGMA table_info(records)')), [
                (0, 'k', 'BLOB', 1, None, 1), (1, 'v', 'BLOB', 1, None, 0)])
            self.assertEqual(list(db.execute('SELECT DISTINCT typeof(k),typeof(v) FROM records')), [('blob', 'blob')])
        identity = self.db.info()['save_id']
        self.assertTrue(identity)
        self.assertEqual(tree.position(self.db, 'main'), ('main', 0, (identity, 0)))
        tree.mark(self.db, 'side', 0, branch=True, activate=False)
        tree.play(self.db, turn(1), branch='side')
        self.assertEqual(tree.position(self.db, 'side'), ('side', 1, (identity, 1)))
        self.assertEqual(tree.active(self.db), ('main', 0, 0))
        tree.play(self.db, turn(2), branch='main')
        self.assertEqual(tree.position(self.db, 'main'), ('main', 2, (identity, 1)))
        self.assertEqual(tree.active(self.db), ('main', 2, 1))
        self.assertEqual(list(tree.nodes(self.db)), [(0, None, 0), (1, 0, 1), (2, 0, 1)])
        with self.assertRaises(FileNotFoundError):
            tree.position(self.db, 'missing')

    def test_catalog_selects_refs_without_changing_public_write_replies(self):
        db = self.db
        tree.mark(db, 'root', 0, branch=False)
        tree.play(db, turn(1))
        tree.mark(db, 'later', 1, branch=False)
        self.assertEqual(db.fork('side', 0), db.info())
        tree.checkout(db, 'side')
        full = db.info()
        for branch, tag in ((None, None), ('main', 'root'), ('missing', 'later'), ('side', 'missing')):
            with self.subTest(branch=branch, tag=tag):
                name = full['active'] if branch is None else branch
                expected = dict(full, branch_count=2, tag_count=2,
                                branches={k: v for k, v in full['branches'].items() if k == name},
                                tags={k: v for k, v in full['tags'].items() if k == tag})
                self.assertEqual(db.catalog(branch, tag=tag), expected)
                with patch.object(meanwhile_native, 'SPLIT_REFS', False, create=True):
                    self.assertEqual(db.catalog(branch, tag=tag), expected)
        self.assertEqual(db.undo('main', full['branches']['main']), db.info())

    def test_ref_write_selects_protocol_before_call_and_never_retries(self):
        for split in (False, True):
            with self.subTest(split=split), patch.object(meanwhile_native, 'SPLIT_REFS', split, create=True), \
                    patch.object(self.db, '_call', side_effect=ValueError('failed')) as call:
                with self.assertRaisesRegex(ValueError, 'failed'):
                    tree.mark(self.db, 'side', 0, branch=True)
                call.assert_called_once_with('fork', name='side', node=0, **({'compact': True} if split else {}))

    def test_export_preserves_length_including_absence(self):
        for length in (None, 'medium'):
            if length:
                tree.init_narration_length(self.db, length)
            with closing(temporary()) as dest, dest:
                tree.schema(dest)
                tree.export(self.db, dest, 0)
                self.assertEqual(tree.narration_length(dest), length)
                self.assertEqual(tree.load(dest, 0), self.root)

    def test_immutable_summary_pages_and_stale_cursor(self):
        self.play(3)
        tree.mark(self.db, 'side', 1, branch=True)
        tree.play(self.db, turn(4))
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            self.assertEqual(tree.node_count(self.db), 5)
            self.assertEqual([call.args[0] for call in calls.call_args_list], ['node_count'])
            rows, cursor = tree.node_page(self.db, limit=2, ancestor=4)
            self.assertEqual([r[0] for r in rows], [4, 1])
            self.assertEqual(rows[0][3]['turn'], turn(4))
            self.assertEqual([call.args[0] for call in calls.call_args_list], ['node_count', 'node_page'])
        self.assertIsNotNone(cursor)
        rows, end = tree.node_page(self.db, cursor=cursor, ancestor=4)
        self.assertEqual([r[0] for r in rows], [0])
        self.assertIsNone(end)
        tree.move(self.db, 1)
        self.assertEqual(tree.node_count(self.db), 5)
        with self.assertRaises(ValueError):
            tree.node_page(self.db, cursor=cursor, ancestor=4)

    def test_page_in_staged_workspace_and_pinned_snapshot(self):
        self.play(2)
        with closing(NativeDB(self.path, 'ro')) as reader, reader:
            reader.begin(optimistic=True)
            rows, cursor = tree.node_page(reader, limit=1)
            self.assertEqual(rows[0][0], 2)
            with self.db:
                self.db.begin(write=True, optimistic=True)
                tree.play(self.db, turn(3))
                self.assertEqual(tree.node_count(self.db), 4)
                self.assertEqual([r[0] for r in tree.node_page(self.db)[0]], [3, 2, 1, 0])
            self.assertEqual(tree.node_count(reader), 3)
            self.assertEqual([r[0] for r in tree.node_page(reader, cursor=cursor)[0]], [1, 0])
            self.assertEqual([r[0] for r in tree.nodes(reader)], [0, 1, 2])
        self.assertEqual(tree.node_count(self.db), 4)

    def test_reject_invalid_facts_before_initialization(self):
        root = self.root
        self.assertEqual(root['schema_version'], 14)
        with closing(temporary()) as dest, dest:
            tree.schema(dest)
            for key, value in [*(('schema_version', version) for version in range(8, 14)),
                               ('tracking', {**root['tracking'], 'turn': True}), ('step', False),
                               ('$blocks', '0' * 64), ('$types', 'bad'), ('$custom', 0), ('$serial', -1),
                               ('$pulse', True), ('characters', {}), ('controlled_id', 'unknown')]:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    tree.start(dest, {**root, key: value})
            for key in ('schema_version', 'definitions', 'components', 'tracking'):
                with self.subTest(missing=key), self.assertRaises(ValueError):
                    tree.start(dest, {k: v for k, v in root.items() if k != key})
            tree.start(dest, root)
            self.assertEqual(list(tree.nodes(dest)), [(0, None, 0)])

    def test_direct_reads_and_bounded_history(self):
        states = self.play(41)
        self.reopen('ro')
        self.assertEqual(list(tree.history(self.db, 41, 0)), [])
        self.assertEqual(list(tree.history(self.db, 41, 23)), list(enumerate(states))[::-1][:23])
        with patch.object(self.db, '_call', wraps=self.db._call) as call:
            self.assertEqual(tree.load(self.db, 41), states[41])
            call.assert_called_once_with('read', node=41, path=())
        with patch.object(self.db, 'read', side_effect=AssertionError('unexpected full read')):
            self.assertEqual([i for i, _ in tree.recent(self.db, 41, 2)], [41, 40])
            self.assertEqual([s['turn'] for _, _, _, s in tree.summaries(self.db)][1:],
                             [turn(i) for i in range(1, 42)])
        self.assertEqual(self.db.read(19, 'turn', 'narration'), turn(19)['narration'])
        self.assertEqual(tree.load(self.db, 20), states[20])

    def test_exact_json_values_and_uninterpreted_keys(self):
        key = '.a/1~\\[]\n\x00雪'
        changes = [
            {'': {key: True}, 'list': [True, {'k': [False]}], 'empty': [1], 'gone': None,
             '$blocks': {'patch': None}, 'number': 0, 'object': None},
            {'': {key: 1}, 'list': [1, {'k': [0]}], 'empty': [],
             '$blocks': {}, 'number': False, 'object': {'x': []}, 'null': None},
            {'': {key: None}, 'list': {}, 'empty': None, 'number': 0.0, 'object': []},
            {},
        ]
        previous = self.root
        for step, edits in enumerate(changes, 1):
            after = state.switch_control(previous, 'anna' if step % 2 else 'tursom')
            after['turn']['changes'] = edits
            before = deepcopy(previous)
            node = tree.append(self.db, after, previous)
            self.assertEqual(previous, before)
            self.assertEqual(json.dumps(tree.load(self.db, node), sort_keys=True), json.dumps(after, sort_keys=True))
            previous = after
        self.reopen('ro')
        self.assertIs(self.db.read(1, 'turn', 'changes', '', key), True)
        self.assertIs(type(self.db.read(2, 'turn', 'changes', '', key)), int)
        self.assertIsNone(self.db.read(2, 'turn', 'changes', 'null'))
        with self.assertRaises(ValueError):
            self.db.read(2, 'turn', 'changes', 'gone')
        self.assertEqual(self.db.read(4, 'turn', 'changes'), {})

    def test_settled_values_only(self):
        draft = {**turn(1), 'changes': {'world': {'extensions': {
            'ticket': {'type': 'core.Boolean', 'label': '票', 'value': True, 'remaining_minutes': 1}}}},
            'payments': [{'from': 'external', 'to': 'anna', 'amount': 10, 'reason': '找零'}]}
        first = state.advance(self.root, draft)
        second = state.advance(first, turn(2))
        third = state.switch_control(second, 'anna')
        tree.play(self.db, draft)
        tree.play(self.db, turn(2))
        tree.append(self.db, third, second)
        self.reopen('ro')
        with patch.object(state, 'advance', side_effect=AssertionError), \
                patch.object(state, 'tick', side_effect=AssertionError), \
                patch('native_simulation.settle', side_effect=AssertionError):
            self.assertEqual(list(tree.history(self.db, 3, 3)), [(3, third), (2, second), (1, first)])
            self.assertNotIn('ticket', self.db.read(2, 'world', 'extensions'))
            self.assertEqual(self.db.read(1, 'characters', 'anna', 'cash'), self.root['characters']['anna']['cash'] + 10)
            self.assertEqual(self.db.read(3, 'tracking', 'turn'), 2)

    def test_fork_history_interleaving_and_export(self):
        states = self.play(5)
        with self.db:
            self.db.begin(write=True)
            tree.mark(self.db, '标签', 2, branch=False)
            tree.mark(self.db, '支线', 2, branch=True)
            side = state.switch_control(states[2], 'anna')
            tree.append(self.db, side, states[2])
            tree.checkout(self.db, 'main')
            main = state.advance(states[5], turn(6))
            tree.play(self.db, turn(6))
            tree.checkout(self.db, '支线')
            last = state.advance(side, turn(4))
            tree.play(self.db, turn(4))
        info = self.db.info()
        self.reopen('ro')
        self.assertEqual(self.db.info(), info)
        self.assertEqual(tree.resolve(self.db, SimpleNamespace(tag='标签')), 2)
        self.assertEqual(tree.resolve(self.db, SimpleNamespace(step=3)), 6)
        self.assertEqual(tree.resolve(self.db, SimpleNamespace(step=3), branch='main'), 3)
        self.assertEqual([s for _, _, _, s in tree.iter_nodes(self.db)], states + [side, main, last])
        expected = [(8, last), (6, side), (2, states[2]), (1, states[1]), (0, self.root)]
        self.assertEqual(list(tree.history(self.db, 8, -1)), expected)
        with closing(temporary()) as dest:
            with dest:
                tree.schema(dest)
                tree.export(self.db, dest, 8)
            self.db.close()
            self.assertNotEqual(dest.info()['save_id'], info['save_id'])
            self.assertEqual(tree.active(dest), ('main', 8, 0))
            self.assertEqual(dest.info()['tags'], {})
            self.assertEqual(dest.info()['branches'], {'main': {'head': 8, 'revision': 0}})
            self.assertEqual(list(tree.nodes(dest)), [(0, None, 0), (1, 0, 1), (2, 1, 2), (6, 2, 3), (8, 6, 4)])
            self.assertEqual(tree.node_count(dest), 5)
            self.assertEqual(dest.info()['next'], 9)
            self.assertEqual(list(tree.history(dest, 8, -1)), expected)
            self.assertEqual(tree.play(dest, turn(5)), 9)
            self.assertEqual(tree.load(dest, 9), state.advance(last, turn(5)))

    def test_undo_rejects_stale_position_and_preserves_abandoned_future(self):
        states = self.play(3)
        old = self.db.info()['branches']['main']
        states.append(state.advance(states[3], turn(4)))
        tree.play(self.db, turn(4))
        tree.mark(self.db, '旧结局', 4, branch=False)
        with self.assertRaises(ValueError):
            tree.move(self.db, 1)
        tree.move(self.db, 3)
        self.assertEqual(tree.active(self.db), ('main', 3, 5))
        with self.assertRaises(ConflictError):
            self.db.play(turn(4), branch='main', expected=old, request_id='stale')
        self.assertIsNone(self.db.receipt('stale'))
        replacement = state.switch_control(states[3], 'anna')
        self.assertEqual(tree.append(self.db, replacement, states[3]), 5)
        self.reopen('ro')
        self.assertEqual(tree.active(self.db), ('main', 5, 6))
        self.assertEqual(tree.resolve(self.db, SimpleNamespace(tag='旧结局')), 4)
        self.assertEqual(list(tree.history(self.db, 5, 2)), [(5, replacement), (3, states[3])])
        self.assertEqual(tree.load(self.db, 4), states[4])

    def test_management_checks_previous_identity_and_clock(self):
        after = state.switch_control(self.root, 'anna')
        wrong = deepcopy(self.root)
        wrong['memory']['next'] = '另一条线'
        with self.assertRaisesRegex(ValueError, '前态'):
            tree.append(self.db, after, previous=wrong)
        for bad in (self.root, {**after, 'controlled_id': 'unknown'}, {**after, 'schema_version': 10},
                    {**after, 'tracking': {**after['tracking'], 'turn': 1}}, state.advance(self.root, turn(1))):
            with self.assertRaises(ValueError):
                tree.append(self.db, bad)
        self.assertEqual(tree.active(self.db), ('main', 0, 0))
        self.assertEqual(tree.append(self.db, after, previous=self.root), 1)
        self.assertEqual(tree.load(self.db, 1), after)

    def test_readers_do_not_share_state(self):
        states = self.play(3)
        history = list(tree.history(self.db, 3, -1))
        history[0][1]['characters'].clear()
        self.assertEqual(history[1][1], states[2])
        rows = tree.iter_nodes(self.db)
        next(rows)[3]['characters'].clear()
        self.assertEqual(next(rows)[3], states[1])
        tree.load(self.db, 3)['world'].clear()
        self.assertEqual(tree.load(self.db, 3), states[3])

    def test_rollback_covers_facts_references_preferences_and_receipt(self):
        states = self.play(3)
        before = self.db.info()
        records = self.records()
        with self.assertRaisesRegex(VersionConflict, '分支已存在'), self.db:
            self.db.begin(write=True)
            tree.mark(self.db, '临时', 2, branch=True)
            tree.init_narration_length(self.db, 'medium')
            pos = self.db.info()['branches']['临时']
            self.db.play(turn(4), branch='临时', expected=pos, request_id='trial')
            tree.mark(self.db, '未提交', 4, branch=False)
            self.assertEqual(self.db.receipt('trial')['node'], 4)
            with closing(NativeDB(self.path, 'ro')) as other:
                self.assertEqual(other.info(), before)
                self.assertIsNone(other.receipt('trial'))
            tree.mark(self.db, '临时', 4, branch=True)
        self.assertFalse(self.db.in_transaction)
        self.reopen()
        self.assertEqual(self.records(), records)
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('trial'))
        self.assertEqual([s for _, _, _, s in tree.iter_nodes(self.db)], states)
        self.assertEqual(tree.play(self.db, turn(4)), 4)

    def test_preview_reopen_exact_replay_and_copy_without_receipts(self):
        before = self.db.info()
        records = self.records()
        args = dict(branch='main', expected=before['branches']['main'], request_id='request')
        preview = self.db.play(turn(1), preview=True, **args)
        self.assertFalse(preview['published'])
        self.assertEqual(self.records(), records)
        self.assertEqual(self.db.info(), before)
        self.assertIsNone(self.db.receipt('request'))
        first = self.db.play(turn(1), **args)
        self.assertTrue(first['published'])
        self.assertEqual(first['result'], preview['result'])
        self.reopen()
        committed = self.records()
        with patch('native_simulation.settle', side_effect=AssertionError('duplicate settlement')):
            replay = self.db.play(turn(1), **args)
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay['result'], first['result'])
        with self.assertRaises(ConflictError):
            self.db.play(turn(2), **args)
        self.assertEqual(self.records(), committed)
        self.assertEqual(tree.active(self.db), ('main', 1, 1))
        with closing(temporary()) as dest, dest:
            tree.schema(dest)
            tree.export(self.db, dest, 1)
            self.assertIsNone(dest.receipt('request'))
            self.assertEqual(tree.load(dest, 1), tree.load(self.db, 1))

    def test_close_rolls_back_and_read_transactions_cannot_upgrade(self):
        before = self.db.info()
        self.db.begin(write=True)
        tree.mark(self.db, 'discard', 0, branch=True)
        self.reopen()
        self.assertEqual(self.db.info(), before)
        with self.db:
            self.db.begin()
            with self.assertRaises(ValueError):
                tree.mark(self.db, 'discard', 0, branch=True)
            self.assertEqual(self.db.info(), before)
        self.reopen('ro')
        with self.assertRaises(ValueError):
            self.db.begin(write=True)
        with self.assertRaises(ValueError):
            tree.schema(self.db)
        self.assertEqual(self.db.info(), before)

    def test_damaged_ancestor_does_not_require_replay_but_blocks_history_and_export(self):
        states = self.play(3)
        self.db.close()
        with closing(sqlite3.connect(self.path)) as raw, raw:
            self.assertEqual(raw.execute('UPDATE records SET v=? WHERE k=?', (b'broken', b'N' + (2).to_bytes(8))).rowcount, 1)
        self.reopen('ro')
        self.assertEqual(list(tree.history(self.db, 3, 1)), [(3, states[3])])
        with self.assertRaises(ValueError):
            list(tree.history(self.db, 3, 2))
        with self.assertRaises(ValueError):
            tree.summary(self.db, 2)
        with closing(temporary()) as dest, dest:
            tree.schema(dest)
            with self.assertRaises(ValueError):
                tree.export(self.db, dest, 3)
            # Even the already visited descendant must be rolled back inside this transaction.
            tree.export(self.db, dest, 1)
            self.assertEqual(list(tree.nodes(dest)), [(0, None, 0), (1, 0, 1)])

    def test_missing_catalog_or_node_is_never_reconstructed(self):
        self.db.close()
        original = self.path.read_bytes()
        for key in (b'C', b'N' + bytes(8)):
            with self.subTest(key=key):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as raw, raw:
                    self.assertEqual(raw.execute('DELETE FROM records WHERE k=?', (key,)).rowcount, 1)
                damaged = self.path.read_bytes()
                with closing(NativeDB(self.path, 'rw')) as db:
                    for read in (tree.load, tree.summary, tree.reader, tree.window):
                        with self.assertRaises(ValueError):
                            read(db, 0)
                    with self.assertRaises(ValueError):
                        tree.play(db, turn(1))
                self.assertEqual(self.path.read_bytes(), damaged)
