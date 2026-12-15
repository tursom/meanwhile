"""Cross-check partial execution against full simulation and exercise read budgets."""
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

import blocks
import scenes
import state
import timeline as tree


def turn(minutes=1, **edits):
    return {'input': '观察', 'narration': '静候', 'minutes': minutes, **edits}


def large_world(count):
    data = state.initial()
    data['scenes']['remote'] = {**data['scenes']['cafe'], 'name': '远方'}
    data['items'].update({f'letter_{i}': {'name': f'旧信 {i}', 'location': {'scene': 'remote', 'relation': 'at'}}
                          for i in range(count)})
    data['graph']['events'] = {f'visit_{i}': {'summary': f'旅行 {i}', 'participants': ['anna']}
                               for i in range(count)}
    return state.normalize(data)


class BlocksTest(unittest.TestCase):
    def start(self, data):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        tree.schema(self.db)
        with self.db:
            tree.start(self.db, data)
        self.expected = data

    def play(self, draft, *, local=True):
        self.expected = state.advance(self.expected, draft)
        with self.db:
            if local:
                with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
                    node = tree.play(self.db, draft)
            else:
                node = tree.play(self.db, draft)
        self.assertEqual(tree.load(self.db, node), self.expected)
        self.assertEqual(tree.summary(self.db, node)['step'], self.expected['step'])
        return node

    def test_read_budgets_and_structural_sharing(self):
        self.start(large_world(1000))
        db = self.db
        reader = tree.reader(db, 0)
        local = reader.window(context=True)
        self.assertNotIn('remote', local['scenes'])
        self.assertNotIn('letter_0', local['items'])
        self.assertFalse(local['graph']['events'])
        self.assertLess(reader.store.reads, 500)
        reads = reader.store.reads
        self.assertEqual([e['summary'] for e in reader.memories('anna', 2)], ['旅行 998', '旅行 999'])
        self.assertLess(reader.store.reads - reads, 100)
        before = db.execute('SELECT count(*) FROM cas_objects').fetchone()[0]
        for _ in range(21):
            tree.play(db, turn())
        self.assertEqual(reader.root, tree.reader(db, 21).root)
        self.assertEqual(db.execute('SELECT count(*) FROM cas_objects').fetchone()[0], before)
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
            self.assertEqual(len(list(tree.summaries(db))), 22)
            self.assertEqual([item[0] for item in tree.recent(db, 21, 2)], [21, 20])
            tree.play(db, turn(changes={'characters': {'anna': {'pose': '坐下'}}}))
        self.assertLess(db.execute('SELECT count(*) FROM cas_objects').fetchone()[0] - before, 80)
        self.assertEqual(tree.load(db, 22)['characters']['anna']['pose'], '坐下')

    def test_same_value_renews_without_other_edits(self):
        self.start(state.initial())
        draft = turn(0, changes={'characters': {'anna': {'intimacy': {'willingness': 'willing'}}}})
        first = self.play(draft)
        renewed = self.play(draft)
        self.assertNotEqual(tree.reader(self.db, first).root, tree.reader(self.db, renewed).root)
        self.play(turn(0))
        self.assertIsNone(self.expected['characters']['anna']['intimacy']['willingness'])
        self.assertEqual(tree.load(self.db, renewed)['characters']['anna']['intimacy']['willingness'], 'willing')

    def test_social_stance_expires_independently_of_relationship(self):
        self.start(state.initial())
        pair = 'anna->tursom'
        draft = turn(0, changes={'relationships': {pair: {'interaction_stance': 'cooperative',
                                                          'address_form': 'nickname', 'closeness': 25}}})
        self.play(draft)
        renewed = self.play(draft)
        self.play(turn(0, changes={'relationships': {pair: {'closeness': {'increase': 2}}}}))
        relation = self.expected['relationships'][pair]
        self.assertIsNone(relation['interaction_stance'])
        self.assertEqual(relation['address_form'], 'nickname')
        self.assertEqual(relation['closeness'], 27)
        self.assertIsNone(relation['attraction'])
        self.assertEqual(tree.load(self.db, renewed)['relationships'][pair]['interaction_stance'], 'cooperative')

    def test_route_items_and_relations(self):
        self.start(state.initial())
        self.play(turn(routes={'anna': ['cafe']}, changes={'characters': {'anna': {'pose': '进店'}}}))
        self.play(turn(4, payments=[{'from': 'anna', 'to': 'tursom', 'amount': 11, 'reason': '零用钱'}]))
        self.play(turn(changes={'characters': {'tursom': {'inventory': []}}}))
        self.play(turn(0, routes={'tursom': ['cafe']}))
        self.play(turn(changes={'relationships': {'anna->tursom': {'affection': {'increase': 2}}}}))
        self.play(turn(routes={'tursom': ['street'], 'anna': ['street']}))
        self.play(turn(changes={'characters': {'tursom': {'inventory': ['suitcase']}}}))
        self.assertEqual(scenes.view(tree.window(self.db, 7), 'anna'), scenes.view(self.expected, 'anna'))

    def test_clock_deadlines_and_branch_isolation(self):
        data = large_world(1)
        data['items']['letter_0']['extensions'] = {'wet': {'type': 'core.Boolean', 'value': True, 'label': '潮湿',
                                                         'remaining_minutes': 8}}
        self.start(state.normalize(data))
        self.play(turn(0, schedule=[
            {'scene': 'remote', 'kind': 'lighting', 'value': '灯亮', 'after': 10},
            {'scene': 'remote', 'kind': 'temperature', 'target': 'letter_0', 'value': '31', 'after': 5}]))
        self.play(turn(3))
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected global read')):
            future = tree.reader(self.db, 2).preview(turn(8))
            self.assertEqual(future['scenes']['remote']['environment']['lighting'], '灯亮')
        self.assertEqual(tree.load(self.db, 2), self.expected)
        self.play(turn(2))
        self.assertEqual(self.expected['items']['letter_0']['temperature'], 31)
        self.play(turn(8))
        self.assertFalse(self.expected['items']['letter_0']['extensions'])
        self.assertEqual(self.expected['scenes']['remote']['environment']['lighting'], '灯亮')
        tree.mark(self.db, '早些时候', 2, branch=True)
        self.expected = tree.load(self.db, 2)
        self.play(turn(1))
        self.assertEqual(len(self.expected['pending']), 2)
        self.assertEqual(self.expected['items']['letter_0']['extensions']['wet']['remaining_minutes'], 4)

    def test_explicit_graph_projection_is_local(self):
        from test_worldgraph import magic
        base = state.initial(story_id='herbalist')
        self.start(state.normalize({**base, 'graph': magic()}))
        self.play(turn(5))
        self.assertEqual(self.expected['graph']['nodes']['gem']['properties']['energy'], 25)
        self.assertEqual(scenes.view(tree.window(self.db, 1), 'keeper'), scenes.view(self.expected, 'keeper'))

    def test_indexed_memories_and_copy(self):
        self.start(large_world(2))
        self.play(turn(graph={'events': {'visit_0': {'summary': '有分歧', 'participants': ['tursom'],
                                                     'perspectives': {'tursom': '看错了'}}}}))
        self.play(turn(graph={'events': {'visit_1': None}}))
        reader = tree.reader(self.db, 2)
        self.assertEqual([r['summary'] for r in reader.memories('anna')], ['旅行 0', '旅行 1'])
        self.assertEqual(reader.memories('tursom')[0]['summary'], '看错了')
        self.assertEqual(len(tree.reader(self.db, 0).memories('anna')), 2)
        with closing(sqlite3.connect(':memory:')) as other:
            tree.schema(other)
            tree.export(self.db, other, 2)
            self.assertEqual(tree.load(other, 2), self.expected)
            self.assertEqual(tree.reader(other, 2).cognition('anna'), reader.cognition('anna'))

    def test_subject_rehearsal_is_explicit_and_branch_local(self):
        self.start(large_world(1))
        self.play(turn(graph={'events': {'visit_0': None}}))
        view = tree.reader(self.db, 1)
        self.assertFalse(list(view.items('@memory/')))
        self.assertFalse(list(view.items('events/')))
        key, original = next(view.items('@scope/actors/anna/'))
        draft = turn(graph={'recall': {'anna': 'visit_0'}})
        before = self.db.total_changes
        view.preview(draft)
        self.assertNotIn('epistemic_source', str(view.cognition('anna')))
        self.assertEqual(before, self.db.total_changes)
        result = tree.reader(self.db, self.play(draft))
        self.assertGreater(result.get(key)['stability'], original['stability'])
        self.assertEqual(view.get(key), original)
        with self.db:
            tree.mark(self.db, 'other', 1, branch=True)
        with self.assertRaises(ValueError), self.db:
            tree.play(self.db, turn(graph={'recall': {'tursom': 'visit_0'}}))
        self.assertEqual(tree.active(self.db)[1], 1)
        repeated = tree.play(self.db, turn(graph={'events': {
            'visit_0': {'summary': '标签复用', 'participants': ['anna']}}}))
        with self.assertRaises(ValueError):
            tree.reader(self.db, repeated).preview(draft)
        self.assertEqual(tree.reader(self.db, repeated).get(key), original)

    def test_expired_account_cannot_be_reconstructed_by_objective_lookup(self):
        self.start(large_world(1))
        view = tree.reader(self.db, 0)
        view.now = 600 * 1440
        self.assertEqual(view.memories('anna'), [])
        self.assertIsNotNone(view.get('events/visit_0'))
        with self.assertRaises(ValueError):
            view.memories('anna/1', 1)

    def test_another_perspective_change_does_not_refresh_experience(self):
        self.start(large_world(1))
        key, original = next(tree.reader(self.db, 0).items('@scope/actors/anna/'))
        node = tree.play(self.db, turn(graph={'events': {'visit_0': {
            'summary': '旅行 0', 'participants': ['anna'], 'witnesses': ['tursom'],
            'perspectives': {'tursom': '只听见脚步声'}}}}))
        view = tree.reader(self.db, node)
        self.assertEqual(original, view.get(key))
        self.assertEqual(view.memories('tursom')[0]['summary'], '只听见脚步声')

    def test_reject_unpartitioned_entry_without_writes(self):
        data = state.initial()
        self.start(data)
        self.db.execute('UPDATE nodes SET snapshot=? WHERE id=0', (json.dumps(data),))
        self.db.commit()
        before = self.db.total_changes
        for read in (tree.reader, tree.load, tree.window):
            with self.subTest(read=read), self.assertRaises(ValueError):
                read(self.db, 0)
        with self.assertRaises(ValueError):
            tree.play(self.db, turn())
        with self.assertRaises(ValueError):
            tree.append(self.db, state.advance(data, turn()))
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.db.execute('SELECT snapshot FROM nodes WHERE id=0').fetchone()[0], json.dumps(data))

    def test_rejected_turn(self):
        self.start(state.initial())
        self.play(turn())
        self.assertIsInstance(tree.reader(self.db, 1), blocks.View)
        with self.assertRaises(ValueError), self.db:
            tree.play(self.db, turn(changes={'characters': {'anna': {'inventory': ['suitcase']}}}))
        self.assertEqual(tree.active(self.db)[1], 1)
        self.assertEqual(tree.load(self.db, 1), self.expected)

    def test_shared_item_reference_not_duplicated(self):
        self.start(large_world(1))
        with self.assertRaises(ValueError), self.db:
            tree.play(self.db, turn(changes={'characters': {'anna': {'inventory': ['letter_0']}}}))
        self.assertEqual(tree.load(self.db, 0), self.expected)


if __name__ == '__main__':
    unittest.main()
