"""Build-time checks for the standalone operation catalog."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import generate_story_operations as gen


class StoryOperations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ops = {op['alias']: op for op in gen.load()}

    def test_generated_table_is_current(self):
        self.assertTrue({'give', 'prepare'} <= self.ops.keys())
        self.assertEqual(gen.generate(), gen.TARGET.read_bytes())

    def test_closed_schema(self):
        for extra in [dict(version=True), dict(version=2), dict(summary=' '), dict(args=[]),
                      dict(produces=None), dict(alias='patch'), dict(alias='--help'), dict(protocol='x'),
                      dict(type='other.Give')]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                gen.validate(dict(self.ops['give'], **extra))
        for extra in [dict(help=''), dict(help='a\nb'), dict(hidden=True), dict(source=['inventory'])]:
            op = deepcopy(self.ops['give'])
            op['args']['item'].update(extra)
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                gen.validate(op)

    def test_duplicate_keys_and_names(self):
        source = (gen.SOURCE / 'give.yaml').read_text(encoding='utf-8')
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'give.yaml'
            for raw in [source + '\nalias: give', source.replace('source: inventory', 'source: bad, source: inventory'),
                        source + '\n---\n' + source, source.replace('alias: give', 'alias: other')]:
                path.write_text(raw, encoding='utf-8')
                with self.assertRaises(ValueError):
                    gen.generate(path.parent)
            path.write_text(source, encoding='utf-8')
            path.with_name('other.yaml').write_text(source, encoding='utf-8')
            with self.assertRaises(ValueError):
                gen.generate(path.parent)
            path.with_name('other.yaml').write_text(source.replace('alias: give', 'alias: other'), encoding='utf-8')
            with self.assertRaises(ValueError):
                gen.generate(path.parent)

    def test_closed_bindings(self):
        for value in ['$arg.unknown', '$arg.to', '$controlled_actor', ['item'], {'eval': 'item'}, 1]:
            op = deepcopy(self.ops['give'])
            op['bindings']['roles.item'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                gen.validate(op)

    def test_only_scoped_sources_and_writable_paths(self):
        for source, target in [('recipients', 'roles.item'), ('inventories', 'roles.item'),
                               ('inventory', 'roles.actor'), ('inventory', 'id'), ('inventory', 'roles.recipient'),
                               ('new:item', 'params.product')]:
            op = deepcopy(self.ops['give'])
            op['args']['item']['source'] = source
            op['bindings'][target] = op['bindings'].pop('roles.item')
            with self.subTest(source=source, target=target), self.assertRaises(ValueError):
                gen.validate(op)

    def test_every_target_bound_once(self):
        for extra in [dict(produces={}), dict(produces={'item': 'character', 'product': 'item'}),
                      dict(produces={'other': 'item', 'product': 'item'}),
                      dict(args={})]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                gen.validate(dict(self.ops['prepare'], **extra))
        op = deepcopy(self.ops['give'])
        op['args']['second'] = op['args']['item']
        with self.assertRaises(ValueError):
            gen.validate(op)


if __name__ == '__main__':
    unittest.main()
