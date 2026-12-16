from decimal import localcontext
import unittest

from compiler import expressions
import state
from native_db import temporary
import timeline
import transforms
from transform_math import Calculation, Guard, Program


class MeasurementTests(unittest.TestCase):
    def test_bounded_local_scope(self):
        for source in ['actor.cash', 'next+1', 'current', 'unknown(1)', 'true+1', 'choose(0,1,2)',
                       'sqrt(1,2)', '1+'*30+'1', 'delta_since(a,b)', '2**3']:
            with self.subTest(source=source), self.assertRaises(ValueError):
                Program([Calculation(name='x', expr=source)], {'a', 'b'})
        for name in ['pi', 'current', 'a']:
            with self.assertRaises(ValueError):
                Program([Calculation(name=name, expr='1')], {'a'})
        with self.assertRaises(ValueError):
            expressions.parse('sqrt(9)', slots={}, metrics={}, params={})

    def test_decimal_context_and_short_circuit(self):
        steps = [Calculation(name='n', expr='choose(x==0, sqrt(2), 1/x)'),
                 Guard(check='x==0 or 1/x>0'), Calculation(name='square', expr='n*n')]
        program = Program(steps, {'x'})
        result = {}
        with localcontext() as ctx:
            ctx.prec = 3
            program.run({'x': '0'}, result)
        self.assertEqual(result, {'n': '1.41421356237309504880169', 'square': '2'})
        with self.assertRaises(ValueError):
            program.run({'x': -1}, {})

    def test_invalid_measurement_rejects_whole_turn(self):
        root = state.initial(story_id='automatic-door')
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, root)
        node = timeline.play(db, dict(input='走', narration='车台。', minutes=1,
                                      routes={'passenger': ['hall', 'gallery', 'platform', 'yard']},
                                      changes={'passages': {'sliding': {'door': 'open'}}}))
        valid = dict(id='run', type='world.ClockRun', roles={'actor': 'character:passenger', 'room': 'scene:yard'},
                     params={'distance': '4', 'duration': '3'})
        with self.assertRaisesRegex(ValueError, '前置条件'):
            timeline.play(db, dict(input='试车', narration='试车。', minutes=1, actions=[
                valid, dict(valid, id='again', params={'distance': '4', 'duration': '0'})]))
        self.assertEqual(timeline.active(db), ('main', node, 1))
        self.assertEqual(timeline.load(db, node)['components']['scene:yard']['world.Track']['runs'], 0)

    def test_bad_write_does_not_publish_earlier_effect(self):
        root = state.initial(story_id='automatic-door')
        transform = root['rewrites']['transforms']['world.Expose']
        transform['require'] = []
        action = dict(id='a', type='world.Expose', roles={'actor': 'character:passenger', 'room': 'scene:nursery'},
                      params={'incoming': 0, 'outgoing': 6})
        for source in ['1/2', '1/0', 'sqrt(-1)', 'ln(0)', 'exp(10000)', '9223372036854775807+1']:
            transform['effects'][1]['write']['value'] = {'formula': source}
            with self.subTest(source=source), self.assertRaises(ValueError):
                transforms.execute(root, action)
            self.assertEqual(root['components']['scene:nursery']['world.Tray'], {'cycles': 0, 'stock': 20})
