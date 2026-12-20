"""Check the synthetic guidance catalog against the locked mw action schemas."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools import generate_story_operations as gen
from meanwhile.server.testing_story import story_fixture


class StoryOperations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ops = {op['alias']: op for op in gen.load()}

    def test_shared_catalog_is_current(self):
        table = json.loads((gen.ROOT / 'schema/protocols.json').read_text(encoding='utf-8'))['cli_operations']
        self.assertEqual([op for op in table if 'alias' in op], list(self.ops.values()))

    def test_fixture_operations_are_available(self):
        self.assertTrue({'give', 'prepare'} <= self.ops.keys())
        for name, story, params in [('give', 'herbalist', {'actor', 'item', 'recipient'}),
                                    ('prepare', 'kitchen', {'actor', 'source', 'device', 'ingredient', 'recipe',
                                                            'product', 'revision'})]:
            with self.subTest(name=name), story_fixture() as service:
                revision = service.create_story(story, 19, book=story == 'herbalist')
                detail = service.mw('act', 'std.' + self.ops[name]['type'], '--info')
                self.assertTrue(detail['available'] and detail['perm_ready'])
                self.assertEqual(detail['required_perm'], 'write')
                self.assertEqual({p['name'] for p in detail['params'] if p['required']}, params)
                self.assertEqual(service.heads(), {'main': revision})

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
                    gen.load(path.parent)
            path.write_text(source, encoding='utf-8')
            path.with_name('other.yaml').write_text(source, encoding='utf-8')
            with self.assertRaises(ValueError):
                gen.load(path.parent)
            path.with_name('other.yaml').write_text(source.replace('alias: give', 'alias: other'), encoding='utf-8')
            with self.assertRaises(ValueError):
                gen.load(path.parent)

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
