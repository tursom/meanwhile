from copy import deepcopy
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest

from meanwhile.contracts.prompts import Catalog, PromptError, render


API = Path(__file__).parent / 'fixtures' / 'api'
SLOTS = {'api.check_unit': dict(field=str, before=str, after=str)}


def fixture(name):
    return json.loads((API / name).read_text(encoding='utf-8'))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog.load(API / 'templates', SLOTS)
        self.request = fixture('request.json')
        self.units, self.deployment = self.request['blocks']

    def test_documented_result_and_stats(self):
        expected = fixture('expected.json')
        self.assertEqual(render(self.catalog, self.request), expected)
        result = render(self.catalog, self.request, explain=True)
        trace = result.pop('trace')
        self.assertEqual(result, expected)
        self.assertEqual([r['chars'] for r in trace], [65, 23])
        self.assertEqual(self.request, fixture('request.json'))

    def test_budget_preserves_deployment_warning(self):
        for budget, over in [(49, False), (0, True)]:
            result = render(self.catalog, dict(self.request, budget_chars=budget), explain=True)
            self.assertEqual(result['over_budget'], over)
            self.assertEqual([t['reason'] for t in result['trace']], ['shortened', 'selected'])
            self.assertEqual(result['blocks'][1], fixture('expected.json')['blocks'][1])
            self.assertEqual(sum(t['chars'] for t in result['trace']), 49)

    def test_unlisted_shorter_variant_is_not_used(self):
        self.units['variants'] = ['example']
        result = render(self.catalog, dict(self.request, budget_chars=1))
        self.assertEqual(result['blocks'], fixture('expected.json')['blocks'])
        self.assertTrue(result['over_budget'])

    def test_exact_audience_and_ordered_fallback(self):
        self.units['variants'] = ['absent', 'short', 'example']
        result = render(self.catalog, self.request, explain=True)
        self.assertEqual(result['trace'][0]['reason'], 'fallback')
        self.assertEqual(result['blocks'][0]['variant'], 'short')
        with self.assertRaisesRegex(PromptError, 'missing_template'):
            render(self.catalog, dict(self.request, audience='other'))
        self.units.update(required=False, variants=['absent'])
        result = render(self.catalog, self.request, explain=True)
        self.assertEqual(result['trace'][0], dict(key='units', reason='missing_optional', chars=0))
        self.assertEqual([b['key'] for b in result['blocks']], ['deployment'])

    def test_single_pass_and_private_diagnostics(self):
        secret = r'private\1{{before}}'
        self.units['args']['field'] = secret
        result = render(self.catalog, self.request, explain=True)
        self.assertIn(secret, result['blocks'][0]['text'])
        self.assertNotIn('private', json.dumps(result['trace']))
        self.units['args']['field'] += '\nheader'
        with self.assertRaises(PromptError) as caught:
            render(self.catalog, self.request, explain=True)
        self.assertEqual(caught.exception.path, 'blocks[0].args.field')
        self.assertNotIn('private', str(caught.exception))

    def test_validate_before_selection_even_for_missing_optional(self):
        self.deployment.update(variants=['absent'])
        self.units.update(required=False, variants=['absent'])
        request = dict(self.request, blocks=[self.deployment, self.units], budget_chars=0)
        args = self.units['args']
        for invalid in [{}, dict(args, extra=True), dict(args, field={}), dict(args, field=3)]:
            self.units['args'] = invalid
            with self.assertRaisesRegex(PromptError, 'invalid_arg'):
                render(self.catalog, request)

    def test_slot_limit_is_part_of_the_contract(self):
        limits = {'api.check_unit': {'field': 6}}
        bounded = Catalog.load(API / 'templates', SLOTS, max_chars=limits)
        self.assertNotEqual(bounded.digest, self.catalog.digest)
        self.assertEqual(render(bounded, self.request), fixture('expected.json'))
        self.units.update(required=False, variants=['absent'])
        self.units['args']['field'] = '1234567'
        with self.assertRaisesRegex(PromptError, 'arg_too_long'):
            render(bounded, self.request)
        with self.assertRaisesRegex(PromptError, 'invalid_limit'):
            Catalog.load(API / 'templates', SLOTS, max_chars={'api.check_unit': {'field': -1}})

    def test_closed_request_shape(self):
        for change in [dict(budget_chars=b) for b in (-1, True, None, 0.5)] + [
            dict(audience='Developer'), dict(path='/tmp'), dict(blocks={}),
            dict(blocks=[self.units, self.units]), dict(blocks=[None]),
        ]:
            with self.subTest(change=change), self.assertRaises(PromptError):
                render(self.catalog, dict(self.request, **change))
        for change in [dict(required=1), dict(variants=[]), dict(variants='short'),
                       dict(variants=['short', {}]), dict(id='plain'), dict(key=''), dict(extra=1)]:
            with self.subTest(change=change), self.assertRaises(PromptError):
                render(self.catalog, dict(self.request, blocks=[dict(self.units, **change)]))


