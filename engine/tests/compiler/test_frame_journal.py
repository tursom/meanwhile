"""Admission, projection and transaction boundaries for deterministic frame effects."""

from copy import deepcopy
import unittest

from compiler import VerifierError, errors, verify
from compiler.verifier import FRAME_JOURNAL_VERSION, VERSION
from runtime import Access, Runtime

from .test_compilation import approve, compile_fixture
from .test_graph_expressiveness import declarations
from .test_verifier import stamp


class FrameFixture:
    preset = 'automatic'
    version = FRAME_JOURNAL_VERSION

    def setUp(self):
        self.story, self.package = declarations()
        self.story['entities'][1]['preset'] = f'probe.{self.preset}'
        self.rule = next(r for r in self.package['rules'] if r['id'] == self.rule_name)
        self.effect = self.rule['effects'][0]
        self.levels = self.package['projections'][1]['lod_levels']

    def compile(self, *, levels=frozenset()):
        self.ir, report = compile_fixture(self.story, [self.package], levels=levels)
        self.assertEqual(self.ir['ir_version'], self.version)
        if not levels:
            self.assertFalse(report['contracts'])
        observer = report['instances']['observer']
        self.bp = observer['blueprint']
        self.source = report['instances']['source']['scope']
        self.target, self.f = observer['scope'], observer['slots']
        meta = self.ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        routes = [i for i, r in enumerate(meta['routes']) if r['target'] == self.target]
        grants = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'] if r['target'] == self.target)
        self.access = Access(approve(self.ir), refs, refs, grants)
        self.window = dict(scope=self.target, op='window', arbitration='a0', routes=routes)
        return report

    def runtime(self):
        initial = {self.target: {'selections': {self.f['previous']: {'edge': 'unchanged'}}}}
        return Runtime(self.ir, lambda: self.access, initial=initial)

    def sample(self, violet, visible=True, red=6):
        values = {self.f['violet']: violet, self.f['visible']: visible, self.f['red']: red}
        return [dict(op='assign', scope=self.source, fields=values), self.window]

    def second_source(self):
        self.story['world_scopes'].append(dict(id='second', kind='probe.Sensor'))
        self.story['wiring'].append(dict(self.story['wiring'][1], from_scope='second',
                                         to_entity_slots=['observer.second_in']))
        self.package['presets'][self.receiver]['capability_requests'].append(
            dict(slot='second_in', action='INGEST', projection='limited'))
        self.package['metrics'][0]['max'] = 2


