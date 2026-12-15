"""Deterministic assignment from admitted fields, including dependent transitions."""

from copy import deepcopy
from dataclasses import replace
import sqlite3
from types import SimpleNamespace
import unittest

from compiler import VerifierError, errors, verify
from compiler.verifier import FRAME_BIND_VERSION, FRAME_JOURNAL_VERSION
from runtime import Runtime
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore
from runtime.tasks import BarrierPending, Contract

from .test_compilation import approve, compile_fixture
from .test_frame_journal import FrameFixture
from .test_graph_expressiveness import copy_reading
from .test_verifier import stamp


class FrameBindingTest(FrameFixture, unittest.TestCase):
    preset = receiver = 'tracked'
    rule_name = 'track'
    version = FRAME_BIND_VERSION

    def seeded(self, **values):
        fields = {self.f[key]: value for key, value in values.items()}
        previous = dict(details='visible', summary='summary', edge='link')
        initial = {self.target: dict(fields=fields, selections={self.f['previous']: previous})}
        return Runtime(self.ir, lambda: self.access, initial=initial)

    def test_only_accepted_rows_update_and_first_value_has_no_prior(self):
        self.compile()
        for seed in ({}, {'latest': 0}):
            rt = self.seeded(**seed)
            before = rt.view(self.target)
            batch = self.sample(4) + self.sample(4) + self.sample(2, visible=False)
            trial = rt.preview(batch)
            self.assertIsNone(trial['pending'])
            self.assertEqual(rt.view(self.target), before)
            actual = rt.commit(batch, expected_revision=0)
            self.assertEqual(actual['events'], trial['events'])
            self.assertEqual(sum('transform' in e for e in actual['events']), int(bool(seed)))
            view = rt.view(self.target)
            self.assertEqual(view['fields'], {self.f['latest']: 4})
            self.assertEqual(view['windows']['a0']['accepted'], [])
            self.assertEqual(len(view['journals'][self.f['observations']]), 2)

    def test_pre_item_guards_and_arbitration_order(self):
        self.second_source()
        # The journal reads the previous band, not a half-committed value from track.
        self.package['rules'][1]['guard_expr'] = 'band >= 3'
        report = self.compile()
        second = report['instances']['second']['scope']
        capacity = report['instances']['observer']['metrics']['capacity']
        for count in (1, 2):
            rt = self.seeded(latest=0)
            one, window = self.sample(2)
            two = dict(self.sample(4)[0], scope=second)
            batch = [dict(op='gauge', scope=self.target, metric=capacity, value=count), one, two, window]
            rt.commit(batch, expected_revision=0)
            view = rt.view(self.target)
            self.assertEqual(view['fields'][self.f['latest']], 4 if count == 1 else 2)
            self.assertNotIn('details', view['selections'][self.f['previous']])
            if count == 1:
                self.assertNotIn('journals', view)
            else:
                entry, = view['journals'][self.f['observations']]
                self.assertEqual(entry['result'], {self.f['violet']: 2})

    def test_simultaneous_tuple_no_transient_crossing(self):
        self.levels[0]['fields'].append('red')
        self.package['slots'].append(dict(id='other', kind='Integer', min=0, max=100))
        self.package['metrics'][1].update(fields=['latest', 'other'], expr='max(0, latest - other)')
        self.package['rules'].append(dict(id='pair', trigger=self.rule['trigger'],
                                          effects=[dict(bind='other', from_field='red')]))
        self.package['presets']['tracked']['attach_rules'].append('pair')
        self.compile()
        rt = self.seeded(latest=0, other=0)
        result = rt.commit(self.sample(4, red=4), expected_revision=0)
        self.assertFalse(any('transform' in e for e in result['events']))
        self.assertEqual(rt.view(self.target)['fields'], {self.f['latest']: 4, self.f['other']: 4})
        result = rt.commit(self.sample(4, red=0), expected_revision=1)
        self.assertEqual(sum('transform' in e for e in result['events']), 1)

    def test_guard_false_zero_and_boolean_false(self):
        self.rule['guard_expr'] = 'violet <= 2'
        self.package['projections'][1].pop('eligibility_expr')
        self.levels[0]['fields'].append('visible')
        self.package['slots'].append(dict(id='seen', kind='Boolean'))
        self.rule['effects'].append(dict(bind='seen', from_field='visible'))
        self.compile()
        rt = self.seeded(latest=2, seen=True)
        rt.commit(self.sample(0, visible=False) + self.sample(4), expected_revision=0)
        fields = rt.view(self.target)['fields']
        self.assertIs(fields[self.f['seen']], False)
        self.assertIs(type(fields[self.f['latest']]), int)
        self.assertEqual(fields[self.f['latest']], 0)

    def test_bound_slot_cannot_be_overridden_and_failures_are_atomic(self):
        self.compile()
        rt = self.seeded(latest=0)
        before = rt.view(self.target)
        override = dict(op='assign', scope=self.target, fields={self.f['latest']: 7})
        with self.assertRaisesRegex(ValueError, 'frame-owned'):
            rt.commit(self.sample(4) + [override], expected_revision=0)
        self.assertEqual(rt.view(self.target), before)
        self.assertEqual(rt.view(self.source)['fields'], {})
        rt = Runtime(self.ir, lambda: self.access, initial={self.target: {'fields': {self.f['latest']: 0}}})
        with self.assertRaisesRegex(ValueError, 'unbound transform selection'):
            rt.commit(self.sample(4), expected_revision=0)
        self.assertEqual(rt.revision, 0)
        self.assertNotIn('journals', rt.view(self.target))

    def test_derived_transition_budget_and_tampered_ir(self):
        report = self.compile()
        self.assertEqual(report['budget']['max_cascade_steps'], 9)
        trust = approve(self.ir)
        trust.limits['max_cascade_steps'] = 8
        with self.assertRaises(VerifierError) as caught:
            verify(self.ir, trust)
        self.assertEqual(caught.exception.code, errors.E_BUDGET_EXCEEDED)
        for case in ('version', 'guard_only', 'target', 'duplicate', 'narrow', 'unit', 'writes', 'reads', 'trigger'):
            ir = deepcopy(self.ir)
            bp = ir['scope_blueprints'][self.bp]
            rule = bp['rules'][0]
            effect, = rule['effects']
            slot = next(s for s in bp['slots'] if s['id'] == self.f['latest'])
            if case == 'version':
                ir['ir_version'] = FRAME_JOURNAL_VERSION
            elif case == 'guard_only':
                effect['from_field'] = self.f['red']
            elif case == 'target':
                effect['bind'] = self.f['claim']
            elif case == 'duplicate':
                rule['effects'].append(deepcopy(effect))
            elif case == 'narrow':
                slot['max'] = 50
            elif case == 'unit':
                slot['unit'] = 'seconds'
            elif case == 'trigger':
                rule['trigger'] = {'kind': 'explicit'}
            else:
                rule[case].remove(self.f['latest'])
            stamp(ir)
            with self.subTest(case=case), self.assertRaises(VerifierError):
                verify(ir, approve(ir))

    def test_source_restrictions_and_single_writer(self):
        for patch in (dict(bind='observations'), dict(bind='visible'), dict(from_field='claim'),
                      dict(from_field='visible'), dict(bind='other.slot')):
            package = deepcopy(self.package)
            package['rules'][2]['effects'][0].update(patch)
            with self.subTest(patch=patch), self.assertRaises(VerifierError):
                compile_fixture(self.story, [package])
        self.levels.insert(0, dict(name='full', fields=['red', 'violet'], cost=2))
        self.effect['from_field'] = 'red'
        with self.assertRaisesRegex(VerifierError, 'absent from frame'):
            self.compile()
        self.effect['from_field'] = 'violet'
        self.package['rules'][1]['effects'].append(self.effect)
        with self.assertRaisesRegex(VerifierError, 'duplicate scalar writer'):
            self.compile()

    def test_same_window_deferred_task_blocks_binding_and_revocation_stops_publish(self):
        receiver = self.package['presets']['tracked']
        receiver['attach_rules'].remove('retain')
        receiver['attach_tasks'] = ['record']
        report = self.compile(levels=frozenset({'isolated'}))
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        contracts = {slot: Contract(ref, copy_reading) for ref, slot in report['contracts'].items()}
        rt = PersistentRuntime.create(self.ir, lambda: self.access, TimelineStore(db), contracts=contracts)
        before = rt.view(self.target)
        with self.assertRaises(BarrierPending):
            rt.commit(self.sample(2), expected_revision=0, defer=True)
        self.assertEqual(rt.view(self.target), before)
        host = SimpleNamespace(infer=lambda e: {'evidence': [e['payload']['stimuli'][0]['alias']]})
        publish = rt.prepare(self.sample(2), expected_revision=0, host=host)
        access = self.access
        self.access = replace(access, routes=frozenset())
        with self.assertRaises(PermissionError):
            publish(rt.store, 'main', 0)
        self.assertEqual(rt.view(self.target), before)
        self.access = access
        rt.commit(self.sample(2), expected_revision=0, host=host)
        self.assertEqual(rt.view(self.target)['fields'], {self.f['latest']: 2})
