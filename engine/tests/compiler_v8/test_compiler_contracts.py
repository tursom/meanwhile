"""Contract tests: source diagnostics, freshly approved IR, and the trusted graph adapter."""

from copy import deepcopy
from dataclasses import replace
import unittest

from compiler_v8 import VerifierError, canonical, errors as e, verify
from compiler_v8.expressions import evaluate, parse
from compiler_v8.graph_plans import compile_graph_programs
from compiler_v8.lowering import prepare

from .test_compilation import approve, bindings, fixture
from .test_verifier import approved, sample, stamp


def candidate(story, packages):
    return prepare(story, packages, bindings=bindings(story))


class Contracts(unittest.TestCase):
    def reject(self, code, fn, *args, **kwargs):
        with self.assertRaises(VerifierError) as cm:
            fn(*args, **kwargs)
        self.assertEqual(cm.exception.code, code, str(cm.exception))
        self.assertTrue(cm.exception.path.startswith('/'))
        return cm.exception

    def test_dimensions_and_source_trace(self):
        story, packages = fixture('redstone')
        human = packages[0]
        human['metrics'][0]['unit'] = 'tick'
        human['slots'][5].update(unit='tick', axis='sleep_cycles')
        human['slots'][4]['unit'] = 'tick'
        human['metrics'][1]['unit'] = 'quota'
        human['projections'][0]['cost_unit'] = 'quota'
        result = candidate(story, packages)
        verify(result.ir, approve(result.ir))
        self.assertEqual(result.report['instances']['mick']['preset_chain'], ['background_npc', 'full_agent_npc'])
        human['slots'][4]['unit'] = 'distance'
        error = self.reject(e.E_TYPE_MISMATCH, candidate, story, packages)
        self.assertEqual(error.source_path, '/packages/cognition.human/metrics/2/expr')
        self.assertEqual(error.preset_chain, ('background_npc',))
        ir = result.ir
        ir['scope_blueprints']['b1']['metrics'][1]['unit'] = 'other'
        self.reject(e.E_TYPE_MISMATCH, verify, stamp(ir), approve(ir))

    def test_override_and_fallback_selection(self):
        story, packages = fixture('redstone')
        human = packages[0]
        human['parameters']['label'] = dict(type='Text')
        story['entities'][1]['overrides']['label'] = 'unused'
        error = self.reject(e.E_INVALID_SCHEMA, candidate, story, packages)
        self.assertEqual(error.source_path, '/entities/1/overrides/label')
        del story['entities'][1]['overrides']['label']
        human['parameters']['steps'] = dict(type='Integer', default=2)
        story['entities'][1]['overrides']['steps'] = 3
        human['rules'][0]['limits'] = {'max_steps': {'param': 'steps'}}
        self.reject(e.E_INVALID_SCHEMA, candidate, story, packages)
        del story['entities'][1]['overrides']['encoding_surprise']
        human['presets']['full_agent_npc']['add_tasks'] = ['reconstruct']
        result = prepare(story, packages, bindings=bindings(story, frozenset()))
        self.assertEqual(result.ir['scope_blueprints']['b2']['rules'][-1]['limits']['max_steps'], 3)

    def test_unused_declarations_and_inapplicable_options(self):
        for mutation, code in [({'request': 1}, e.E_INVALID_SCHEMA),
                               ({'score_expr': 'other.value'}, e.E_CROSS_SCOPE_DIRECT_REF),
                               ({'capacity_metric': 'missing'}, e.E_UNRESOLVED_SYMBOL)]:
            story, packages = fixture('storage')
            package = packages[0]
            package['arbitrations'].append(dict(package['arbitrations'][0], id='unused', **mutation))
            self.reject(code, candidate, story, packages)
        story, packages = fixture('redstone')
        packages[0]['transforms'][0]['conflict_edge'] = 'IdentifiedAs'
        self.reject(e.E_INVALID_SCHEMA, candidate, story, packages)

    def test_declarative_tasks_and_transform_trigger(self):
        story, packages = fixture('storage')
        entity, package = story['entities'][0], packages[0]
        entity['preset'] = 'cognition.machine.with_estimates'
        entity['overrides'] = {'threshold': 92}
        package['parameters'] = {'threshold': dict(type='Integer')}
        event = dict(kind='hysteresis', metric='storage_usage', start_above={'param': 'threshold'}, stop_below=75)
        package['semantic_tasks'][0]['trigger'] = event
        package['transforms'][0]['trigger'] = dict(kind='explicit')
        result = candidate(story, packages)
        rules = result.ir['scope_blueprints']['b0']['rules']
        self.assertEqual(rules[0]['trigger'], {'kind': 'explicit'})
        self.assertEqual(rules[1]['trigger'], dict(event, metric='m1', start_above=92))
        verify(result.ir, approve(result.ir))
        package['parameters']['threshold'] = dict(type='Boolean')
        entity['overrides']['threshold'] = True
        self.reject(e.E_TYPE_MISMATCH, candidate, story, packages)

    def test_parameterized_projection_and_frame_read_boundary(self):
        story, packages = fixture('reports')
        pkg = packages[0]
        pkg['parameters'] = dict(cut=dict(type='Integer', default=1))
        pkg['projections'][0]['eligibility_expr'] = 'clearance <= $cut'
        result = candidate(story, packages)
        for bp in result.ir['scope_blueprints'].values():
            self.assertEqual(bp['projections'][0]['eligibility_ast']['args'][1], 1)
        ir = result.ir
        ir['scope_blueprints']['b0']['projections'][0]['eligibility_ast'] = True
        self.reject(e.E_TYPE_MISMATCH, verify, stamp(ir), approve(ir))
        pkg['arbitrations'][0]['score_expr'] = 'classified_source'
        self.reject(e.E_CAPABILITY_UNGRANTED, candidate, story, packages)
        story, packages = fixture('redstone')
        packages[0]['semantic_tasks'][0]['trigger_expr'] = 'posture >= $encoding_surprise'
        self.reject(e.E_CAPABILITY_UNGRANTED, candidate, story, packages)

    def test_forged_access_and_inlet(self):
        ir = candidate(*fixture('reports')).ir
        bp = ir['scope_blueprints']['b2']
        task = bp['semantic_tasks'][0]
        task['reads'] = sorted(task['reads'] + ['f2'])
        self.reject(e.E_CAPABILITY_UNGRANTED, verify, stamp(ir), approve(ir))
        task['reads'].remove('f2')
        routes = ir['meta_topology']['routes']
        routes[1]['inlet'] = routes[0]['inlet']
        self.reject(e.E_CAPABILITY_UNGRANTED, verify, stamp(ir), approve(ir))

    def test_independent_numeric_domains(self):
        for expr in [dict(op='div', args=[1, 2]), dict(op='add', args=[{'field': 'f'}, 1]),
                     dict(op='min', args=[0, dict(op='add', args=[canonical.MAX_INT, 1])]),
                     dict(op='div', args=[1, dict(op='sub', args=[100, {'field': 'f'}])])]:
            ir = sample()
            ir['scope_blueprints']['b0']['metrics'][2]['expr_ast'] = expr
            self.reject(e.E_TYPE_MISMATCH, verify, stamp(ir), approved(ir))
        expr = parse('ready == true', slots={'ready': 'f'}, metrics={}, params={})
        self.assertIs(evaluate(expr, {'f': False}), False)
        with self.assertRaises(VerifierError):
            evaluate({'op': 'mul', 'args': [canonical.MAX_INT, 2]}, {})

    def test_forward_reference_and_axis_identity(self):
        ir = sample()
        bp = ir['scope_blueprints']['b0']
        bp['metrics'].insert(0, dict(id='next', kind='Derived', target='n', expr_ast={'metric': 'd'},
                                     states=[[0, 100, 'any']]))
        verify(stamp(ir), approved(ir))
        bp['metrics'][0]['states'][0][1] = 99
        self.reject(e.E_TYPE_MISMATCH, verify, stamp(ir), approved(ir))
        bp['metrics'].append(dict(id='other', kind='Counter', initial=1))
        bp['slots'][0]['axis'] = 'other'
        bp['metrics'][0]['expr_ast'] = dict(op='delta_since', axis='clock', anchor='f')
        bp['metrics'][0]['states'] = []
        self.reject(e.E_TYPE_MISMATCH, verify, stamp(ir), approved(ir))

    def test_budget_per_instance_even_with_shared_blueprints(self):
        ir = sample()
        trust = approved(ir)
        trust.limits['max_total_nodes'] = 14  # two reservations of 2, one route of 10
        verify(ir, trust)
        for key, cap in [('max_total_nodes', 13), ('max_cascade_steps', 2), ('max_scopes', 1),
                         ('max_routes', False)]:
            bad = deepcopy(trust)
            bad.limits[key] = cap
            self.reject(e.E_BUDGET_EXCEEDED, verify, ir, bad)
        story, packages = fixture('storage')
        packages[0]['rules'][0]['limits'] = {}
        self.reject(e.E_INVALID_SCHEMA, candidate, story, packages)

    def test_preflight_limits_do_not_authorize_execution(self):
        story, packages = fixture('storage')
        ir = candidate(story, packages).ir
        trust = approve(ir)
        limits = dict(trust.limits, max_unpacked_bytes=100)
        error = self.reject(e.E_BUDGET_EXCEEDED, prepare, story, packages,
                            bindings=replace(bindings(story), limits=limits))
        self.assertTrue(error.source_path.endswith('/transforms/0/limits/max_unpacked_bytes'))
        result = prepare(story, packages, bindings=replace(bindings(story), limits=trust.limits))
        trust.limits = limits
        self.reject(e.E_BUDGET_EXCEEDED, verify, result.ir, trust)

    def test_duplicate_effect_writer(self):
        ir = sample()
        ir['scope_blueprints']['b0']['rules'][0]['effects'].append({'transform': 'x'})
        self.reject(e.E_AMBIGUOUS_SYMBOL, verify, stamp(ir), approved(ir))

    def test_window_reserves_one_frame_per_route(self):
        story, packages = fixture('reports')
        packages[0]['semantic_tasks'][0]['trigger'] = dict(kind='frame', projection='redacted')
        result = candidate(story, packages)
        self.assertEqual(result.report['budget']['max_cascade_steps'], 7)
        trust = approve(result.ir)
        trust.limits['max_cascade_steps'] = 6
        self.reject(e.E_BUDGET_EXCEEDED, verify, result.ir, trust)

    def test_unselected_preset_cannot_replace_inherited_list(self):
        story, packages = fixture('storage')
        packages[0]['presets']['with_estimates']['attach_rules'] = []
        self.reject(e.E_INVALID_SCHEMA, candidate, story, packages)

    def test_trusted_graph_rewrite_binding(self):
        from runtime_v8.runtime import Access, Runtime

        ir = candidate(*fixture('storage')).ir
        trust = approve(ir)
        scope = dict(id='s0', gen=1)
        node = dict(id='item', gen=1)
        graph = dict(scope=scope, type_version=1, nodes=[dict(node, type='record', attrs={})],
                     edges=[], anchors={}, dedup={}, boundary=[])
        initial = {'s0': {'selections': {'f1': {'graph': graph}}}}
        policy = dict(type_version=1, max_steps=32, max_operations=1, max_nodes=8, max_bytes=8192,
                      allowed_ops=['Destroy'])
        key = (ir['artifact_digest'], 's0', 1, 'f1')
        spec = dict(selector='f1', operations=[dict(op='Destroy', nodes=[node])])
        kwargs = dict(declarations={'s0': {'clear': spec}}, initial=initial, policies={key: policy})
        programs = compile_graph_programs(ir, trust, **kwargs)
        self.assertEqual(len(graph['nodes']), 1)
        spec['operations'][0]['nodes'] = [dict(node, gen=2)]
        self.reject(e.E_INVALID_TRANSFORM_MODE, compile_graph_programs, ir, trust, **kwargs)
        spec['limits'] = policy
        self.reject(e.E_INVALID_SCHEMA, compile_graph_programs, ir, trust, **kwargs)
        del spec['limits']
        kwargs['policies'] = {}
        self.reject(e.E_CAPABILITY_UNGRANTED, compile_graph_programs, ir, trust, **kwargs)
        refs = frozenset({('s0', 1)})
        runtime = Runtime(ir, lambda: Access(trust, refs, refs), initial=initial, programs=programs)
        runtime.commit([dict(op='program', scope='s0', name='clear')], expected_revision=0)
        self.assertEqual(runtime.view('s0')['selections']['f1']['graph']['nodes'], [])
