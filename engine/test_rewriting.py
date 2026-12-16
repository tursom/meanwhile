import json
from pathlib import Path
import unittest
from unittest.mock import patch

import setting
from test_solo import install_eye_rewrites
import state
from native_db import temporary
import timeline as tree
from simulation import SimulationPipeline


def pay(key, amount, payer='anna', receiver='tursom'):
    return {'id': key, 'type': 'economy.Pay',
            'roles': {'actor': 'character:' + payer, 'recipient': 'character:' + receiver},
            'params': {'amount': amount, 'reason': '结算'}}


def turn(*actions, **extra):
    return {'input': '结账', 'narration': '完成。', 'minutes': 1, 'actions': list(actions), **extra}


class ActionQueue(unittest.TestCase):
    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        tree.schema(self.db)
        self.root = state.initial()
        self.root['characters']['anna']['cash'] = 10
        self.root['characters']['tursom']['cash'] = 0
        tree.start(self.db, self.root)

    def test_sequential_payments_preview_and_fork(self):
        request = turn(pay('one', 10), pay('two', 3, 'tursom', 'anna'), payments=[
            {'from': 'anna', 'to': 'external', 'amount': 2, 'reason': '服务费'}])
        self.db.commit()
        before = self.db.info()
        with self.db:
            self.db.begin()
            preview = tree.reader(self.db, 0).preview(request)
        self.assertEqual(self.db.info(), before)
        self.assertEqual(list(tree.nodes(self.db)), [(0, None, 0)])
        node = tree.play(self.db, request)
        result = tree.load(self.db, node)
        self.assertEqual(result['turn']['outcomes'], preview['turn']['outcomes'])
        self.assertEqual([o['id'] for o in result['turn']['outcomes']], ['one', 'two', '@payment/0'])
        self.assertEqual(result['characters']['anna']['cash'], 1)
        self.assertEqual(result['characters']['tursom']['cash'], 7)
        tree.mark(self.db, '另一条线', 0, branch=True)
        new = tree.play(self.db, turn(pay('one', 1)))
        self.assertEqual(tree.load(self.db, new)['characters']['anna']['cash'], 9)
        self.assertEqual(tree.load(self.db, node), result)

    def test_no_partial_execution_or_forged_result(self):
        for request in (turn(pay('one', 7), pay('two', 4)), turn(pay('one', 1), pay('one', 2)),
                        turn(pay('one', True)), turn(pay('one', 1), outcomes=[]),
                        turn({'id': 'x', 'type': 'unknown.Act'}), turn(*[pay('x', 1)] * 33)):
            with self.subTest(request=request), self.assertRaises(ValueError):
                tree.play(self.db, request)
            self.assertEqual(tree.active(self.db)[1], 0)
            self.assertEqual(tree.load(self.db, 0), self.root)

    def test_duplicate_future_schedule_across_frames(self):
        task = {'scene': 'street', 'kind': 'lighting', 'value': '亮', 'after': 20}
        first = tree.play(self.db, turn(schedule=[task]))
        duplicate = turn(schedule=[{**task, 'after': 19}])
        with self.assertRaises(ValueError):
            tree.reader(self.db, first).preview(duplicate)
        with self.assertRaises(ValueError):
            tree.play(self.db, duplicate)
        self.assertEqual(tree.active(self.db)[1], first)

    def test_interruption_drops_endpoint_actions(self):
        def interrupt(window):
            window.end = 0
            window.reason = '需要回应'
        with patch('simulation._Window.run', interrupt):
            result = SimulationPipeline().execute_turn('main', None, self.db, turn=turn(pay('one', 10)))
        self.assertEqual(result['actual_end_time'], 0)
        latest = tree.load(self.db, result['node'])
        self.assertEqual(latest['turn']['outcomes'], [])
        self.assertEqual(latest['characters']['anna']['cash'], 10)