class FrameJournalTest(FrameFixture, unittest.TestCase):
    rule_name = 'retain'
    receiver = 'observer'

    def test_legacy_profile_when_only_unused_preset_declares_append(self):
        self.story['entities'][1]['preset'] = 'probe.observer'
        ir, _ = compile_fixture(self.story, [self.package])
        self.assertEqual(ir['ir_version'], VERSION)
        ir['ir_version'] = FRAME_JOURNAL_VERSION
        with self.assertRaisesRegex(VerifierError, '/ir_version'):
            verify(stamp(ir), approve(ir))

    def test_rejects_invalid_source_even_when_preset_unused(self):
        self.story['entities'][1]['preset'] = 'probe.observer'
        for patch in [dict(fields=[]), dict(fields=['violet', 'violet']), dict(fields=['visible']),
                      dict(fields=['claim']), dict(append_to='previous'), dict(max_entries=0),
                      dict(max_entries=True), dict(task='record')]:
            package = deepcopy(self.package)
            package['rules'][1]['effects'][0].update(patch)
            with self.subTest(patch=patch), self.assertRaises(VerifierError):
                compile_fixture(self.story, [package])
        self.rule['trigger'] = dict(kind='explicit')
        with self.assertRaisesRegex(VerifierError, 'requires a frame'):
            self.compile()

    def test_independent_verification_rechecks_restamped_ir(self):
        self.compile()
        for case in ('version', 'hidden', 'nonjournal', 'writes', 'reads', 'alias', 'duplicate', 'explicit'):
            ir = deepcopy(self.ir)
            rule = ir['scope_blueprints'][self.bp]['rules'][-1]
            effect, = rule['effects']
            if case == 'version':
                ir['ir_version'] = VERSION
            elif case == 'hidden':
                # This is a dependency of eligibility, but not in the delivered frame.
                effect['fields'] = [self.f['visible']]
            elif case == 'nonjournal':
                effect['append_to'] = self.f['previous']
            elif case == 'alias':
                effect['append_to'] = 'other:slot'
            elif case == 'duplicate':
                rule['effects'].append(deepcopy(effect))
            elif case == 'explicit':
                rule.update(trigger={'kind': 'explicit'}, guard_ast=True)
            else:
                rule[case].remove(self.f['observations'])
            stamp(ir)
            with self.subTest(case=case), self.assertRaises(VerifierError):
                verify(ir, approve(ir))

    def test_one_writer_per_automatic_journal(self):
        self.package['rules'].append(dict(self.rule, id='second'))
        self.package['presets']['automatic']['add_rules'].append('second')
        with self.assertRaisesRegex(VerifierError, 'duplicate journal writer'):
            self.compile()
        self.package['presets']['automatic']['add_rules'].pop()
        self.package['presets']['automatic']['add_tasks'] = ['record']
        with self.assertRaisesRegex(VerifierError, 'cannot also be written by a task'):
            compile_fixture(self.story, [self.package])

    def test_guard_empty_and_downgraded_windows_retain_only_common_fields(self):
        self.levels.insert(0, dict(name='full', cost=2, fields=['violet', 'red']))
        self.package['metrics'][0]['max'] = 2
        self.package['arbitrations'][0].update(mode='single_focus_preempt', request=2, release_to=0)
        self.compile()
        rt = self.runtime()
        batch = self.sample(0) + self.sample(3, visible=False) + self.sample(4)
        before = rt.view(self.target)
        trial = rt.preview(batch)
        self.assertEqual(rt.view(self.target), before)
        actual = rt.commit(batch, expected_revision=0)
        self.assertEqual(actual['events'], trial['events'])
        self.assertEqual(sum('append_to' in e for e in actual['events']), 1)
        entry, = rt.view(self.target)['journals'][self.f['observations']]
        self.assertEqual(entry['result'], {self.f['violet']: 4})
        self.effect['fields'].append('red')
        with self.assertRaisesRegex(VerifierError, 'absent from frame'):
            self.compile()

    def test_boolean_false_and_zero_are_values_not_missing(self):
        self.rule['guard_expr'] = True
        self.package['projections'][1].pop('eligibility_expr')
        self.levels[0]['fields'].extend(['red', 'visible'])
        self.effect['fields'] = ['visible', 'violet']
        self.compile()
        views = []
        for red in (1, 99):
            rt = self.runtime()
            rt.commit(self.sample(0, visible=False, red=red), expected_revision=0)
            journal = rt.view(self.target)['journals'][self.f['observations']]
            result = journal[0]['result']
            self.assertEqual(set(result), {self.f['visible'], self.f['violet']})
            self.assertIs(result[self.f['visible']], False)
            self.assertIs(type(result[self.f['violet']]), int)
            self.assertEqual(result[self.f['violet']], 0)
            views.append(journal)
        self.assertEqual(*views)

    def test_only_winners_append_in_arbitration_order_including_ties(self):
        self.second_source()
        report = self.compile()
        second = report['instances']['second']['scope']
        capacity = report['instances']['observer']['metrics']['capacity']
        for count, other, expected in [(1, 4, [4]), (2, 4, [4, 2]), (2, 2, [2, 2])]:
            rt = self.runtime()
            first, window = self.sample(2)
            batch = [dict(op='gauge', scope=self.target, metric=capacity, value=count),
                     first, dict(self.sample(other)[0], scope=second), window]
            rt.commit(batch, expected_revision=0)
            rows = rt.view(self.target)['journals'][self.f['observations']]
            self.assertEqual([r['result'][self.f['violet']] for r in rows], expected)

    def test_static_and_cumulative_budgets_and_capacity_are_atomic(self):
        report = self.compile()
        cap = report['budget']['max_cascade_steps']
        # Command, one route, two rules, two effects, one copied field.
        self.assertEqual(cap, 7)
        for key, value in [('max_cascade_steps', cap - 1), ('max_journal_entries', 3)]:
            trust = approve(self.ir)
            trust.limits[key] = value
            with self.subTest(key=key), self.assertRaises(VerifierError) as caught:
                verify(self.ir, trust)
            self.assertEqual(caught.exception.code, errors.E_BUDGET_EXCEEDED)
        self.access.trust.limits['max_cascade_steps'] = cap + 1
        rt = self.runtime()
        batch = self.sample(3)
        rt.commit(batch, expected_revision=0)
        before = rt.view(self.target)
        with self.assertRaisesRegex(ValueError, 'batch budget exceeded'):
            rt.commit(batch * 2, expected_revision=1)
        self.assertEqual(rt.view(self.target), before)
        self.effect['max_entries'] = 1
        self.compile()
        rt = self.runtime()
        before = rt.view(self.target)
        with self.assertRaisesRegex(ValueError, 'journal full'):
            rt.commit(batch * 2, expected_revision=0)
        self.assertEqual(rt.view(self.target), before)
        self.assertEqual(rt.view(self.source)['fields'], {})
        self.rule['limits'] = dict(max_steps=1)
        with self.assertRaises(VerifierError) as caught:
            self.compile()
        self.assertEqual(caught.exception.code, errors.E_BUDGET_EXCEEDED)
