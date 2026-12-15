"""Standalone v8-draft checks against hand-written, freshly approved artifacts."""

from copy import deepcopy
import unittest

from compiler_v8 import VerifierError, verify
from compiler_v8 import errors as e

from .test_verifier import approved, sample, stamp


def lossless(pack):
    return dict(id='pack' if pack else 'restore', op='Collapse' if pack else 'Expand',
                mode='lossless_pack' if pack else 'verified_decompress', selector='q',
                policy=dict(codec='zstd', digest='sha256', digest_field='unpacked_cid'),
                conservation=[], limits=dict(max_nodes=4, max_bytes=512, max_unpacked_bytes=2048))


class VerifierExtensionsTest(unittest.TestCase):
    def setUp(self):
        self.ir = sample()
        self.bp = self.ir['scope_blueprints']['b0']
        self.rule = self.bp['rules'][0]
        self.task = self.bp['semantic_tasks'][0]
        self.x = self.bp['transforms'][0]

    def check(self, code=None):
        trust = approved(stamp(self.ir))
        trust.contracts['c0']['execution'] = self.task['execution']
        if code is None:
            self.assertEqual(verify(self.ir, trust), self.ir)
        else:
            with self.assertRaises(VerifierError) as cm:
                verify(self.ir, trust)
            self.assertEqual(cm.exception.code, code, str(cm.exception))
            self.assertTrue(cm.exception.path.startswith('/scope_blueprints/b0/'))

    def direct(self, transform='x'):
        self.bp['semantic_tasks'] = []
        self.rule.update(trigger=dict(kind='explicit'), effects=[dict(transform=transform)], reads=['q'])

    def test_text_initial(self):
        slot = dict(id='note', kind='Text')
        self.bp['slots'].append(slot)
        for value in ('a', '\u4e2d' * 4096):
            self.bp['initial'] = [dict(id='note', value=value)]
            self.check()
        for value in ('', 'x' * 4097, True, 1, None, {'field': 'f'}):
            self.bp['initial'][0]['value'] = value
            self.check(e.E_TYPE_MISMATCH)
        slot['max'] = 4096
        self.check(e.E_INVALID_SCHEMA)

    def test_text_is_not_an_expression_or_projection_field(self):
        self.bp['slots'].append(dict(id='note', kind='Text'))
        self.rule.update(guard_ast={'field': 'note'}, reads=['d', 'f', 'note', 'q'])
        self.check(e.E_TYPE_MISMATCH)
        self.rule['guard_ast'] = True
        self.bp['projections'][0]['levels'][0]['fields'].append('note')
        self.check(e.E_CAPABILITY_UNGRANTED)

    def merge(self):
        self.bp['types'].append(dict(id='edge', kind='Edge'))
        del self.x['mode']
        self.x.update(op='Merge', policy=dict(mode='history_preserving_supersede', edge_type='edge'))

    def test_merge_as_task_and_rule(self):
        self.merge()
        self.check()
        self.x['policy']['mode'] = 'coexist_conflict'
        self.task['execution'] = 'contextual'
        self.check()
        self.direct()
        self.check()
        self.x['mode'] = 'coexist_conflict'
        self.check(e.E_INVALID_SCHEMA)

    def test_merge_contract(self):
        self.merge()
        policy = self.x['policy']
        policy['edge_type'] = 'n'
        self.check(e.E_INVALID_TRANSFORM_MODE)
        for ref in ('s1/edge', 's1.edge', {'scope': 's1', 'id': 'edge'}):
            policy['edge_type'] = ref
            self.check(e.E_CROSS_SCOPE_DIRECT_REF)
        policy.update(edge_type='edge', mode='replace')
        self.check(e.E_INVALID_TRANSFORM_MODE)
        policy['mode'] = 'coexist_conflict'
        self.x['limits']['max_nodes'] = 33
        self.check(e.E_BUDGET_EXCEEDED)
        self.x['selector'] = 'f'
        self.check(e.E_CONSERVATION_UNDECLARED)

    def reconstruct(self):
        self.x.update(op='Expand', mode='semantic_reconstruct', policy=dict(audit_tag='tag'))
        self.rule.update(trigger=dict(kind='explicit'), reads=['f', 'q'])

    def test_reconstruction_isolated_only_even_when_host_approves_contextual(self):
        self.reconstruct()
        self.check()
        self.task['execution'] = 'contextual'
        self.check(e.E_ILLEGAL_ISOLATION_DOWNGRADE)

    def test_reconstruction_requires_exact_audit_tag(self):
        self.reconstruct()
        self.bp['types'].append(dict(id='other', kind='AuditTag'))
        for tags in ([], ['other'], ['other', 'tag'], ['tag', 'tag']):
            self.task['audit_tags_allowed'] = tags
            self.check(e.E_INVALID_TRANSFORM_MODE)
        self.x['policy']['audit_tag'] = 'n'
        self.task['audit_tags_allowed'] = ['n']
        self.check(e.E_INVALID_TRANSFORM_MODE)

    def test_reconstruction_cannot_be_called_directly_or_left_unbound(self):
        self.reconstruct()
        self.rule['effects'].append(dict(transform='x'))
        self.check(e.E_INVALID_TRANSFORM_MODE)
        self.bp['rules'] = []
        self.bp['semantic_tasks'] = []
        self.check(e.E_INVALID_TRANSFORM_MODE)

    def test_frame_and_guard_reads_are_transitive(self):
        self.direct()
        self.bp['slots'].append(dict(id='flag', kind='Boolean'))
        self.bp['projections'][0]['eligibility_ast'] = {'op': 'gt', 'args': [{'metric': 'b'}, 0]}
        self.bp['projections'][0]['levels'][0]['fields'] = ['flag']
        reads = ['b', 'd', 'f', 'flag', 'q']
        self.rule.update(trigger=dict(kind='frame', projection='p'), reads=reads,
                         guard_ast={'op': 'gte', 'args': [{'metric': 'd'}, 10]})
        self.check()
        for key in reads:
            with self.subTest(omitted=key):
                self.rule['reads'] = [k for k in reads if k != key]
                self.check(e.E_CAPABILITY_UNGRANTED)
        self.rule['trigger']['projection'] = 'missing'
        self.check(e.E_UNRESOLVED_SYMBOL)

    def test_explicit_trigger_closed_and_guard_typed(self):
        self.direct()
        self.rule['trigger']['projection'] = 'p'
        self.check(e.E_INVALID_SCHEMA)
        del self.rule['trigger']['projection']
        self.rule['guard_ast'] = {'metric': 'b'}
        self.check(e.E_TYPE_MISMATCH)
        self.rule['guard_ast'] = {'op': 'gt', 'args': [{'metric': 'b'}, 0]}
        self.check(e.E_CAPABILITY_UNGRANTED)

    def test_task_needs_own_transitive_projection_reads(self):
        self.reconstruct()
        projection = self.bp['projections'][0]
        projection['eligibility_ast'] = {'op': 'gt', 'args': [{'metric': 'd'}, 0]}
        projection['levels'][0]['fields'] = []
        self.rule['reads'] = ['d', 'f', 'q']
        self.task['reads'] = ['d', 'q']
        self.check(e.E_CAPABILITY_UNGRANTED)
        self.task['reads'] = ['d', 'f', 'q']
        self.check()

    def test_integrated_counter_forward_reference_and_dependencies(self):
        self.direct()
        self.bp['metrics'].insert(0, dict(id='i', kind='IntegratedCounter', axis='clock', source='b',
                                          weight_ast={'metric': 'b'}))
        self.rule.update(guard_ast={'op': 'gt', 'args': [{'metric': 'i'}, 10]},
                         reads=['b', 'clock', 'i', 'q'])
        self.check()
        for key in ('clock', 'b'):
            self.rule['reads'] = sorted({'b', 'clock', 'i', 'q'} - {key})
            self.check(e.E_CAPABILITY_UNGRANTED)

    def test_integrated_counter_nonnegative_source_only(self):
        self.bp['metrics'].append(dict(id='g', kind='Gauge', min=-5, max=10, initial=2))
        metric = dict(id='i', kind='IntegratedCounter', axis='clock', source='g')
        self.bp['metrics'].append(metric)
        for weight in (1, {'op': 'max', 'args': [0, {'metric': 'g'}]},
                       {'op': 'add', 'args': [{'metric': 'g'}, 5]}):
            metric['weight_ast'] = weight
            self.check()
        for weight in (-1, True, {'metric': 'g'}, {'metric': 'b'}, {'field': 'f'},
                       {'op': 'clamp', 'args': [{'metric': 'clock'}, 0, 10]}):
            metric['weight_ast'] = weight
            self.check(e.E_TYPE_MISMATCH)
        metric.update(source='missing', weight_ast=1)
        self.check(e.E_UNRESOLVED_SYMBOL)

    def test_lossless_pair_is_local_and_order_independent(self):
        self.direct('restore')
        restore, pack = lossless(False), lossless(True)
        self.bp['transforms'] = [self.x, restore]
        self.check(e.E_INVALID_TRANSFORM_MODE)
        self.bp['transforms'].append(pack)
        self.check()
        self.bp['slots'].append(dict(id='other', kind='Selector'))
        pack['selector'] = 'other'
        self.check(e.E_INVALID_TRANSFORM_MODE)
        other = deepcopy(self.bp)
        self.ir['scope_blueprints']['b1'] = other
        self.ir['meta_topology']['scopes'][1]['blueprint'] = 'b1'
        other['transforms'][-1]['selector'] = 'q'
        self.check(e.E_INVALID_TRANSFORM_MODE)

    def test_lossless_modes_cannot_be_task_reducers(self):
        self.bp['transforms'] = [lossless(True), lossless(False)]
        for reducer in ('pack', 'restore'):
            self.task['reducer'] = reducer
            self.check(e.E_INVALID_TRANSFORM_MODE)
