import unittest

from pydantic import TypeAdapter

from contracts import Contracts, default_rules
from type_system.expressions import MAX_DEPTH, MAX_LENGTH, is_optional, parse_type, unwrap_optional


class TypeExpressionTest(unittest.TestCase):
    def test_nested_arguments(self):
        key = 'Map<core.Text,core.Integer>'
        value = 'List<Optional<Map<core.Text, core.Boolean>>>'
        text = f'Map< {key} , {value} >'
        self.assertEqual(parse_type(text), ('Map', (key, value)))
        self.assertIs(parse_type(text), parse_type(text))
        self.assertFalse(is_optional(text))
        self.assertEqual(unwrap_optional(text), text)
        self.assertTrue(is_optional(f'Optional<{text}>'))
        self.assertEqual(unwrap_optional(f'Optional<{text}>'), text)
        self.assertEqual(unwrap_optional('Optional<Optional<core.Text>>'), 'Optional<core.Text>')
        self.assertEqual(parse_type('demo.List'), ('demo.List', ()))

    def test_invalid_expressions(self):
        for text in (None, [], '', 'Text', 'Core.Text', 'core.1', 'a.b.c', 'a.' + 'b' * 80,
                     'core.Text ', 'List< core.Text>', 'Set<core.Text>', 'demo.List<core.Text>',
                     'Optional<>', 'Optional<core.Text', 'Optional<core.TextX!', 'Optional<core.Text>>',
                     'List<core.Text,core.Text>', 'Map<core.Text>', 'Map<,core.Text>', 'Map<core.Text,>',
                     'Map<core.Text,core.Text,core.Text>', 'List<Map<core.Text,Text>>',
                     'Optional<List<core.Text>junk>', 'Map<core.Text,List<core.Text>><core.Integer>'):
            for check in (parse_type, is_optional, unwrap_optional):
                with self.subTest(text=text, check=check.__name__), self.assertRaises(ValueError):
                    check(text)

    def test_limits(self):
        nested = 'List<' * MAX_DEPTH + 'core.Text' + '>' * MAX_DEPTH
        parse_type(nested)
        with self.assertRaises(ValueError):
            parse_type(f'Optional<{nested}>')
        text = 'Map<core.Text,core.Text>'
        padded = text.replace(',', ',' + ' ' * (MAX_LENGTH - len(text)))
        parse_type(padded)
        with self.assertRaises(ValueError):
            parse_type(padded.replace(',', ', '))

    def test_patch_boundaries(self):
        raw = default_rules().catalogue.model_dump(mode='json')
        raw['types']['demo.Locked'] = {'type': 'Integer', 'operations': []}
        raw['types']['demo.Row'] = {'type': 'Struct', 'readonly': ['id'], 'fields': {
            'id': 'core.Text', 'count': 'core.Integer', 'locked': 'Optional<demo.Locked>'}}
        rules = Contracts(raw)
        # 映射值沿用局部修改权限，列表元素仍须提供完整快照。
        edits = TypeAdapter(rules.resolve('Optional<Map<core.Text,Optional<demo.Row>>>', True))
        edits.validate_python({'a': {'count': 1}, 'b': None})
        for bad in ({'id': 'x'}, {'locked': None}, {'count': True}, {'unknown': 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edits.validate_python({'a': bad})
        rows = TypeAdapter(rules.resolve('Map<core.Text,List<demo.Row>>', True))
        rows.validate_python({'a': [{'id': 'x', 'count': 1}]})
        with self.assertRaises(ValueError):
            rows.validate_python({'a': [{'count': 1}]})
        with self.assertRaisesRegex(ValueError, '未定义类型'):
            rules.resolve('List<Optional<demo.Missing>>')
