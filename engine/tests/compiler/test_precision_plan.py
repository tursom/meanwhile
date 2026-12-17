"""D11: compare an approved v8 window slice, not two copies of the native VM."""

from copy import deepcopy
from dataclasses import replace
from itertools import product
from pathlib import Path
import unittest

from compiler import canonical
from runtime import Runtime, projection

from . import reference
from .test_reception_rules import ReceptionFixture, declarations


FIXTURE = Path(__file__).resolve().parents[3] / 'native/src/journal/layers/precision_window.json'
INPUTS = ('left', 'right', 'clear', 'topic')
SOURCES = dict(left=dict(before_detail=0), right=dict(before_detail=1),
               clear=dict(received='clear_witness'), topic=dict(received='topic', proxy=0))


def independent(frames):
    """Pure Python oracle for this one four-boolean, one-seat contract."""
    if not 1 <= len(frames) <= 32 or any(set(f) != set(INPUTS) or any(type(v) is not bool for v in f.values())
                                        for f in frames):
        raise ValueError('invalid batch')
    accepted = []
    if any(all(f.values()) for f in frames):
        accepted.append(dict(cost=1, score=1, level='l0', fields={'f3': True}))
    return dict(held=[], free=1 - len(accepted), accepted=accepted)


class PrecisionFixture(ReceptionFixture):
    def setUp(self):
        story, package = declarations()
        package['slots'] = [dict(id=k, kind='Boolean') for k in INPUTS] + [dict(id='records', kind='Journal')]
        package['projections'][0].update(eligibility_expr='(left and right) and (clear and topic)',
                                         lod_levels=[dict(name='signal', cost=1, fields=['topic'])],
                                         limits=dict(max_hops=1, max_visited_nodes=40, max_bytes=128))
        package['arbitrations'][0]['preempt_threshold'] = 1
        package['rules'][0].update(guard_expr='topic',
                                   effects=[dict(append_to='records', fields=['topic'], max_entries=32)])
        story['wiring'][0]['constraints'].update(max_nodes=32, max_bytes=64)
        # One transient source per actual receipt, never two writes to one source.
        requests = package['presets']['observer']['capability_requests']
        for i in range(1, 32):
            name = f'point{i}'
            requests.append(dict(requests[0], slot=f'input{i}'))
            story['world_scopes'].append(dict(story['world_scopes'][0], id=name))
            story['wiring'].append(dict(story['wiring'][0], from_scope=name, to_entity_slots=[f'viewer.input{i}']))
        names = self.compile(story, package)
        self.bp = self.ir['scope_blueprints'][names['viewer']['blueprint']]
        self.arb, = self.bp['arbitrations']
        self.routes = self.ir['meta_topology']['routes']
        self.route = self.routes[0]
        source = self.ir['scope_blueprints'][names['point']['blueprint']]
        self.plan, = deepcopy(source['projections'])
        limits = self.plan['limits']
        for key, bound in [('max_visited_nodes', 'max_nodes'), ('max_bytes', 'max_bytes')]:
            limits[key] = min(limits[key], self.route['limits'][bound])
        gauge, = self.bp['metrics']
        self.values = {gauge['id']: gauge['initial']}
        self.inputs = {k: self.slots[k] for k in INPUTS}

    def export(self):
        rule, = self.bp['rules']
        effect, = rule['effects']
        if (rule['trigger'] != dict(kind='frame', projection=self.plan['id']) or
                effect['append_to'] != self.slots['records'] or rule['writes'] != [effect['append_to']] or
                self.arb['tie_breaker'] != 'permitted_features' or set(SOURCES) != set(self.inputs)):
            raise ValueError('unsupported batch effect')
        scopes = {s['id']: self.ir['scope_blueprints'][s['blueprint']] for s in self.ir['meta_topology']['scopes']}
        inlets = {s['id']: s.get('projection') for s in self.bp['slots']}
        if len(self.routes) != 32 or len({r['source'] for r in self.routes}) != 32 or len(self.access.routes) != 32:
            raise ValueError('expected 32 independent routes')
        for route in self.routes:
            if (any(route[k] != self.route[k] for k in ('target', 'projection', 'limits', 'channel', 'valid_while'))
                    or scopes[route['source']]['projections'] != scopes[self.source]['projections']
                    or inlets[route['inlet']] != self.plan['id']
                    or (route['out_grant'], route['in_grant']) not in self.access.routes):
                raise ValueError('mixed batch bindings')
        allowed = self.plan['levels'][0]['fields']
        slots = {s['id']: s for s in self.bp['slots'] if s['id'] in allowed}
        window = dict(op='window', plans=[self.plan], slots=slots, held=[], values=self.values,
                      capacity=self.values[self.arb['capacity_metric']],
                      **{k: self.arb[k] for k in ('mode', 'score_ast', 'policy')})
        return dict(artifact=self.ir['artifact_digest'], inputs=self.inputs, boundary='accepted_batch', window=window,
                    sources=SOURCES, effect=dict(guard_ast=rule['guard_ast'], **effect))

    def lower(self, frame):
        if frame.keys() != self.inputs.keys() or any(type(v) is not bool for v in frame.values()):
            raise ValueError('invalid projected fields')
        return {self.inputs[k]: v for k, v in frame.items()}

    def evaluate(self, frames):
        if not frames:
            raise ValueError('missing required projection')
        return projection.window(self.bp, self.arb['id'], self.values, [],
                                 [(self.plan, self.lower(f), {}) for f in frames])


