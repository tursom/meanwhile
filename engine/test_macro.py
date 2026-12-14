import unittest
from decimal import localcontext
from itertools import permutations
from unittest.mock import patch

from macro import MacroFieldEngine
from overlay import Overlay


STRESS = {'type': 'Decimal', 'merge': 'accumulate', 'min': -1, 'max': 2,
          'affected_tags': ['coffee_consumer']}
CHAIN = ('world', 'city', 'scene:cafe')


def interval(field_id='foo', value=0.2, scope='world', start=0, end=None, key='stress'):
    return {'field_id': field_id, 'scope_node_id': scope, 'key': key, 'value': value,
            'valid_from': start, 'valid_to': end}


class MacroFieldTest(unittest.TestCase):
    def setUp(self):
        self.engine = MacroFieldEngine()
        self.overlay = Overlay(None)
        self.engine.declare(self.overlay, 'stress', STRESS)

    def evaluate(self, at=0, chain=CHAIN, tags=('coffee_consumer',), sensitivity=None):
        return self.engine.evaluate_entity_context(self.overlay, chain, tags, at, sensitivity)

    def test_tag_and_time_filters(self):
        self.engine.declare(self.overlay, 'news', {'type': 'Text', 'merge': 'override',
                                                  'affected_tags': ['staff', 'guest']})
        self.engine.add(self.overlay, interval(start=5, end=10))
        self.engine.add(self.overlay, interval('event', 'sale', 'city', key='news'))
        self.assertEqual(self.evaluate(4), {})
        self.assertEqual(self.evaluate(5), {'stress': 0.2})
        self.assertEqual(self.evaluate(9, tags={'guest', 'coffee_consumer'}), {'news': 'sale', 'stress': 0.2})
        self.assertEqual(self.evaluate(9, tags=[]), {})
        self.assertEqual(self.evaluate(10), {})
        self.assertEqual(self.evaluate(10**30, tags=['staff']), {'news': 'sale'})

    def test_nearest_override_then_fallback(self):
        self.engine.declare(self.overlay, 'open', {'type': 'Boolean', 'merge': 'override'})
        for record in (interval('local', False, 'scene:cafe', 3, 5, 'open'),
                       interval('city', True, 'city', 2, 8, 'open'),
                       interval('global', False, key='open'), interval('other', True, 'city2', key='open')):
            self.engine.add(self.overlay, record)
        for at, expected in [(0, False), (2, True), (3, False), (5, True), (8, False)]:
            self.assertIs(self.evaluate(at, tags=[])['open'], expected)
        self.assertEqual(self.evaluate(3, chain=['world', 'city']), {'open': True})

    def test_override_conflicts_checked_at_add_even_in_child(self):
        self.engine.declare(self.overlay, 'weather', {'type': 'Enum', 'merge': 'override',
                                                     'values': ['rain', 'sun']})
        self.engine.add(self.overlay, interval('a', 'rain', start=5, end=10, key='weather'))
        child = self.overlay.fork_child()
        for start, end in [(4, 6), (5, 10), (6, 8), (9, None), (0, None)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                self.engine.add(child, interval('b', 'rain', start=start, end=end, key='weather'))
        self.assertEqual(child.edits(), {})
        self.engine.add(child, interval('b', 'sun', end=5, key='weather'))
        self.engine.add(child, interval('c', 'sun', start=10, key='weather'))
        with self.assertRaises(ValueError):
            self.engine.add(child, interval('d', 'rain', start=12, key='weather'))
        child.merge_into_parent()
        self.assertEqual([self.evaluate(t)['weather'] for t in (4, 5, 10)], ['sun', 'rain', 'sun'])

    def test_sibling_overrides_cannot_silently_break_ties_by_id(self):
        self.engine.declare(self.overlay, 'open', {'type': 'Boolean', 'merge': 'override'})
        left, right = self.overlay.fork_child(), self.overlay.fork_child()
        self.engine.add(left, interval('a', True, end=5, key='open'))
        self.engine.add(right, interval('b', False, start=4, key='open'))
        left.merge_into_parent()
        right.merge_into_parent()
        self.assertEqual(self.evaluate(3), {'open': True})
        with self.assertRaisesRegex(ValueError, 'Overlapping macro overrides'):
            self.evaluate(4)
        self.assertEqual(self.evaluate(5), {'open': False})

    def test_accumulate_scale_then_clamp_once(self):
        for record in (interval('a', 2), interval('b', 2, 'city'), interval('c', -1, 'scene:cafe'),
                       interval('d', -1, 'city', start=1), interval('e', -1, 'city', start=1)):
            self.engine.add(self.overlay, record)
        self.assertEqual(self.evaluate(), {'stress': 2.0})
        self.assertEqual(self.evaluate(sensitivity={'stress': 0.5}), {'stress': 1.5})
        self.assertEqual(self.evaluate(1), {'stress': 1.0})
        self.assertEqual(self.evaluate(1, sensitivity={'stress': 0}), {'stress': 0.0})
        self.engine.add(self.overlay, interval('f', -3, start=2))
        self.assertEqual(self.evaluate(2), {'stress': -1.0})

    def test_exact_decimal_independent_of_index_order_and_precision(self):
        with localcontext() as ctx:
            ctx.prec = 2
            for values in permutations((1e30, 0.1, 0.2, -1e30)):
                child = self.overlay.fork_child()
                for i, value in enumerate(values):
                    self.engine.add(child, interval(str(i), value))
                result = self.engine.evaluate_entity_context(child, CHAIN, ['coffee_consumer'], 0,
                                                             {'stress': 1.25})
                self.assertEqual(result, {'stress': 0.375})
                self.assertIs(type(result['stress']), float)
        self.assertEqual(self.evaluate(), {})

    def test_numeric_override_and_per_key_sensitivity(self):
        self.engine.declare(self.overlay, 'heat', {'type': 'Integer', 'merge': 'override', 'max': 10})
        self.engine.add(self.overlay, interval('world', 9, key='heat'))
        self.engine.add(self.overlay, interval('city', 3, 'city', key='heat'))
        self.engine.add(self.overlay, interval())
        result = self.evaluate(sensitivity={'heat': 4})
        self.assertEqual(result, {'heat': 10, 'stress': 0.2})
        self.assertIs(type(result['heat']), int)
        self.assertEqual(self.evaluate(sensitivity={'heat': 0.5})['heat'], 2)

    def test_invalid_declarations(self):
        for spec in (None, {}, {'type': 'Decimal'}, {**STRESS, 'extra': 1}, {**STRESS, 'type': 'Unknown'},
                     {**STRESS, 'merge': 'last'}, {**STRESS, 'min': 3}, {**STRESS, 'max': True},
                     {**STRESS, 'min': float('nan')}, {**STRESS, 'max': float('inf')},
                     {**STRESS, 'type': 'Integer', 'max': 1.5}, {'type': 'Boolean', 'merge': 'accumulate'},
                     {'type': 'Text', 'merge': 'override', 'min': 1}, {'type': 'Enum', 'merge': 'override'},
                     {'type': 'Enum', 'merge': 'override', 'values': ['a', 'a']},
                     {**STRESS, 'affected_tags': 'staff'}, {**STRESS, 'affected_tags': ['x', 'x']},
                     {**STRESS, 'affected_tags': ['']}):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.engine.declare(self.overlay, 'bad', spec)
            self.assertIsNone(self.overlay.get('macro/spec/bad'))
        for key in ('stress', '', 'x/y', True, None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.engine.declare(self.overlay, key, STRESS)

    def test_invalid_intervals_do_not_change_overlay(self):
        self.engine.add(self.overlay, interval('exists'))
        before = self.overlay.edits()
        for changes in ({'extra': 1}, {'field_id': 'exists', 'scope_node_id': 'city'}, {'scope_node_id': ''},
                        {'key': 'unknown'}, {'field_id': 'x/y'}, {'valid_from': True}, {'valid_from': -1},
                        {'valid_from': 3, 'valid_to': 2}, {'valid_to': 0}, {'valid_to': False}, {'valid_to': 1.5},
                        {'value': True}, {'value': '0.2'}, {'value': float('inf')}, {'value': float('nan')}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.engine.add(self.overlay, {**interval(), **changes})
        for key in interval():
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.engine.add(self.overlay, {k: v for k, v in interval().items() if k != key})
        self.assertEqual(self.overlay.edits(), before)

    def test_strict_override_values(self):
        for kind, extra, bad in [('Integer', {'min': 0}, [-1, 1.0, False]), ('Decimal', {'max': 2}, [3]),
                                 ('Boolean', {}, [1, 'false']), ('Text', {}, [' ', None]),
                                 ('Enum', {'values': ['rain']}, ['sun', 1])]:
            self.engine.declare(self.overlay, kind, {'type': kind, 'merge': 'override', **extra})
            for value in bad:
                with self.subTest(kind=kind, value=value), self.assertRaises(ValueError):
                    self.engine.add(self.overlay, interval(key=kind, value=value))

    def test_invalid_queries_even_without_matching_intervals(self):
        self.engine.declare(self.overlay, 'open', {'type': 'Boolean', 'merge': 'override'})
        for query in ({'at': True}, {'at': -1}, {'at': 1.5}, {'chain': 'world'}, {'chain': []},
                      {'chain': ['world', 'world']}, {'chain': ['world/']}, {'tags': 'staff'}, {'tags': [1]},
                      {'sensitivity': 2}, {'sensitivity': {'unknown': 1}}, {'sensitivity': {'open': 1}}):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.evaluate(**query)
        for value in (True, None, '1', -1, float('nan'), float('inf')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.evaluate(sensitivity={'stress': value})

    def test_local_read_only_index_and_branch_isolation(self):
        child = self.overlay.fork_child()
        record = interval()
        self.engine.add(child, record)
        record['value'] = 100
        self.assertEqual(child.get('@macro/world/stress/foo'), (0, None))
        self.assertEqual(child.get('macro/field/foo')['value'], 0.2)
        self.assertEqual(self.evaluate(), {})
        child.merge_into_parent()
        self.engine.add(self.overlay, interval('future', start=1))
        self.engine.add(self.overlay, interval('far', scope='elsewhere'))
        before = self.overlay.edits()
        with patch.object(self.overlay, 'scan_prefix', wraps=self.overlay.scan_prefix) as scan, \
             patch.object(self.overlay, 'get', wraps=self.overlay.get) as get:
            result = MacroFieldEngine().evaluate_entity_context(self.overlay, ['world'], ['coffee_consumer'], 0)
            self.assertEqual(result, {'stress': 0.2})
            scan.assert_called_once_with('@macro/world/')
            self.assertEqual([c.args[0] for c in get.call_args_list], ['macro/spec/stress', 'macro/field/foo'])
        result.clear()
        self.assertEqual(self.overlay.edits(), before)
        self.assertEqual(self.evaluate(), {'stress': 0.2})


if __name__ == '__main__':
    unittest.main()
