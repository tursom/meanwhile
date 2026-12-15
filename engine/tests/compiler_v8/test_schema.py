"""Source-only checks: no catalog, lowering or trusted host required."""

from copy import deepcopy
from pathlib import Path
import re
import unittest

import yaml

from compiler_v8 import VerifierError, canonical, errors as err, expander
from compiler_v8.expander import expand
from compiler_v8.schema import load_assembly, load_package


DOC = (Path(__file__).resolve().parents[2] / 'V8_DRAFT.md').read_text(encoding='utf-8')
PACKAGE, ASSEMBLY = re.findall(r'```yaml\n(.*?)```', DOC.split('## 3.')[0], re.S)
HEADER = 'api_version: package.manifest/1\npackage: {id: example.sub, version: 1.0.0}\n'


class SchemaTest(unittest.TestCase):
    def reject(self, source, loader=load_package, *, code=err.E_INVALID_SCHEMA, path=None):
        with self.assertRaises(VerifierError) as cm:
            loader(source)
        self.assertEqual(cm.exception.code, code, str(cm.exception))
        self.assertEqual(cm.exception.diagnostics[0].stage, 'schema')
        if path is not None:
            self.assertEqual(cm.exception.path, path)

    def test_document_examples_preserve_order_and_contents(self):
        for raw, loader in ((PACKAGE, load_package), (ASSEMBLY, load_assembly)):
            expected = yaml.safe_load(raw)
            for source in (raw, raw.encode(), expected):
                parsed = loader(source)
                self.assertIs(type(parsed), dict)
                self.assertEqual(repr(parsed), repr(expected))
                parsed['imports'].clear()
                self.assertTrue(expected['imports'])
        self.assertEqual(list(load_package(HEADER)), ['api_version', 'package'])
        bare = dict(api_version='story.assembly/1', story=dict(id='demo', version='1.0.0'))
        self.assertEqual(load_assembly(bare), bare)

    def test_extensions(self):
        package = load_package(PACKAGE)
        package.update(types=[dict(id=k, kind=k) for k in ('Node', 'Frame', 'Edge', 'AuditTag')],
                       slots=[dict(id=k, kind=k) for k in ('Integer', 'Boolean', 'Selector', 'Managed', 'Text')],
                       contracts=[dict(id='result', level='contextual')], channels=[dict(id='inlet')],
                       prior_slots=dict(belief=['b'], entity_impression=['n', 'r', 'i']),
                       rules=[dict(id='keep_deferred_anchor', trigger=dict(kind='frame', projection='p'),
                                   guard_expr='true', effects=[dict(transform='x'), dict(task='t')],
                                   limits=dict(max_steps=2))])
        package['slots'][0].update(min=-2, max=3)
        package['metrics'].append(dict(id='w', type='IntegratedCounter', axis='a', source='b', weight_expr='b'))
        package['projections'][0].update(eligibility_expr='true', limits=dict(max_hops=1))
        package['arbitrations'][0].update(release_to=25, request=75, remainder='largest')
        package['transforms'].append(dict(id='pack', selector='q', op='Collapse', mode='lossless_pack',
                                          policy=dict(codec='zstd', digest='sha256', digest_field='unpacked_cid'),
                                          limits=dict(max_bytes=64, max_unpacked_bytes=128)))
        package['semantic_tasks'][0].update(projection='p', reducer='x', limits=dict(max_output_tokens=5))
        self.assertEqual(load_package(package), package)

    def test_strict_yaml(self):
        for bad in ('imports: &a [*a]', 'types: &a []\nchannels: *a', '<<: {}', '"<<": {}',
                    'imports: !!seq []', 'imports: !custom []', 'imports: []\n"imports": []',
                    'parameters: {a: {type: Integer, type: Integer}}', '1: []',
                    '---\n{}', 'types: [', 'presets: !!python/object/apply:dict []'):
            with self.subTest(bad=bad):
                self.reject(HEADER + bad)
        for bad in (b'\xff', '\ud800', '', None, [], 4, {1: 'key'}):
            self.reject(bad)

    def test_numbers_before_coercion(self):
        for token in ('-0', '0.0', '-.inf', '.NaN', '1e3', '.1e3', '0x10', '1_000', '010', '+2', '1:10',
                      str(2**63), str(-2**63 - 1), '8' * 5000):
            with self.subTest(token=token[:20]):
                self.reject(HEADER + 'presets: {p: {params: {x: ' + token + '}}}', path='/presets/p/params/x')
        for value in (1.0, float('nan'), float('inf'), 2**63, -2**63 - 1, True):
            self.reject(dict(load_package(HEADER), parameters={'x': dict(type='Integer', default=value)}))
        self.assertEqual(load_package(HEADER + 'presets: {p: {params: {x: "-0", y: off}}}')
                         ['presets']['p']['params'], {'x': '-0', 'y': 'off'})

    def test_forbidden_authority(self):
        for key in ('grant_id', 'CapabilityGrant', 'grants', 'capability_grants', 'issuer'):
            self.reject(dict(load_package(HEADER), **{key: []}), code=err.E_CAPABILITY_UNGRANTED)
        package = load_package(PACKAGE)
        package['presets']['background_npc']['capability_requests'][0]['grant'] = 'fake'
        self.reject(package, code=err.E_CAPABILITY_UNGRANTED)
        story = load_assembly(ASSEMBLY)
        story['entities'][0]['overrides'] = {'grants': True}
        self.reject(story, load_assembly, code=err.E_CAPABILITY_UNGRANTED)

    def test_closed_structure_and_diagnostics(self):
        for bad in ('Bad.path', 'bad..path', 'bad.path.', 'bad-name'):
            self.reject(HEADER.replace('example.sub', bad), path='/package/id')
        self.reject(HEADER.replace('1.0.0', 'latest'), path='/package/version')
        self.reject(HEADER.replace('manifest/1', 'manifest/2'), path='/api_version')
        for bad in ('types: [{id: a.b, kind: Node}]', 'slots: [{id: q, kind: Frame}]',
                    'rules: [{id: r, trigger: tick, effects: [{transform: a, task: b}]}]',
                    'transforms: [{id: t, op: Merge, policy: {script: nope}}]',
                    'prior_slots: {entity_impression: [a, b]}', 'metrics: [{id: c, type: Counter}]',
                    'parameters: {p: {type: Integer, min: 1, max: 0}}'):
            self.reject(HEADER + bad)
        story = load_assembly(ASSEMBLY)
        story['entities'][1]['initial_priors'][0]['id'] = 'external'
        self.reject(story, load_assembly, path='/entities/1/initial_priors/0/id')
        story = load_assembly(ASSEMBLY)
        del story['wiring'][0]['constraints']
        self.reject(story, load_assembly, path='/wiring/0/constraints')
        self.reject(HEADER + 'a/b~c: 1', path='/a~1b~0c')

    def test_source_limits(self):
        cycle = {}
        cycle['a'] = cycle
        for bad in (cycle, HEADER + '#' * canonical.MAX_BYTES, '[' * 60 + ']' * 60,
                    {'x': [True] * canonical.MAX_NODES}):
            self.reject(bad, code=err.E_BUDGET_EXCEEDED)


