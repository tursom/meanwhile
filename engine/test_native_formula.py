"""Synthetic transform programs only. No resources, snapshots or database."""

from decimal import InvalidOperation, Overflow, ROUND_UP, Underflow, localcontext
import unittest
from unittest.mock import patch

import meanwhile_native
from transform_math import Calculation, Guard, Program


class NativeFormulaTests(unittest.TestCase):
    def calculate(self, expr, **params):
        program = Program([Calculation(name='result', expr=expr)], params)
        captured = {}
        program.run(params, captured)
        return captured['result']

    def test_batch_and_writes_keep_uncaptured_precision(self):
        program = Program([Calculation(name='third', expr='1/3'),
                           Calculation(name='almost', expr='third*3'),
                           Guard(check='almost < 1 and almost > 0'),
                           Calculation(name='delta', expr='1-almost')], set())
        source = 'current+choose(almost==1, 100, 2)'
        program.bind(source)
        program.bind('almost')
        captured = {'edge.key': 7}
        with patch.object(meanwhile_native, 'formula', wraps=meanwhile_native.formula) as native:
            program.run({}, captured)
            self.assertEqual(native.call_count, 1)
            self.assertEqual(program.write(source, 5), 7)
            self.assertEqual(program.write(source, -4), -2)
            self.assertEqual(native.call_count, 3)
        self.assertEqual(list(captured), ['edge.key', 'third', 'almost', 'delta'])
        self.assertEqual(captured, {'edge.key': 7, 'third': '0.' + '3'*24, 'almost': '1',
                                    'delta': '0.' + '0'*39 + '1'})
        with self.assertRaisesRegex(ValueError, '显式舍入'):
            program.write('almost', 0)

    def test_decimal_context_and_transcendentals(self):
        cases = {
            'sqrt(2)*sqrt(2)-2': '0.' + '0'*38 + '1',
            'pi-abs(pi)': '0.' + '0'*39 + '1693993751',
            'sin(pi)': '-0.' + '0'*39 + '344621705725436892089263',
            'cos(pi/2)': '-0.' + '0'*39 + '456334731640367632219227',
            'sin(pi*2)': '0',
            'sin(1000000000000)': '-0.61123870237688949819202',
            'cos(-1000000000000)': '0.791446301852890270053766',
            'ln(1+1/1000000000000000000)': '0.' + '0'*18 + '9999999999999999995',
            'ln(2)': '0.693147180559945309417232',
            'exp(1)': '2.71828182845904523536029',
            'ln(exp(-221))': '-221',
            'round(-5/2)': '-2', 'round(7/2)': '4', 'ceil(-1/2)': '0', 'floor(-1/2)': '-1',
            'min(7,max(1,4))': '4',
        }
        with localcontext(prec=3, rounding=ROUND_UP):
            for source, expected in cases.items():
                with self.subTest(source=source):
                    self.assertEqual(self.calculate(source), expected)
        self.assertEqual(self.calculate('x', x='1234567890123456789012345'), '1234567890123456789012340')
        self.assertEqual(self.calculate('x', x='1234567890123456789012355'), '1234567890123456789012360')
        self.assertEqual(self.calculate('exp(x)-1', x='-8e-41'), '-0.' + '0'*39 + '1')
        self.assertEqual(self.calculate('exp(x)-1', x='5e-40'), '0.' + '0'*38 + '1')
        self.assertEqual(self.calculate('(x+pi)-x', x='1e35'), '3.1416')

    def test_short_circuit_and_traps(self):
        self.assertEqual(self.calculate('choose(not (false and 1/0>1) or ln(-1)>0, 3, sqrt(-1))'), '3')
        for source in ['1/0', '0/0', 'sqrt(-1)', 'ln(-1)', 'exp(224)', 'exp(-222)', 'exp(10000)']:
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, '超界或无定义'):
                self.calculate(source)
        with self.assertRaisesRegex(ValueError, '有限数'):
            self.calculate('ln(0)')
        with self.assertRaisesRegex(ValueError, '角度超出范围'):
            self.calculate('cos(-1000000000001)')
        with self.assertRaisesRegex(ValueError, '前置条件'):
            Program([Guard(check='false'), Calculation(name='bad', expr='1/0')], set()).run({}, {})

    def test_exponent_and_input_boundaries(self):
        self.assertEqual(self.calculate('x', x=' ３.２_０e+１ '), '32')
        self.assertEqual(self.calculate('x', x='-0.00'), '0')
        self.assertEqual(self.calculate('x', x='-NaN1000000000000000000000123'), '-NaN123')
        self.assertEqual(self.calculate('x+0', x='1e96'), '1' + '0'*96)
        self.assertEqual(self.calculate('x+0', x='1e-119'), '0.' + '0'*118 + '1')
        self.assertEqual(self.calculate('(x+0)/x', x='1e-135'), '1')
        self.assertEqual(self.calculate('sqrt(x)', x='1e-200'), '0.' + '0'*99 + '1')
        self.assertEqual(self.calculate('ceil(x)', x='1e-999999999999999999'), '1')
        for value in ['1e-136', '1e97', '1e999999999999999999']:
            with self.assertRaisesRegex(ValueError, '超界或无定义'):
                self.calculate('x+0', x=value)
        for value, signal in [('1e-120', Underflow), ('1e97', Overflow), ('bad', InvalidOperation)]:
            with self.assertRaises(signal):
                self.calculate('x', x=value)
        for value in [True, 1.0, 2**63, -2**63-1, '1'*41]:
            with self.assertRaisesRegex(ValueError, '输入超出范围'):
                self.calculate('x', x=value)

    def test_signed_write_limits(self):
        program = Program([], set())
        for expr in ['current', 'current+1', 'current-1', '1/2', 'round(5/2)']:
            program.bind(expr)
        program.run({}, {})
        for n in [-2**63, 2**63-1]:
            self.assertEqual(program.write('current', n), n)
        self.assertEqual(program.write('round(5/2)', 0), 2)
        for expr, n in [('current+1', 2**63-1), ('current-1', -2**63), ('1/2', 0)]:
            with self.assertRaisesRegex(ValueError, '显式舍入'):
                program.write(expr, n)