class CompositionLedger(unittest.TestCase):
    def setUp(self):
        examples = Path(__file__).resolve().parents[1] / 'examples'
        install_eye_rewrites(self, examples)
        self.request = json.loads((examples / 'apply-drops.json').read_text())
        self.db = temporary()
        self.addCleanup(self.db.close)
        tree.schema(self.db)
        self.root = state.initial(story_id='eye-rewrites')
        tree.start(self.db, self.root)

    def test_history_quantity_and_projection_are_independent(self):
        self.db.commit()
        before = self.db.info()
        with self.db:
            self.db.begin()
            result = SimulationPipeline().execute_turn('main', None, self.db, turn=self.request, dry_run=True)
        self.assertEqual(self.db.info(), before)
        self.assertEqual(list(tree.nodes(self.db)), [(0, None, 0)])
        self.assertEqual(result['actual_end_time'], 1)
        # The authoring files are not part of settlement once the story has started.
        with patch.object(setting, 'rewrite_library', side_effect=AssertionError('live reload')):
            first = tree.play(self.db, self.request)
            second = tree.play(self.db, turn(minutes=12))
        historical = tree.load(self.db, first)
        current = tree.load(self.db, second)
        applied, = historical['turn']['outcomes']
        self.assertEqual(applied['captured'], {'mount.slot': 'left_eye'})
        self.assertEqual(applied['effects'][0]['ticks'], 2000)
        self.assertEqual(current['turn']['outcomes'][0]['at'], 11)
        self.assertEqual(current['graph']['nodes']['eye_a']['properties']['strain'], 40)
        self.assertEqual(len(current['graph']['events']), 1)
        self.assertEqual(tree.reader(self.db, second).memories('tursom'), [])
        self.assertEqual(len(tree.reader(self.db, second).memories('anna')), 1)
        def balances(data):
            return {e['source']: e['properties']['amount'] for e in data['graph']['edges'].values()
                    if e['target'] == 'node:batch'}
        self.assertEqual(balances(current), {'item:bottle': 98000, 'node:eye_a': 1500, 'node:sink': 500})
        self.assertEqual(balances(historical), {'item:bottle': 98000, 'node:eye_a': 2000})
        tree.mark(self.db, '取消', first, branch=True)
        cancelled = tree.play(self.db, turn(minutes=12, timers={'later': None}))
        self.assertEqual(balances(tree.load(self.db, cancelled)), balances(historical))

    def test_partial_receipt_and_units_across_timeline(self):
        action, = self.request['actions']
        draft = turn({**action, 'type': 'story.ApplyAvailable', 'params': {'drops': 4},
                      'expected_generations': {'eye': 1}})
        node = tree.play(self.db, draft)
        saved = tree.load(self.db, node)
        result, = saved['turn']['outcomes']
        effect, = result['effects']
        self.assertEqual((effect['requested_ticks'], effect['ticks'], effect['amount']), (4000, 3000, '3'))
        self.assertTrue(effect['partial'])
        self.assertEqual(result['generations']['eye'], 1)
        self.assertEqual(result['captured']['mount.slot'], 'left_eye')
        self.assertEqual(saved['graph']['edges']['supply']['properties']['amount'], 97000)

    def test_no_bypass_or_partial_effects(self):
        action, = self.request['actions']
        for draft in [turn({**action, 'params': {'drops': 4}}),
                      turn({**action, 'roles': {}}),
                      turn(action, changes={'characters': {'anna': {'inventory': []}}}),
                      turn({**action, 'roles': {**action['roles'], 'actor': 'character:tursom'}}),
                      turn(action, {**action, 'id': 'again'}),
                      turn(graph={'property_edits': {'edge:supply': {'amount': 3}}}),
                      turn(graph={'edges': {'supply': None}}),
                      turn(action, graph={'property_edits': {'edge:supply': {'amount': 999}}})]:
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                tree.play(self.db, draft)
            self.assertEqual(tree.active(self.db)[1], 0)
            self.assertEqual(tree.load(self.db, 0), self.root)