class ExpandTest(unittest.TestCase):
    def setUp(self):
        self.pkg = load_package(PACKAGE)
        self.base = self.pkg['presets']['background_npc']
        self.derived = self.pkg['presets']['full_agent_npc']

    def reject(self, overrides, name='full_agent_npc', *, code=err.E_INVALID_SCHEMA, path=None):
        with self.assertRaises(VerifierError) as cm:
            expand(self.pkg, name, overrides)
        self.assertEqual(cm.exception.code, code, str(cm.exception))
        self.assertEqual(cm.exception.diagnostics[0].stage, 'expand')
        if path is not None:
            self.assertEqual(cm.exception.path, path)

    def test_flat_detached_and_explicit_defaults(self):
        self.base['attach_projections'] = ['first']
        self.derived['add_projections'] = ['second']
        before = deepcopy(self.pkg)
        explicit = load_assembly(ASSEMBLY)['entities'][1]['overrides']
        result = expand(self.pkg, 'full_agent_npc', explicit)
        self.assertEqual(result, expand(self.pkg, 'full_agent_npc', {}))
        self.assertEqual(result['params'], explicit)
        self.assertEqual(result['attach_tasks'], ['encode_episode', 'reconstruct'])
        self.assertEqual(result['attach_projections'], ['first', 'second'])
        self.assertEqual(result['attach_transforms'], self.base['attach_transforms'] + ['recall_expand'])
        self.assertFalse(any(k == 'extends' or k.startswith('add_') for k in result))
        result['capability_requests'][0].clear()
        result['attach_tasks'].clear()
        result['params'].clear()
        self.assertEqual(self.pkg, before)
        self.assertTrue(explicit)

    def test_precedence_and_validation_of_shadowed_values(self):
        self.base['params'] = {'capture_threshold': 20}
        self.derived['params'] = {'capture_threshold': 30}
        self.assertEqual(expand(self.pkg, 'full_agent_npc', {})['params']['capture_threshold'], 30)
        result = expand(self.pkg, 'full_agent_npc', {'capture_threshold': 0})
        self.assertEqual(result['params']['capture_threshold'], 0)
        self.base['params']['capture_threshold'] = 101
        self.reject({'capture_threshold': 10}, path='/presets/background_npc/params/capture_threshold')

    def test_unknown_missing_unused_and_locked(self):
        for value in (True, '7', 101, -1, None, 0.5):
            self.reject({'capture_threshold': value}, path='/overrides/capture_threshold')
        self.reject({'typo': 0}, path='/overrides/typo')
        self.reject({'encoding_surprise': 80}, 'background_npc', path='/overrides/encoding_surprise')
        spec = self.pkg['parameters']['capture_threshold']
        spec['overridable'] = False
        self.reject({'capture_threshold': 65})
        del spec['default']
        self.reject({}, path='/arbitrations/0/preempt_threshold/param')

    def test_request_and_fallback_references(self):
        self.pkg['parameters'].update(enabled=dict(type='Boolean'), label=dict(type='String'))
        self.pkg['projections'][0]['eligibility_expr'] = '$enabled'
        self.pkg['rules'] = [dict(id='keep_deferred_anchor', trigger=dict(kind='explicit'),
                                  guard_expr='$encoding_surprise > 0', effects=[dict(transform='keep')])]
        self.pkg['semantic_tasks'][0]['trigger_expr'] = 'true'
        actual = dict(enabled=False, label='ok', encoding_surprise=0)
        result = expand(self.pkg, 'full_agent_npc', actual)
        self.assertEqual(result['params'], dict(actual, capture_threshold=65))

    def test_conflicts_and_cycles(self):
        self.reject({}, 'absent', code=err.E_UNRESOLVED_SYMBOL)
        for update, code in ((dict(extends='missing'), err.E_UNRESOLVED_SYMBOL),
                             (dict(extends='full_agent_npc'), err.E_CYCLIC_DEPENDENCY),
                             (dict(scope_kind='other'), err.E_INVALID_SCHEMA),
                             (dict(attach_rules=[]), err.E_INVALID_SCHEMA),
                             (dict(add_transforms=['identity_merge']), err.E_AMBIGUOUS_SYMBOL),
                             (dict(capability_requests=self.base['capability_requests']), err.E_AMBIGUOUS_SYMBOL)):
            self.pkg['presets']['full_agent_npc'] = dict(self.derived, **update)
            self.reject({}, code=code)

    def test_ambiguous_declaration(self):
        self.pkg['metrics'].append(dict(self.pkg['metrics'][0], initial=1))
        self.reject({}, code=err.E_AMBIGUOUS_SYMBOL, path='/metrics/3/id')

    def test_expansion_limits(self):
        self.base['attach_rules'] = [f'r{i}' for i in range(expander.MAX_INSTANCES + 1)]
        self.reject({}, code=err.E_BUDGET_EXCEEDED)
        self.pkg['presets'] = {'p0': dict(scope_kind='private')}
        for i in range(expander.MAX_DEPTH):
            self.pkg['presets'][f'p{i + 1}'] = dict(extends=f'p{i}')
        self.reject({}, f'p{expander.MAX_DEPTH}', code=err.E_BUDGET_EXCEEDED)
