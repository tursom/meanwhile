"""Hand-written v8 IR and adversarial checks. No authoring frontend needed."""

from copy import deepcopy
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import compiler_v8
from compiler_v8 import Diagnostic, VerifierError, verify
from compiler_v8 import canonical as c
from compiler_v8 import errors as e


def stamp(ir):
    ir['ir_digest'] = c.ir_digest(ir)
    ir['artifact_digest'] = c.artifact_digest(ir)
    return ir


def sample():
    blueprint = dict(
        types=[dict(id='frame', kind='Frame'), dict(id='n', kind='Node'),
               dict(id='tag', kind='AuditTag')],
        slots=[dict(id='f', kind='Integer', min=0, max=100), dict(id='q', kind='Selector'),
               dict(id='inlet', kind='Inlet', frame='frame')],
        initial=[dict(id='f', value=2)],
        metrics=[dict(id='clock', kind='Counter', initial=0),
                 dict(id='b', kind='Gauge', min=0, max=100, initial=100),
                 dict(id='d', kind='Derived', target='n', expr_ast={'field': 'f'},
                      states=[[70, 100, 'high'], [0, 69, 'low']])],
        projections=[dict(id='p', input='frame', output='frame', eligibility_ast=True,
                          levels=[dict(id='full', cost=12, fields=['f'])],
                          limits=dict(max_hops=2, max_visited_nodes=20, max_bytes=256))],
        arbitrations=[dict(id='a', capacity_metric='b', mode='single_focus_preempt',
                           score_ast={'field': 'f'}, tie_breaker='permitted_features',
                           policy=dict(preempt_threshold=65, release_to=25, request=75))],
        transforms=[dict(id='x', op='Collapse', selector='q', mode='lossy_summary',
                         policy=dict(target_type='n'), conservation=[], limits=dict(max_nodes=2, max_bytes=512))],
        semantic_tasks=[dict(id='t', execution='isolated', contract_ref='c0', projection='p',
                             reads=['f', 'q'], writes=['q'], limits=dict(max_bytes=512, max_output_tokens=64),
                             reducer='x', audit_tags_allowed=['tag'])],
        rules=[dict(id='r', trigger={'kind': 'transition', 'metric': 'd', 'from': 'high', 'to': 'low'},
                    guard_ast=True, reads=['d', 'f', 'q'], writes=['q'], effects=[{'task': 't'}],
                    limits=dict(max_steps=4))],
    )
    meta = dict(
        scopes=[dict(id='s0', gen=1, blueprint='b0'), dict(id='s1', gen=2, blueprint='b0')],
        grants=[dict(id='g0', action='PROJECT_OUT', holder='h0', revision=4),
                dict(id='g1', action='INGEST', holder='h1', revision=2)],
        routes=[dict(channel='ch', source='s0', target='s1', projection='p', inlet='inlet',
                     valid_while='condition0', out_grant='g0', in_grant='g1',
                     limits=dict(max_depth=1, max_nodes=10, max_bytes=256))],
    )
    lock = dict(packages=[dict(id='cognition.human', version='1.0.0', cid=c.digest('source'))])
    return stamp(dict(ir_version='meanwhile.ir/v8-draft', lockfile=lock,
                      meta_topology=meta, scope_blueprints={'b0': blueprint}))


def approved(ir):
    return SimpleNamespace(
        lockfile=deepcopy(ir['lockfile']), scopes=deepcopy(ir['meta_topology']['scopes']),
        limits=dict(max_hops=4, max_visited_nodes=30, max_bytes=1024, max_steps=8, max_depth=2,
                    max_nodes=32, max_output_tokens=128, max_unpacked_bytes=4096),
        grants={g['id']: ir['artifact_digest'] for g in ir['meta_topology']['grants']},
        contracts={'c0': dict(execution='isolated', artifact_digest=ir['artifact_digest'])},
    )


