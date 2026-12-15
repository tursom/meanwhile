"""Keyframes and deltas in isolated SQLite databases."""

from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

import state
import timeline as tree


def turn(step):
    return {'input': f'动作 {step}', 'narration': f'回应 {step}', 'minutes': 1}


class TimelineTest(unittest.TestCase):
    def test_rendered_context_diff(self):
        before = {'room': {'x': 1, 'y': 2}, 'observers': ['a'], 'items': {'a.b': {'c': None}}}
        after = {'room': {'x': None, 'y': 2}, 'observers': [], 'items': {'a.b': {}}}
        self.assertEqual(tree.context_changes(before, after), {
            'changed': {'room': {'x': None}, 'observers': []}, 'removed': [['items', 'a.b', 'c']]})

    def database(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('PRAGMA foreign_keys=ON')
        tree.schema(db)
        return db

    def setUp(self):
        self.db = self.database()
        self.root = state.initial(seed=1)
        with self.db:
            tree.start(self.db, self.root)

    def raw(self, node):
        return self.db.execute('SELECT snapshot FROM nodes WHERE id=?', (node,)).fetchone()[0]

    def play(self, count):
        states = [self.root]
        with self.db:
            for step in range(1, count + 1):
                after = state.advance(states[-1], turn(step))
                self.assertEqual(tree.append(self.db, after, previous=states[-1]), step)
                states.append(after)
        return states

    def test_schema_and_explicit_branch_revisions(self):
        self.assertEqual(tree.DB_VERSION, 12)
        self.assertEqual(self.db.execute('PRAGMA user_version').fetchone(), (tree.DB_VERSION,))
        self.assertEqual({r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                         {'nodes', 'branches', 'tags', 'active', 'save_identity', 'cas_objects', 'summaries',
                          'branch_revisions', 'turn_receipts'})
        identity, = self.db.execute('SELECT id FROM save_identity').fetchone()
        sql = []
        self.db.set_trace_callback(sql.append)
        self.assertEqual(tree.position(self.db, 'main'), ('main', 0, (identity, 0)))
        tree.play(self.db, turn(1), branch='main')
        self.assertEqual(tree.position(self.db, 'main'), ('main', 1, (identity, 1)))
        self.assertEqual(tree.summary(self.db, 1)['step'], 1)
        self.assertEqual(len(list(tree.summaries(self.db))), 2)
        self.assertNotRegex('\n'.join(sql).lower(), r'sqlite_(master|schema)|create table|pragma table_info')

    def test_export_preserves_length_including_legacy_absence(self):
        legacy_copy = self.database()
        tree.export(self.db, legacy_copy, 0)
        self.assertIsNone(tree.narration_length(legacy_copy))
        tree.init_narration_length(self.db, 'medium')
        fresh_copy = self.database()
        tree.export(self.db, fresh_copy, 0)
        self.assertEqual(tree.narration_length(fresh_copy), 'medium')

    def test_create_auxiliary_tables_preserves_records_and_version(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('PRAGMA user_version=2')
        tree.create_auxiliary_tables(db)
        db.execute("INSERT INTO turn_receipts VALUES ('r','digest','result')")
        tree.create_auxiliary_tables(db)
        self.assertEqual({r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                         {'branch_revisions', 'turn_receipts'})
        self.assertEqual(db.execute('SELECT * FROM turn_receipts').fetchall(), [('r', 'digest', 'result')])
        self.assertEqual(db.execute('PRAGMA user_version').fetchone(), (2,))

    def test_missing_tables_and_summaries_are_not_reconstructed(self):
        self.db.execute('DELETE FROM summaries')
        with self.assertRaisesRegex(ValueError, '摘要'):
            tree.summary(self.db, 0)
        with self.assertRaisesRegex(ValueError, '摘要'):
            list(tree.summaries(self.db))
        self.db.execute('DROP TABLE summaries')
        with self.assertRaises(sqlite3.OperationalError):
            tree.summary(self.db, 0)
        self.db.execute('DROP TABLE save_identity')
        with self.assertRaises(sqlite3.OperationalError):
            tree.position(self.db, 'main')
        self.db.execute('DROP TABLE branch_revisions')
        with self.assertRaises(sqlite3.OperationalError), self.db:
            tree.move(self.db, 0)

    def test_reject_invalid_hot_frames(self):
        hot = json.loads(self.raw(0))
        self.assertEqual(hot['schema_version'], 14)
        for key, value in [('schema_version', 8), ('schema_version', 9), ('schema_version', 10),
                           ('schema_version', 11), ('schema_version', 12), ('schema_version', 13), ('schema_version', 14.0),
                           ('tracking', {**hot['tracking'], 'turn': True}),
                           ('tracking', {**hot['tracking'], 'turn': 1}),
                           ('$blocks', '0' * 64),
                           ('$types', 'bad'), ('$custom', 0), ('$serial', -1), ('$pulse', True),
                           ('step', False), ('characters', {})]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError), self.db:
                self.db.execute('UPDATE nodes SET snapshot=?', (tree._json({**hot, key: value}),))
                tree.reader(self.db, 0)
        for key in ('$blocks', '$types', 'components', 'tracking'):
            with self.subTest(missing=key), self.assertRaises(ValueError), self.db:
                bad = {k: v for k, v in hot.items() if k != key}
                self.db.execute('UPDATE nodes SET snapshot=?', (tree._json(bad),))
                tree.reader(self.db, 0)

    def test_reader_rejects_v10_base_even_with_valid_delta(self):
        old = {**json.loads(self.raw(0)), 'schema_version': 10}
        result = tree._digest({**old, 'step': 1})
        patch = {'step': [1]}
        delta = {tree.MARKER: tree.DELTA, 'parent': 0, 'patch': patch, 'result': result,
                 'sha256': tree._digest([0, patch, result])}
        self.db.execute('UPDATE nodes SET snapshot=?', (tree._json(old),))
        self.db.execute('INSERT INTO nodes VALUES (1,0,1,?)', (tree._json(delta),))
        latest, base = tree._chain(self.db, 1)
        restored = tree._restore(base[3], latest[2], latest[3])
        tree._verify(latest[3], restored)
        self.assertEqual(restored, {**old, 'step': 1})
        with self.assertRaisesRegex(ValueError, '快照版本'):
            tree.reader(self.db, 1)

    def test_interval_and_bounded_reads(self):
        states = self.play(41)
        full = [n for n in range(42) if tree.MARKER not in json.loads(self.raw(n))]
        self.assertEqual(full, [0, 20, 40])
        self.assertLess(len(self.raw(19)), len(self.raw(20)) // 2)
        self.assertEqual(list(tree.history(self.db, 41, 0)), [])
        self.assertEqual(list(tree.history(self.db, 41, 23)), list(enumerate(states))[::-1][:23])
        for node, count in [(19, 20), (20, 1), (39, 20), (41, 2)]:
            with patch.object(tree, '_decode', wraps=tree._decode) as decode:
                self.assertEqual(tree.load(self.db, node), states[node])
                self.assertEqual(decode.call_count, count)
        self.db.execute("UPDATE nodes SET snapshot='{' WHERE id=19")
        self.assertEqual(tree.load(self.db, 39), states[39])
        with self.assertRaises(ValueError):
            tree.load(self.db, 19)

    def test_exact_json_values_and_uninterpreted_keys(self):
        key = '.a/1~\\[]\n\x00雪'
        changes = [
            {'': {key: True}, 'list': [True, {'k': [False]}], 'empty': [1], 'gone': None,
             tree.MARKER: {'patch': None}, 'number': 0, 'object': None},
            {'': {key: 1}, 'list': [1, {'k': [0]}], 'empty': [],
             tree.MARKER: {}, 'number': False, 'object': {'x': []}, 'null': None},
            {'': {key: None}, 'list': {}, 'empty': None, 'number': 0.0, 'object': []},
            {},
        ]
        previous = self.root
        for step, edits in enumerate(changes, 1):
            after = state.advance(previous, turn(step))
            # Recorded changes are arbitrary JSON, not a new turn request.
            after['turn']['changes'] = edits
            before = deepcopy(previous)
            node = tree.append(self.db, after, previous)
            self.assertEqual(previous, before)
            restored = tree.load(self.db, node)
            self.assertEqual(list(restored['turn']['changes']), list(edits))
            self.assertEqual(json.dumps(restored, sort_keys=True), json.dumps(after, sort_keys=True))
            previous = after
        operations = json.loads(self.raw(2))['patch']['turn']['changes']
        self.assertEqual(operations['gone'], [])
        self.assertEqual(operations['null'], [None])
        self.assertEqual(operations['empty'], [[]])

    def test_settled_values_only(self):
        first = state.advance(self.root, {**turn(1), 'changes': {'world': {'extensions': {
            'ticket': {'type': 'core.Boolean', 'label': '票', 'value': True, 'remaining_minutes': 1}}}},
            'payments': [{'from': 'external', 'to': 'anna', 'amount': 10, 'reason': '找零'}]})
        second = state.advance(first, turn(2))
        third = state.switch_control(second, 'anna')
        for snapshot in (first, second, third):
            tree.append(self.db, snapshot)
        with patch.object(state, 'advance', side_effect=AssertionError), \
                patch.object(state, 'tick', side_effect=AssertionError):
            self.assertEqual(tree.load(self.db, 3), third)
            self.assertNotIn('ticket', tree.load(self.db, 2)['world']['extensions'])
            self.assertEqual(tree.load(self.db, 1)['characters']['anna']['cash'],
                             self.root['characters']['anna']['cash'] + 10)

    def test_fork_history_interleaving_and_export(self):
        states = self.play(5)
        with self.db:
            tree.mark(self.db, '标签', 2, branch=False)
            self.assertIn(tree.MARKER, json.loads(self.raw(2)))
            tree.mark(self.db, '支线', 2, branch=True)
            self.assertIn('$blocks', json.loads(self.raw(2)))
            self.assertEqual(tree.load(self.db, 2), states[2])
            side = state.switch_control(states[2], 'anna')
            tree.append(self.db, side, states[2])
            tree.checkout(self.db, 'main')
            main = state.advance(states[5], turn(6))
            tree.append(self.db, main)
            tree.checkout(self.db, '支线')
            last = state.advance(side, turn(4))
            tree.append(self.db, last, side)
        self.assertEqual([s for _, _, _, s in tree.iter_nodes(self.db)], states + [side, main, last])
        expected = [(8, last), (6, side), (2, states[2]), (1, states[1]), (0, self.root)]
        self.assertEqual(list(tree.history(self.db, 8, -1)), expected)
        copy = self.database()
        with copy:
            tree.export(self.db, copy, 8)
        self.assertEqual(tree.active(copy), ('main', 8, 0))
        self.assertEqual(list(copy.execute('SELECT * FROM tags')), [])
        self.assertEqual(list(copy.execute('SELECT * FROM branches')), [('main', 8)])
        self.assertEqual(list(copy.execute('SELECT id,snapshot FROM nodes ORDER BY id DESC')),
                         [(n, self.raw(n)) for n, _ in expected])
        self.db.close()
        self.assertEqual(list(tree.history(copy, 8, -1)), expected)
        tree.append(copy, state.advance(last, turn(5)))
        self.assertEqual(tree.load(copy, 9)['step'], 5)

    def test_undo_then_append_promotes_the_shared_parent(self):
        states = self.play(4)
        with self.db:
            tree.move(self.db, 3)
            replacement = state.switch_control(states[3], 'anna')
            tree.append(self.db, replacement)
        self.assertIn('$blocks', json.loads(self.raw(3)))
        self.assertEqual(tree.load(self.db, 3), states[3])
        self.assertEqual(tree.load(self.db, 4), states[4])
        self.assertEqual(tree.load(self.db, 5), replacement)

    def test_only_hash_complete_result_once_per_load(self):
        states = self.play(19)
        with patch.object(tree, '_digest', wraps=tree._digest) as digest:
            self.assertEqual(tree.load(self.db, 19), states[-1])
        self.assertEqual(sum(isinstance(call.args[0], dict) for call in digest.call_args_list), 1)
        self.assertEqual(digest.call_count, 20)

    def test_full_append_checks_previous(self):
        states = self.play(18)
        after = state.advance(states[-1], turn(19))
        wrong = deepcopy(states[-1])
        wrong['memory']['next'] = '另一条线'
        with self.assertRaises(ValueError):
            tree.append(self.db, after, previous=wrong)
        with self.assertRaises(ValueError):
            tree.append(self.db, states[-1])
        with self.assertRaises(ValueError):
            tree.append(self.db, {**after, 'controlled_id': 'unknown'})
        self.assertEqual(tree.active(self.db), ('main', 18, 18))
        with patch.object(tree, '_decode', wraps=tree._decode) as decode:
            tree.append(self.db, after, previous=states[-1])
        self.assertLessEqual(decode.call_count, tree.INTERVAL)
        self.assertEqual(tree.load(self.db, 19), after)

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

    def test_rollback_promotion_append_and_revision(self):
        states = self.play(3)
        raw = self.raw(2)
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute('BEGIN IMMEDIATE')
            tree.mark(self.db, '临时', 2, branch=True)
            tree.append(self.db, states[3])
            tree.mark(self.db, '临时', 4, branch=True)
        self.assertEqual(tree.active(self.db), ('main', 3, 3))
        self.assertEqual(self.raw(2), raw)
        self.assertEqual(list(self.db.execute('SELECT * FROM branches')), [('main', 3)])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM nodes').fetchone(), (4,))

    def test_reject_corruption_in_ancestors_and_export(self):
        self.play(3)
        data = json.loads(self.raw(2))
        for bad in [None, [], {'step': 2}, {**data, tree.MARKER: 'unknown'}, {**data, 'extra': 0},
                    {**data, 'parent': True}, {**data, 'parent': 0}, {**data, 'sha256': '0' * 64},
                    *({**data, 'patch': p} for p in [None, {}, {'step': [2, 3]}, {'absent': []},
                                                     {'step': {'x': [1]}}, {'step': [True]},
                                                     {**data['patch'], 'memory': {'next': ['篡改']}}])]:
            with self.subTest(bad=bad), self.assertRaises(ValueError), self.db:
                self.db.execute('UPDATE nodes SET snapshot=? WHERE id=2', (json.dumps(bad),))
                tree.load(self.db, 3)
        self.db.execute('UPDATE nodes SET snapshot=? WHERE id=2', ('{"step":2,"step":2}',))
        copy = self.database()
        with self.assertRaises(ValueError), copy:
            tree.export(self.db, copy, 3)
        self.assertEqual(list(copy.execute('SELECT id FROM nodes')), [])
        with self.assertRaises(ValueError):
            list(tree.history(self.db, 3, 1))

    def test_reject_broken_steps_parents_and_missing_frame(self):
        self.play(21)
        for change in ['step=99', 'parent_id=0', 'snapshot=(SELECT snapshot FROM nodes WHERE id=19)']:
            with self.subTest(change=change), self.assertRaises(ValueError), self.db:
                self.db.execute(f'UPDATE nodes SET {change} WHERE id=20')
                tree.load(self.db, 21)
        self.db.execute('PRAGMA foreign_keys=OFF')
        self.db.execute('DELETE FROM nodes WHERE id=1')
        with self.assertRaises(ValueError):
            tree.load(self.db, 3)
