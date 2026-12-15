"""Level 0 metric snapshots and events, independent of the command dispatcher."""

from copy import deepcopy
import unittest

from compiler_v8 import canonical
from compiler_v8.expressions import parse
from runtime_v8.metrics import advance, initialize, set_gauge, values
from .test_compilation import compile_fixture, fixture


def _fixture(story, name):
    ir, report = compile_fixture(*fixture(story))
    instance = report['instances'][name]
    return ir['scope_blueprints'][instance['blueprint']], instance['slots']


def _reload(state):
    return canonical.loads(canonical.canonical_bytes(state))


def _trigger(key, old='low', new='high'):
    return {'kind': 'transition', 'metric': key, 'from': old, 'to': new}


def _derived(key, expr, threshold=5):
    names = ('clock', 'load', 'total', 'a', 'b', 'm3')
    ast = parse(expr, slots={'seed': 'seed'}, metrics={k: k for k in names}, params={})
    return dict(id=key, kind='Derived', target='t0', expr_ast=ast,
                states=[[threshold, canonical.MAX_INT, 'high'], [0, threshold - 1, 'low']])


def _plan(*derived, triggers=()):
    return dict(metrics=[dict(id='clock', kind='Counter', initial=0), *derived],
                rules=[{'trigger': t} for t in triggers])