class CanonicalTest(unittest.TestCase):
    def test_encoding(self):
        self.assertEqual(c.canonical_bytes({'z': True, 'a': [None, '\u4e2d\n']}),
                         '{"a":[null,"\u4e2d\\n"],"z":true}'.encode())
        self.assertNotEqual(c.digest([1, 2]), c.digest([2, 1]))
        self.assertEqual(c.digest({'a': 1, 'b': 2}), c.digest({'b': 2, 'a': 1}))

    def test_bad_raw_json(self):
        for raw in ('-0', '0e1', '1.0', 'NaN', '-Infinity', 'Infinity', str(2**63),
                    '{"x":1,"\\u0078":2}', b'\xff', '"\\ud800"', '\ufeff{}', '[]{}'):
            with self.subTest(raw=raw), self.assertRaises(VerifierError) as cm:
                c.loads(raw)
            self.assertEqual(cm.exception.code, e.E_INVALID_SCHEMA)

    def test_no_python_coercion(self):
        for value in (float('nan'), -0.0, 1.0, (1,), {1: 2}, b'abc', 2**63):
            with self.subTest(value=value), self.assertRaises(VerifierError):
                c.canonical_bytes(value)
        with self.assertRaises(VerifierError) as cm:
            c.canonical_bytes({'a/b~c': 1.0})
        self.assertEqual(cm.exception.path, '/a~1b~0c')

    def test_budget(self):
        recursive = []
        recursive.append(recursive)
        for raw in (recursive, [None] * c.MAX_NODES, 'a' * (c.MAX_BYTES + 1)):
            with self.assertRaises(VerifierError) as cm:
                c.canonical_bytes(raw)
            self.assertEqual(cm.exception.code, e.E_BUDGET_EXCEEDED)

    def test_diagnostic_order(self):
        items = [Diagnostic('verify', p, e.E_INTEGRITY, 'bad digest') for p in ('/b', '/a')]
        self.assertEqual(VerifierError(*items).diagnostics, tuple(reversed(items)))
        with self.assertRaises(ValueError):
            Diagnostic('verify', '', 'UNKNOWN', '')


