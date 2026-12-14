"""Constraint admission and append-only termination on in-memory overlays."""
import unittest

from constraints import ConstraintEngine, ConstraintViolation, TimeSpan
from overlay import Overlay


def fact(**changes):
    return {'type': 'constraint', 'target_id': 'scene:shop', 'kind': 'HARD',
            'granularity': 'point', 'valid_from': 10, 'predicate': 'open',
            'op': 'eq', 'value': True, **changes}


class SpanTest(unittest.TestCase):
    def test_half_open_minutes(self):
        span = TimeSpan(0, 10)
        self.assertTrue(span.contains(0))
        self.assertFalse(span.contains(10))
        self.assertTrue(span.overlaps(TimeSpan.point(9)))
        self.assertFalse(TimeSpan(10).overlaps(span))
        self.assertTrue(TimeSpan(10).overlaps(TimeSpan.point(10**30)))
        self.assertTrue(TimeSpan(0).overlaps(TimeSpan(1)))

    def test_invalid_spans(self):
        for args in [(-1,), (False,), (1.0,), (0, True), (1, 1), (2, 1), (0, '1')]:
            with self.subTest(args=args), self.assertRaises(ConstraintViolation):
                TimeSpan(*args)


class ConstraintTest(unittest.TestCase):
    def setUp(self):
        self.overlay = Overlay(None)
        self.engine = ConstraintEngine()

    def add(self, cid='c1', **changes):
        return self.engine.add(self.overlay, fact(**changes), cid, 'event:1', 100, 5)

    def history(self, target='scene:shop'):
        return self.engine.resolve_effective_constraints(self.overlay, target)

    def validate(self, *records):
        self.engine.validate_retroactive_admission(self.overlay, list(records))

    def test_point_defaults_frozen_input_detached_output(self):
        spec = fact()
        del spec['valid_from']
        self.overlay.put('spec', spec)
        added = self.engine.add(self.overlay, self.overlay.get('spec'), 'c1', 'e1', 200, 0)
        expected = fact(valid_from=0, valid_to=1, constraint_id='c1', source_event_id='e1', recorded_at=200)
        self.assertEqual(added, expected)
        added['value'] = False
        self.history()[0]['valid_from'] = 999
        self.assertEqual(self.history(), [expected])
        self.assertNotIn('valid_from', self.overlay.get('spec'))

    def test_target_local_sorted_history_and_global_ids(self):
        self.add('b')
        self.add('a')
        self.add('z', valid_from=0)
        self.add('other', target_id='scene:shop2', value=False)
        self.assertEqual([r['constraint_id'] for r in self.history()], ['z', 'a', 'b'])
        with self.assertRaises(ConstraintViolation):
            self.add('b', target_id='scene:elsewhere')
        self.assertEqual(self.history('scene:elsewhere'), [])

    def test_interval_retroactive_containment_and_edges(self):
        self.add(granularity='interval', valid_to=20, value=False)
        self.validate(fact(valid_from=9), fact(valid_from=20))
        for start, end in [(0, 30), (9, 11), (10, 20), (11, 12), (19, 21)]:
            with self.subTest(start=start), self.assertRaises(ConstraintViolation):
                self.add('bad', granularity='interval', valid_from=start, valid_to=end)
        self.assertIsNone(self.overlay.get('constraints/bad'))
        self.assertEqual(len(self.history()), 1)

    def test_long_term_close_preserves_past_and_is_branch_local(self):
        self.add(granularity='long_term', predicate='closed')
        raw = self.overlay.get('constraints/c1')
        purchase = fact(predicate='purchase', valid_from=10**20)
        child = self.overlay.fork_child()
        self.engine.close(child, 'c1', 15, 'e2')
        self.engine.validate_retroactive_admission(child, [purchase])
        with self.assertRaises(ConstraintViolation):
            self.validate(purchase)
        child.merge_into_parent()
        self.assertEqual(self.history()[0]['valid_to'], 15)
        self.assertEqual(self.overlay.get('constraints/c1'), raw)
        self.assertIsNone(raw['valid_to'])
        self.validate(fact(valid_from=15))
        with self.assertRaises(ConstraintViolation):
            self.validate(fact(valid_from=14))

    def test_close_exact_replay_and_conflicting_markers(self):
        self.add(granularity='persistent')
        close = self.engine.close
        marker = close(self.overlay, 'c1', 20, 'e2')
        child = self.overlay.fork_child()
        self.assertEqual(close(child, 'c1', 20, 'e2'), marker)
        self.assertEqual(child.edits(), {})
        for t, event in [(19, 'e2'), (20, 'e3'), (21, 'e3')]:
            with self.subTest(t=t), self.assertRaises(ConstraintViolation):
                close(self.overlay, 'c1', t, event)
        self.assertEqual(self.history()[0]['valid_to'], 20)

    def test_event_projection_closes_first_and_rolls_back_conflicts(self):
        from causality import EventProjector

        projector = EventProjector()
        closure = fact(granularity='persistent', predicate='closed')
        projector.project(self.overlay, {'event_id': 'shut', 'valid_time': 10, 'event_type': 'shop',
                                         'projections_spec': [closure]}, 1)
        purchase = fact(predicate='purchase')
        del purchase['valid_from']
        close = {'type': 'close_persistent', 'target_constraint_id': 'shut:c:0'}
        event = {'event_id': 'sale', 'valid_time': 15, 'event_type': 'shop',
                 'projections_spec': [purchase, close]}
        before = self.overlay.edits()
        with self.assertRaises(ConstraintViolation):
            projector.project(self.overlay, {**event, 'projections_spec': [purchase, close, closure]}, 2)
        self.assertEqual(self.overlay.edits(), before)
        projector.project(self.overlay, event, 2)
        self.assertEqual([(r['constraint_id'], r['valid_from'], r['valid_to']) for r in self.history()],
                         [('shut:c:0', 10, 15), ('sale:c:0', 15, 16)])

    def test_invalid_close(self):
        self.add(granularity='interval', valid_to=30)
        self.add('point')
        before = self.overlay.edits()
        for cid, end in [('missing', 12), ('c1', 10), ('c1', 9), ('c1', 31),
                         ('c1', True), ('c1', None), ('point', 11)]:
            with self.subTest(cid=cid, end=end), self.assertRaises(ConstraintViolation):
                self.engine.close(self.overlay, cid, end, 'e')
        self.assertEqual(before, self.overlay.edits())

    def test_cross_predicate_batch_both_orders_and_no_writes(self):
        purchase = fact(predicate='purchase')
        for shut in [fact(predicate='is_closed'), fact(predicate='is_open', value=False),
                     fact(kind='NEGATIVE'), fact(op='!='),
                     fact(predicate='business_status', value='closed')]:
            for pair in [(shut, purchase), (purchase, shut)]:
                with self.subTest(pair=pair), self.assertRaises(ConstraintViolation):
                    self.validate(pair[0], fact(target_id='other'), pair[1])
            self.validate(shut, fact(predicate='purchased', kind='NEGATIVE'))
        self.assertEqual(self.overlay.edits(), {})

    def test_soft_observations_do_not_block_or_override(self):
        self.add(kind='SOFT', value=False)
        self.add('hard', predicate='purchase')
        self.add('hint', kind='SOFT', predicate='closed')
        with self.assertRaises(ConstraintViolation):
            self.add('bad', kind='NEGATIVE', predicate='purchased')
        self.assertEqual(len(self.history()), 3)

    def test_reference_equality_denial_and_double_negation(self):
        loc = fact(predicate='location', value='scene:hall')
        denied = dict(loc, kind='NEGATIVE')
        elsewhere = dict(loc, value='scene:park')
        self.validate(denied, elsewhere)
        self.validate(denied, dict(elsewhere, op='ne'))
        self.validate(loc, dict(denied, op='!='))
        for other in (elsewhere, denied, dict(loc, op='ne')):
            with self.subTest(other=other), self.assertRaises(ConstraintViolation):
                self.validate(loc, other)

    def test_reject_malformed_or_executable_specs_even_if_soft(self):
        for changes in [{'type': 'script'}, {'script': 'run()'}, {'predicate': 'open()'},
                        {'predicate': []}, {'kind': 'hard'}, {'op': 'eval'}, {'value': 1},
                        {'value': {'code': 'run()'}}, {'predicate': 'location', 'value': 'run()'},
                        {'predicate': 'business_status', 'value': 'unknown'}, {'target_id': '../x'},
                        {'target_id': ''}, {'valid_from': True}, {'valid_to': 12}, {'valid_to': 11.0},
                        {'granularity': 'persistent', 'valid_to': 30}, {'granularity': 'interval'},
                        {'granularity': 'forever'}, {'recorded_at': 1}]:
            with self.subTest(changes=changes), self.assertRaises(ConstraintViolation):
                self.add(**{'kind': 'SOFT', **changes})
        self.assertEqual(self.overlay.edits(), {})

    def test_invalid_arguments_and_duplicate_batch_id(self):
        for args in [('', 'e', 1, 2), ('c', None, 1, 2), ('c', 'e', -1, 2), ('c', 'e', 3, False)]:
            with self.subTest(args=args), self.assertRaises(ConstraintViolation):
                self.engine.add(self.overlay, fact(), *args)
        same = fact(constraint_id='one')
        for records in [None, {}, [{}], [None], [same, same], [fact(valid_from=None)]]:
            with self.subTest(records=records), self.assertRaises(ConstraintViolation):
                self.engine.validate_retroactive_admission(self.overlay, records)
        self.assertEqual(self.overlay.edits(), {})

    def test_broken_index_or_marker_fails_closed(self):
        self.add(granularity='long_term')
        self.overlay.put('@constraint_closed/c1', {'closed_at': 11})
        with self.assertRaises(ConstraintViolation):
            self.validate(fact(valid_from=12))
        self.overlay.delete('@constraint_closed/c1')
        self.overlay.delete('constraints/c1')
        with self.assertRaises(ConstraintViolation):
            self.history()


if __name__ == '__main__':
    unittest.main()
