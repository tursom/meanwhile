"""v8 source lowering, verifier compatibility and reference arithmetic."""

from fractions import Fraction
import unittest

from compiler_v8 import canonical, errors as err, verifier
from compiler_v8.expressions import evaluate, parse


RETENTION = 'max(0, base - floor(delta_since(sleep_cycles, last_strengthened) / stability))'
SLOTS = dict(base='f0', stability='f1', last_strengthened='f2', salience='f3',
             sensory_surprise='f4', ready='f5')
METRICS = dict(sleep_cycles='m0', alert_level='m1')
PARAMS = dict(encoding_surprise=80, enabled=True)


class ExpressionTest(unittest.TestCase):
    def parse(self, source, **options):
        tables = dict(slots=SLOTS, metrics=METRICS, params=PARAMS, path='/expr')
        return parse(source, **(tables | options))

    def reject(self, source, code=err.E_INVALID_SCHEMA, **options):
        with self.subTest(source=source), self.assertRaises(err.VerifierError) as cm:
            self.parse(source, **options)
        self.assertEqual((cm.exception.code, cm.exception.path), (code, '/expr'))

    def test_retention(self):
        expr = self.parse(RETENTION)
        elapsed = dict(op='delta_since', axis='m0', anchor='f2')
        ratio = dict(op='div', args=[elapsed, {'field': 'f1'}])
        loss = dict(op='floor', args=[ratio])
        self.assertEqual(expr, dict(op='max', args=[0, dict(op='sub', args=[{'field': 'f0'}, loss])]))
        values = dict(f0=100, f1=16, f2=360)
        self.assertEqual([evaluate(expr, values | {'m0': n}) for n in (855, 856, 1095, 1496, 1960)],
                         [70, 69, 55, 29, 0])

    def test_score_weight_and_parameter(self):
        score = self.parse('clamp(salience + sensory_surprise, 0, 100)')
        trigger = self.parse('sensory_surprise >= $encoding_surprise')
        self.assertEqual(trigger, dict(op='gte', args=[{'field': 'f4'}, 80]))
        self.assertEqual(trigger, self.parse('x >= 80', slots={'x': 'f4'}))
        self.assertIs(evaluate(trigger, {'f4': 79}), False)
        self.assertIs(evaluate(trigger, {'f4': 80}), True)
        self.assertEqual(evaluate(score, dict(f3=20, f4=23)), 43)
        self.assertEqual(evaluate(score, dict(f3=40, f4=80)), 100)
        weight = self.parse('clamp(alert_level,0,100)')
        self.assertEqual(weight, dict(op='clamp', args=[{'metric': 'm1'}, 0, 100]))
        self.assertEqual(evaluate(weight, dict(m1=-2)), 0)

    def test_independent_verifier_types_and_reads(self):
        bp = {name: [] for name in verifier.TABLES}
        bp['initial'] = []
        bp['slots'] = [dict(id=k, kind='Integer', min=int(k == 'f1'), max=1000)
                       for k in SLOTS.values() if k != 'f5'] + [dict(id='f5', kind='Boolean')]
        bp['metrics'] = [dict(id='m0', kind='Counter', initial=0),
                         dict(id='m1', kind='Gauge', min=0, max=100, initial=0)]
        checked = verifier._Blueprint(bp, '/bp', None)
        for source, kind, expected in (
                (RETENTION, int, {'f0', 'f1', 'f2', 'm0'}),
                ('clamp(alert_level,0,100)', int, {'m1'}),
                ('ready and (sensory_surprise >= $encoding_surprise or base != 0)', bool, {'f0', 'f4', 'f5'})):
            reads = set()
            expr = canonical.loads(canonical.canonical_bytes(self.parse(source)))
            self.assertIs(checked._expr(expr, '/expr', reads)[0], kind)
            self.assertEqual(reads, expected)

    def test_exact_arithmetic(self):
        for source, result in [('1 / 3 + 1 / 6', Fraction(1, 2)), ('1 / 3 / 2', Fraction(1, 6)),
                               ('floor(-7 / 3)', -3), ('ceil(-7 / 3)', -2),
                               ('floor(9223372036854775807 / 2)', 4611686018427387903),
                               ('min(1, 2 / 3) * 3', 2), ('10 - 4 - 2 * 3', 0),
                               ('-(3 + 4) * 2', -14), ('1 / clamp(0, 1, 5)', 1)]:
            with self.subTest(source=source):
                value = evaluate(self.parse(source), {})
                self.assertNotIsInstance(value, float)
                self.assertEqual(value, result)

    def test_boolean_precedence(self):
        for source in ('true or false and false', 'not 1 > 0 and false or $enabled',
                       'not 3 < 2 and 3 <= 3', '1 != 2 and 1 / 3 * 3 == 1', 'ready and not False'):
            with self.subTest(source=source):
                self.assertIs(evaluate(self.parse(source), {'f5': True}), True)

    def test_literals(self):
        for value in (False, True, 0, -(2**63), 2**63 - 1):
            self.assertIs(self.parse(value), value)
            self.assertEqual(self.parse(str(value)), value)
        for source in (None, [], {}, 1.5, '1.5', '-0', '01', '0x12', '1e3', 2**63,
                       str(2**63), str(-2**63 - 1), '9' * 2000):
            self.reject(source)
        for bad in ('1 + 2', {'field': 'f0'}, 0.5, 2**63):
            self.reject('$bad', params={'bad': bad})

    def test_closed_grammar(self):
        for source in ('', ' ', '()', '1 +', '1 2', '1 < 2 < 3', 'floor()', 'max(0)', 'ceil(1,2)',
                       'clamp(0,1,2,3)', 'min(1,2,)', 'base[0]', '__import__("os")', 'open(base)',
                       'eval(1)', '1;2', '1 # ignored', '2 ** 8', '5 // 2', '1\x00', '1\ud800'):
            self.reject(source)

    def test_resolution_and_types(self):
        for source in ('missing', '$missing', 'clamp(alert_level,0,100)'):
            self.reject(source, err.E_UNRESOLVED_SYMBOL, metrics={})
        self.reject('base', err.E_AMBIGUOUS_SYMBOL, metrics={'base': 'm0'})
        self.reject('other.base', err.E_CROSS_SCOPE_DIRECT_REF)
        self.reject('base', err.E_CROSS_SCOPE_DIRECT_REF, slots={'base': 's0/f0'})
        for source in ('delta_since(base, sleep_cycles)', 'delta_since(sleep_cycles, 0)',
                       '1 / 0', '1 / -1', '1 / alert_level', 'clamp(base, 5, 4)',
                       'clamp(base, stability, 100)', 'true + 1', 'not 0', 'false or 1', '1 < false'):
            self.reject(source, err.E_TYPE_MISMATCH)

    def test_bounds(self):
        for source in (' ' * 5000, '1+' * 300 + '1', '('*100 + '1' + ')'*100,
                       'not ' * 100 + 'true', '1+' * 30 + '1'):
            self.reject(source, err.E_BUDGET_EXCEEDED)

    def test_bad_snapshot(self):
        for source, values, code in [('base', {}, err.E_UNRESOLVED_SYMBOL),
                                     ('base', {'f0': 0.5}, err.E_TYPE_MISMATCH),
                                     ('1 / stability', {'f1': 0}, err.E_TYPE_MISMATCH),
                                     ('delta_since(sleep_cycles, last_strengthened)',
                                      {'m0': 4, 'f2': 5}, err.E_TYPE_MISMATCH)]:
            with self.subTest(source=source), self.assertRaises(err.VerifierError) as cm:
                evaluate(self.parse(source), values)
            self.assertEqual(cm.exception.code, code)