class MetricTest(unittest.TestCase):
    def test_retention_breakpoints_match_single_ticks_and_reload(self):
        bp, slots = _fixture('redstone', 'mick')
        state = initialize(bp)
        self.assertEqual(values(bp, state, {}), {'m0': 0, 'm1': 100})
        base, stability, last = (slots[k] for k in ('base', 'stability', 'last_strengthened'))
        fields = {base: 100, stability: 8, last: 0}
        for tick, expected in [(120, 85), (360, 80)]:
            self.assertEqual(advance(bp, state, fields, 'm0', tick - fields[last]), [])
            self.assertEqual(values(bp, state, fields)['m2'], expected)
            fields.update({last: tick, stability: fields[stability] + 4})
        reference = _reload(state)
        events = advance(bp, state, fields, 'm0', 1095 - 360, budget=1)
        self.assertEqual(events, [dict(trigger=bp['rules'][0]['trigger'], at=856,
                                       values={'m0': 856, 'm1': 100, 'm2': 69})])
        self.assertEqual(values(bp, state, fields)['m2'], 55)
        self.assertEqual(advance(bp, state, fields, 'm0', 0), [])
        events += advance(bp, state, fields, 'm0', 1960 - 1095)
        self.assertEqual([e['at'] for e in events], [856, 1496])
        self.assertEqual(values(bp, state, fields)['m2'], 0)
        steps = [e for _ in range(1960 - 360) for e in advance(bp, reference, fields, 'm0', 1)]
        self.assertEqual((events, state), (steps, reference))

    def test_forward_dependencies_and_partial_inputs(self):
        bp = _plan(_derived('b', 'a + 1'), _derived('a', 'seed + clock'),
                   _derived('c', 'clock + 4'), triggers=[_trigger('b')])
        state = initialize(bp)
        self.assertEqual(advance(bp, state, {}, 'clock', 2), [])
        self.assertEqual(values(bp, state, {}), {'clock': 2, 'c': 6})
        self.assertEqual(advance(bp, state, {'seed': 1}, 'clock', 10**12, budget=1), [
            dict(trigger=_trigger('b'), at=3, values=dict(clock=3, a=4, b=5, c=7))])
        self.assertEqual(values(bp, state, {})['c'], 10**12 + 6)
        self.assertNotIn('b', values(bp, state, {}))

    def test_missing_is_not_an_arithmetic_error_and_vice_versa(self):
        bp, slots = _fixture('redstone', 'mick')
        state = initialize(bp)
        for divisor, anchor in [(0, 0), (1, 1), (True, 0), (1, -1)]:
            fields = {slots['base']: 100, slots['stability']: divisor, slots['last_strengthened']: anchor}
            with self.assertRaises(ValueError):
                values(bp, state, fields)
            with self.assertRaises(ValueError):
                advance(bp, state, fields, 'm0', 100)
            self.assertEqual(state, initialize(bp))
        bp = _plan(_derived('a', 'clock / 2'))
        state = initialize(bp)
        with self.assertRaises(ValueError):  # The endpoints alone would both be integral.
            advance(bp, state, {}, 'clock', 2)
        self.assertEqual(state, initialize(bp))

    def test_piecewise_integral_and_exact_wakeup(self):
        bp, _ = _fixture('reports', 'hq')
        bp['metrics'].append(_derived('a', 'm3', 40))
        bp['rules'].append({'trigger': _trigger('a')})
        state = initialize(bp)
        set_gauge(bp, state, {}, 'm2', 1)
        self.assertEqual(advance(bp, state, {}, 'm0', 10), [])
        for _ in range(2):
            set_gauge(bp, state, {}, 'm2', 3)
            self.assertEqual(values(bp, state, {})['m3'], 10)
        events = advance(bp, state, {}, 'm0', 15, budget=1)
        self.assertEqual(events, [dict(trigger=_trigger('a'), at=20,
                                       values=dict(m0=20, m1=10, m2=3, m3=40, a=40))])
        self.assertEqual(values(bp, state, {})['m3'], 55)

    def test_fractional_carry_across_rate_changes_and_other_axis(self):
        bp = _plan(_derived('a', 'total', 1), triggers=[_trigger('a')])
        bp['metrics'].extend([
            dict(id='other', kind='Counter', initial=12),
            dict(id='load', kind='Gauge', min=2, max=6, initial=3),
            dict(id='total', kind='IntegratedCounter', axis='clock', source='load',
                 weight_ast={'op': 'div', 'args': [1, {'metric': 'load'}]})])
        state = initialize(bp)
        fast = deepcopy(state)
        event = advance(bp, fast, {}, 'clock', 3)
        self.assertEqual(event[0]['at'], 3)
        for _ in range(2):
            self.assertEqual(advance(bp, state, {}, 'clock', 1), [])
            saved = _reload(state)
            self.assertEqual(values(bp, state, {})['total'], 0)
            self.assertEqual(saved, state)
            state = saved
        self.assertEqual(advance(bp, state, {}, 'clock', 1), event)
        self.assertEqual(state, fast)
        for divisor in (3, 2, 6):
            set_gauge(bp, state, {}, 'load', divisor)
            advance(bp, state, {}, 'other', 100)
            advance(bp, state, {}, 'clock', 1)
            state = _reload(state)
        self.assertEqual(values(bp, state, {})['total'], 2)

    def test_nonmonotone_equal_endpoints_and_budget(self):
        bp = _plan(_derived('a', 'min(clock, 12 - clock)'),
                   triggers=[_trigger('a'), _trigger('a', 'high', 'low')])
        state = initialize(bp)
        with self.assertRaisesRegex(ValueError, 'budget'):
            advance(bp, state, {}, 'clock', 12, budget=11)
        self.assertEqual(state, initialize(bp))
        events = advance(bp, state, {}, 'clock', 12, budget=12)
        self.assertEqual([(e['at'], e['values']['a']) for e in events], [(5, 5), (8, 4)])

    def test_intermediate_overflow_without_a_subscription(self):
        bp = _plan(_derived('a', f'min(clock, 4 - clock) * {canonical.MAX_INT}'))
        state = initialize(bp)
        with self.assertRaises(ValueError):
            advance(bp, state, {}, 'clock', 4)
        self.assertEqual(state, initialize(bp))

    def test_monotone_product_and_zero_event_budget(self):
        bp = _plan(_derived('a', 'clock * clock', 10**12), triggers=[_trigger('a')])
        state = initialize(bp)
        self.assertEqual(advance(bp, state, {}, 'clock', 500_000, budget=0), [])
        with self.assertRaisesRegex(ValueError, 'budget'):
            advance(bp, state, {}, 'clock', 500_000, budget=0)
        events = advance(bp, state, {}, 'clock', 500_000, budget=1)
        self.assertEqual([e['at'] for e in events], [1_000_000])

    def test_dedup_rule_order_and_independent_snapshots(self):
        bp = _plan(_derived('a', 'clock'), _derived('b', 'clock * 2', 10),
                   triggers=[_trigger('b'), _trigger('a'), _trigger('b')])
        state = initialize(bp)
        with self.assertRaisesRegex(ValueError, 'budget'):
            advance(bp, state, {}, 'clock', 8, budget=1)
        self.assertEqual(state, initialize(bp))
        events = advance(bp, state, {}, 'clock', 8)
        self.assertEqual([e['trigger'] for e in events], [_trigger('b'), _trigger('a')])
        events[0]['trigger'].clear()
        events[0]['values'].clear()
        self.assertEqual(bp['rules'][0]['trigger'], _trigger('b'))
        self.assertEqual(events[1]['values'], dict(clock=5, a=5, b=10))
        self.assertEqual(values(bp, state, {}), dict(clock=8, a=8, b=16))

    def test_gauge_latch_equality_dedup_and_restore(self):
        bp, _ = _fixture('storage', 'unit')
        bp['rules'].append(deepcopy(bp['rules'][0]))
        trigger = bp['rules'][0]['trigger']
        state = initialize(bp)
        for value, start in [(90, False), (91, True), (75, False), (99, False),
                             (74, False), (75, False), (91, True), (91, False)]:
            events = set_gauge(bp, state, {}, 'm1', value)
            expected = [dict(trigger=trigger, at=value, values=dict(m0=10, m1=value))] if start else []
            self.assertEqual(events, expected)
            state = _reload(state)
        bp['metrics'][1]['initial'] = 99
        self.assertEqual(set_gauge(bp, initialize(bp), {}, 'm1', 95), [])

    def test_distinct_latches_on_the_same_gauge(self):
        bp, _ = _fixture('storage', 'unit')
        high = bp['rules'][0]['trigger']
        low = dict(high, start_above=80, stop_below=60)
        bp['rules'].append({'trigger': low})
        state = initialize(bp)
        for pressure, expected in [(85, [low]), (91, [high]), (70, []), (95, [high]),
                                   (59, []), (95, [high, low])]:
            events = set_gauge(bp, state, {}, 'm1', pressure)
            self.assertEqual([e['trigger'] for e in events], expected)

    def test_gauge_derived_jump_and_atomic_latches(self):
        m = _derived('a', 'load')
        m['states'] = [[8, 10, 'high'], [3, 7, 'mid'], [0, 2, 'low']]
        latch = dict(kind='hysteresis', metric='load', start_above=7, stop_below=5)
        bp = _plan(m, triggers=[latch, _trigger('a', 'low', 'mid'), _trigger('a', 'mid', 'high')])
        bp['metrics'].append(dict(id='load', kind='Gauge', min=0, max=10, initial=0))
        state = initialize(bp)
        with self.assertRaisesRegex(ValueError, 'budget'):
            set_gauge(bp, state, {}, 'load', 9, budget=2)
        self.assertEqual(state, initialize(bp))
        events = set_gauge(bp, state, {}, 'load', 9)
        self.assertEqual(events, [dict(trigger=r['trigger'], at=9, values=dict(clock=0, load=9, a=9))
                                  for r in bp['rules']])

    def test_invalid_writes_and_overflow_are_atomic(self):
        bp, _ = _fixture('reports', 'hq')
        state = initialize(bp)
        for call, key, arg in [(advance, 'm0', -1), (advance, 'm0', True), (advance, 'm2', 1),
                               (advance, 'm3', 1), (advance, 'missing', 0), (set_gauge, 'm0', 1),
                               (set_gauge, 'm2', 101), (set_gauge, 'm2', 0.5), (set_gauge, 'm2', False)]:
            with self.assertRaises(ValueError):
                call(bp, state, {}, key, arg)
            self.assertEqual(state, initialize(bp))
        set_gauge(bp, state, {}, 'm2', 2)
        saved = _reload(state)
        with self.assertRaises(ValueError):
            advance(bp, state, {}, 'm0', canonical.MAX_INT)
        self.assertEqual(saved, state)