HEADER = '''---
id: custom.msg_2
variant: full.2
version: 1
audience: team_2.test
slots: []
---
'''


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'test.md'
        self.block = dict(key='one', id='custom.msg_2', variants=['full.2'], required=True, args={})
        self.request = dict(audience='team_2.test', blocks=[self.block])

    def write(self, text, variant='full.2', slots=''):
        header = HEADER.replace('full.2', variant).replace('[]', f'[{slots}]')
        (self.root / f'{variant}.md').write_text(header + text, encoding='utf-8')

    def test_restricted_headers_and_placeholders(self):
        for old, new in [('---\n', ''), ('version: 1\n', ''), ('version: 1', 'version: 0'),
                         ('version: 1', 'version: 1\nversion: 2'), ('[]', '[]\npriority: true'),
                         ('[]', '[unknown]'), ('[]', '[x, x]'), ('[]', '[x]'), ('[]', '!!seq []'),
                         ('custom.msg_2', 'plain'), ('team_2.test', 'team/2'), ('full.2', 'full..2')]:
            self.path.write_text(HEADER.replace(old, new) + 'text', encoding='utf-8')
            with self.subTest(new=new), self.assertRaises(PromptError):
                Catalog.load(self.root, {'custom.msg_2': {'x': str}})
        for body in ['', '{{x}}', '{{x.y}}', '{{ fn() }}', '{{>file}}', '{{', '}}', '{{{x}}}']:
            self.path.write_text(HEADER + body, encoding='utf-8')
            with self.subTest(body=body), self.assertRaises(PromptError):
                Catalog.load(self.root, {})

    def test_duplicate_key_and_unreadable_catalog(self):
        self.write('first')
        self.path.write_text(HEADER + 'second', encoding='utf-8')
        with self.assertRaisesRegex(PromptError, 'duplicate_template'):
            Catalog.load(self.root, {})
        self.path.write_bytes(b'\xff')
        with self.assertRaisesRegex(PromptError, 'catalog_read'):
            Catalog.load(self.root, {})
        with self.assertRaises(PromptError):
            Catalog.load(self.root / 'missing', {})

    def test_digest_and_immutable_snapshot(self):
        self.write('{{x}} {{x}}', slots='x')
        slots = {'custom.msg_2': {'x': str}}
        catalog = Catalog.load(self.root, slots)
        key = ('custom.msg_2', 'team_2.test', 'full.2')
        template = catalog.templates[key]
        self.assertEqual((template.text, template.version, template.slots), ('{{x}} {{x}}', 1, ('x',)))
        (self.root / 'full.2.md').rename(self.path)
        self.assertEqual(Catalog.load(self.root, slots).digest, catalog.digest)
        slots['custom.msg_2']['x'] = int
        self.assertNotEqual(Catalog.load(self.root, slots).digest, catalog.digest)
        with self.assertRaises(TypeError):
            catalog.templates[key] = template
        self.path.unlink()
        self.block['args'] = {'x': 'ok'}
        self.assertEqual(render(catalog, self.request)['blocks'][0]['text'], 'ok ok')

    def test_scalar_types_and_variant_subset(self):
        self.write('{{n}}/{{b}}/{{f}}', slots='n, b, f')
        self.write('{{n}}', 'brief', 'n')
        spec = dict(n=int, b=bool, f=float)
        catalog = Catalog.load(self.root, {'custom.msg_2': spec})
        args = dict(n=1, b=False, f=1.5)
        self.block.update(args=args, variants=['full.2', 'brief'])
        self.assertEqual(render(catalog, self.request)['blocks'][0]['text'], '1/false/1.5')
        self.request['budget_chars'] = 1
        self.assertEqual(render(catalog, self.request)['blocks'][0]['text'], '1')
        for bad in [dict(n=True), dict(b=0), dict(f=float('inf')), dict(f=float('nan'))]:
            self.block['args'] = dict(args, **bad)
            with self.assertRaises(PromptError):
                render(catalog, self.request)
        with self.assertRaises(PromptError):
            Catalog.load(self.root, {'custom.msg_2': dict(spec, f=object)})

    def test_reverse_shortening_then_reverse_removal(self):
        tiny = '\U00020000'
        for name, text in [('full.2', '1234'), ('bigger', '12345'), ('medium', '123'), ('tiny', tiny)]:
            self.write(text, name)
        catalog = Catalog.load(self.root, {})
        self.block.update(variants=['full.2', 'bigger', 'medium', 'tiny'], required=False)
        self.request['blocks'].append(dict(self.block, key='two'))
        for budget, expected in [(8, ['1234', '1234']), (7, ['1234', '123']), (5, ['1234', tiny]),
                                 (2, [tiny, tiny]), (1, [tiny]), (0, [])]:
            result = render(catalog, dict(self.request, budget_chars=budget), explain=True)
            self.assertEqual([b['text'] for b in result['blocks']], expected)
            self.assertEqual([b['key'] for b in result['blocks']], ['one', 'two'][:len(expected)])
            self.assertEqual(sum(t['chars'] for t in result['trace']), budget)
            self.assertFalse(result['over_budget'])
        self.assertEqual(result['trace'][0]['reason'], 'omitted_budget')

    def test_catalogs_and_calls_are_isolated(self):
        self.write('同室交接，观察不等于在场。')
        self.write('观察不等于在场。', 'brief')
        self.block['variants'].append('brief')
        game = Catalog.load(self.root, {})
        request = dict(self.request, budget_chars=0)
        expected = render(game, request, explain=True)
        self.assertEqual(expected['blocks'][0]['text'], '观察不等于在场。')

        api_request = fixture('request.json')
        api = Catalog.load(API / 'templates', SLOTS)
        before = render(api, api_request, explain=True)
        changed = deepcopy(api_request)
        changed['blocks'][0]['args']['field'] = 'no_cache'
        render(api, changed)
        self.assertEqual(render(api, api_request, explain=True), before)
        with self.assertRaisesRegex(PromptError, 'missing_template'):
            render(Catalog.load(self.root, SLOTS), api_request)
        revised = copytree(API / 'templates', self.root / 'api')
        path = revised / 'check_unit' / 'example.md'
        source = path.read_text(encoding='utf-8').replace('version: 2', 'version: 3')
        path.write_text(source.replace('拿实付', '请拿实付'), encoding='utf-8')
        new_api = Catalog.load(revised, SLOTS)
        self.assertNotEqual(api.digest, new_api.digest)
        self.assertNotEqual(render(new_api, api_request)['blocks'], before['blocks'])
        self.assertEqual(render(api, api_request, explain=True), before)
        self.assertEqual(render(game, request, explain=True), expected)