class VerifierTest(unittest.TestCase):
    def setUp(self):
        self.ir = sample()
        self.trust = approved(self.ir)
        self.bp = self.ir['scope_blueprints']['b0']
        self.meta = self.ir['meta_topology']

    def reject(self, code, *, restamp=True):
        if restamp:
            stamp(self.ir)
        with self.assertRaises(VerifierError) as cm:
            verify(self.ir, self.trust)
        self.assertEqual(cm.exception.code, code, str(cm.exception))

    def test_snapshot(self):
        checked = verify(self.ir, self.trust)
        self.assertEqual(checked, verify(c.canonical_bytes(self.ir), self.trust))
        self.bp.clear()
        self.assertTrue(checked['scope_blueprints']['b0']['slots'])

    def test_no_frontend_or_engine(self):
        with TemporaryDirectory() as tmp:
            package = Path(tmp) / 'compiler_v8'
            package.mkdir()
            for name in ('__init__', 'canonical', 'errors', 'verifier'):
                shutil.copyfile(Path(compiler_v8.__file__).with_name(name + '.py'), package / (name + '.py'))
            code = '''
import json, sys, types
sys.path.insert(0, sys.argv[1])
import compiler_v8 as v
assert set(v.__all__) == {'verify', 'Diagnostic', 'VerifierError'}
ir, ctx = json.load(sys.stdin)
assert v.verify(ir, types.SimpleNamespace(**ctx)) == ir
assert {m for m in sys.modules if m.startswith('compiler_v8.')} == {
    'compiler_v8.errors', 'compiler_v8.canonical', 'compiler_v8.verifier'}
'''
            subprocess.run([sys.executable, '-I', '-S', '-B', '-c', code, tmp], cwd=tmp,
                           input=c.canonical_bytes([self.ir, vars(self.trust)]), check=True, timeout=10)

    def test_rename_and_negative_control(self):
        plan, artifact = self.ir['ir_digest'], self.ir['artifact_digest']
        self.ir['lockfile']['packages'][0].update(id='example.alpha', cid=c.digest('other'))
        self.meta['grants'][0].update(id='new', revision=5)
        self.meta['routes'][0]['out_grant'] = 'new'
        stamp(self.ir)
        self.assertEqual(self.ir['ir_digest'], plan)
        self.assertNotEqual(self.ir['artifact_digest'], artifact)
        self.reject(e.E_INTEGRITY)
        verify(self.ir, approved(self.ir))
        self.bp['arbitrations'][0]['policy']['preempt_threshold'] = 66
        self.assertNotEqual(c.ir_digest(self.ir), plan)

    def test_recomputed_hashes_are_not_grants(self):
        self.meta['routes'][0]['valid_while'] = 'other'
        self.reject(e.E_CAPABILITY_UNGRANTED)

    def test_scope_replaced(self):
        self.meta['scopes'][1]['gen'] += 1
        self.reject(e.E_CAPABILITY_UNGRANTED)

    def test_revoked(self):
        self.trust.grants.pop('g1')
        self.reject(e.E_CAPABILITY_UNGRANTED)

    def test_local_task_cannot_reuse_approval_after_projection_change(self):
        self.meta.update(routes=[], grants=[])
        self.trust = approved(stamp(self.ir))
        verify(self.ir, self.trust)
        self.bp['projections'][0]['eligibility_ast'] = False
        self.reject(e.E_CAPABILITY_UNGRANTED)

    def test_missing_external_authority(self):
        for trust in (None, {}, SimpleNamespace()):
            with self.assertRaises(VerifierError) as cm:
                verify(self.ir, trust)
            self.assertEqual(cm.exception.code, e.E_CAPABILITY_UNGRANTED)

    def test_digest_mismatch(self):
        for field in ('artifact_digest', 'ir_digest'):
            stamp(self.ir)
            self.ir[field] = c.digest('invalid')
            self.reject(e.E_INTEGRITY, restamp=False)

    def test_missing_grant(self):
        self.meta['grants'].pop()
        self.reject(e.E_CAPABILITY_UNGRANTED, restamp=False)

    def test_limits(self):
        limits = self.bp['projections'][0]['limits']
        limits['max_hops'] = 5
        self.reject(e.E_BUDGET_EXCEEDED)
        del limits['max_hops']
        self.reject(e.E_UNBOUNDED_PROPAGATION)

    def test_isolation(self):
        self.bp['semantic_tasks'][0]['execution'] = 'contextual'
        self.reject(e.E_ILLEGAL_ISOLATION_DOWNGRADE)

    def test_dependency_and_bad_reference(self):
        metric = self.bp['metrics'][2]
        metric['expr_ast'] = {'metric': 'd'}
        self.reject(e.E_CYCLIC_DEPENDENCY)
        metric['expr_ast'] = {'field': 's1/f'}
        self.reject(e.E_CROSS_SCOPE_DIRECT_REF)
        metric['expr_ast'] = {'op': 'div', 'args': [10, {'field': 'f'}]}
        self.reject(e.E_TYPE_MISMATCH)
        self.bp['metrics'].pop()
        self.bp['metrics'].append(dict(id='i', kind='IntegratedCounter', axis='clock',
                                       source='missing', weight_ast=1))
        self.reject(e.E_UNRESOLVED_SYMBOL)

    def test_pack(self):
        x = self.bp['transforms'][0]
        x.update(mode='lossless_pack', policy={'codec': 'zstd', 'digest': 'sha256'})
        x['limits']['max_unpacked_bytes'] = 2048
        self.reject(e.E_INVALID_TRANSFORM_MODE)
        x['policy']['digest_field'] = 'unpacked_cid'
        self.bp['semantic_tasks'] = []
        self.bp['rules'][0]['effects'] = [{'transform': 'x'}]
        verify(stamp(self.ir), approved(self.ir))

    def test_effects(self):
        self.bp['rules'][0]['reads'].remove('f')
        self.reject(e.E_CAPABILITY_UNGRANTED)
        del self.bp['transforms'][0]['conservation']
        self.reject(e.E_CONSERVATION_UNDECLARED)

    def test_unknown_fields(self):
        self.ir['preset'] = 'undeclared'
        self.reject(e.E_INVALID_SCHEMA)