class PrecisionPlanTest(PrecisionFixture, unittest.TestCase):
    def test_compiled_slice_matches_native_fixture(self):
        self.assertEqual(canonical.canonical_bytes(self.export()),
                         canonical.canonical_bytes(canonical.loads(FIXTURE.read_bytes())))
        self.assertEqual(self.route['projection'], self.plan['id'])
        self.assertEqual(self.arb['tie_breaker'], 'permitted_features')

    def test_every_single_and_pair_matches_independent_oracle(self):
        rows = [dict(zip(INPUTS, bits)) for bits in product((False, True), repeat=4)]
        for n in (1, 2):
            for frames in product(rows, repeat=n):
                expected = independent(frames)
                self.assertEqual(canonical.canonical_bytes(self.evaluate(frames)), canonical.canonical_bytes(expected))
                reports = [(self.plan, self.lower(f), 'l0') for f in frames]
                self.assertEqual(reference.multi_slot(self.arb, 1, [], reports), expected)

    def test_exact_budget_and_closed_inputs(self):
        hit = dict.fromkeys(INPUTS, True)
        miss = dict(hit, clear=False)
        for frames in ([hit] * 32, [miss] * 31 + [hit], [miss] * 32):
            self.assertEqual(self.evaluate(frames), independent(frames))
        for bad in ([], [miss] * 32 + [hit], [hit, dict(hit, left=1)], [dict(hit, origin='actor')], [{}]):
            for run in (self.evaluate, independent):
                with self.assertRaises(ValueError):
                    run(bad)

    def test_projected_bytes_are_charged_only_after_eligibility(self):
        hit = dict.fromkeys(INPUTS, True)
        miss = dict(hit, right=False)
        size = len(canonical.canonical_bytes({'f3': True}))
        self.plan['limits']['max_bytes'] = size
        self.assertEqual(self.evaluate([hit]), independent([hit]))
        self.plan['limits']['max_bytes'] -= 1
        self.assertEqual(self.evaluate([miss]), independent([miss]))
        with self.assertRaises(ValueError):
            self.evaluate([hit])

    def test_latest_source_is_not_a_batch_and_route_requires_live_grants(self):
        rt = Runtime(self.ir, lambda: self.access)
        hit = dict.fromkeys(INPUTS, True)
        miss = dict(hit, left=False)
        assign = dict(op='assign', scope=self.source, fields=self.lower(hit))
        window = dict(op='window', scope=self.target, routes=[0], arbitration=self.arb['id'])
        rt.commit([assign, dict(assign, fields=self.lower(miss)), window], expected_revision=0)
        self.assertFalse(self.rows(rt))
        self.assertTrue(self.evaluate([hit, miss])['accepted'])
        rt.commit([assign, window, window], expected_revision=1)
        self.assertEqual([r['result'] for r in self.rows(rt)], [{'f3': True}] * 2)
        self.assertEqual(len(self.evaluate([hit, hit])['accepted']), 1)
        before = rt.view(self.target)
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            rt.commit([assign, window], expected_revision=2)
        self.assertEqual(rt.view(self.target), before)
