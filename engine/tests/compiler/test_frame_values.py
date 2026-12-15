"""P0 probes: what a receiver can retain without a new IR effect or a model."""

from dataclasses import replace
import sqlite3
from types import SimpleNamespace
import unittest

from compiler import VerifierError, errors, schema
from runtime import Access, Conflict, Runtime, SemanticRequired
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore
from runtime.tasks import Contract

from .test_compilation import approve, compile_fixture
from .test_graph_expressiveness import copy_reading, declarations


class FrameValuesTest(unittest.TestCase):
    def load(self, *, recording=False, downgrade=False):
        story, package = declarations()
        if recording:
            story['entities'][1]['preset'] = 'probe.recording'
        if downgrade:
            package['projections'][1]['lod_levels'].insert(0, dict(name='full', cost=2, fields=['violet', 'red']))
            package['metrics'][0].update(max=2)
            package['arbitrations'][0].update(mode='single_focus_preempt', request=2, release_to=0)
        # Give the local copy a separate slot. Only the projected violet value can
        # serve as input, not a same-named field in the receiving scope.
        package['slots'].append(dict(id='last', kind='Integer', min=0, max=100))
        package['metrics'].append(dict(id='level', type='Derived', target='Summary',
                                       expr='last', fields=['last'], states=[[3, 100, 'high'], [0, 2, 'low']]))
        receiver = package['presets']['observer']
        receiver['attach_metrics'].append('level')
        receiver['attach_rules'] = []
        package['transforms'][0]['trigger_transition'] = {'metric': 'level', 'from': 'low', 'to': 'high'}
        self.ir, report = compile_fixture(story, [package])
        names = report['instances']
        self.source = names['source']['scope']
        self.target = names['observer']['scope']
        self.slots = names['observer']['slots']
        self.level = names['observer']['metrics']['level']
        self.capacity = names['observer']['metrics']['capacity']
        self.last = self.slots['last']
        self.previous = self.slots['previous']
        self.journal = self.slots['observations']
        self.seed = {self.target: dict(fields={self.last: 0}, selections={self.previous: {
            'details': 'old detail', 'summary': 'old summary', 'edge': 'old link'}})}
        meta = self.ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        route, = [i for i, r in enumerate(meta['routes']) if r['target'] == self.target]
        wire = meta['routes'][route]
        self.access = Access(approve(self.ir), refs, refs, frozenset({(wire['out_grant'], wire['in_grant'])}))
        self.window = dict(op='window', scope=self.target, arbitration='a0', routes=[route])
        self.contracts = {slot: Contract(ref, copy_reading) for ref, slot in report['contracts'].items()}

    def runtime(self, **options):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        return PersistentRuntime.create(self.ir, lambda: self.access, TimelineStore(db),
                                        initial=self.seed, contracts=self.contracts, **options)

    def sample(self, value, visible=True, red=6):
        fields = {self.slots['violet']: value, self.slots['red']: red, self.slots['visible']: visible}
        return [dict(op='assign', scope=self.source, fields=fields), self.window]

    def test_window_replacement_is_not_last_successful_sample(self):
        self.load()
        rt = self.runtime()
        first = rt.commit(self.sample(4), expected_revision=0)
        rt.commit(self.sample(2, visible=False), expected_revision=1)
        current = rt.view(self.target)
        prior = rt.view(self.target, head=first['head'])
        accepted, = prior['windows']['a0']['accepted']
        self.assertEqual(accepted['fields'], {self.slots['violet']: 4})
        self.assertEqual(current['windows']['a0']['accepted'], [])
        for view in (prior, current):
            self.assertEqual(view['fields'], {self.last: 0})
            self.assertEqual(view['metrics'][self.level], 0)
            self.assertIn('details', view['selections'][self.previous])

    def test_trusted_host_can_copy_scalars_and_preserve_intermediate_transitions(self):
        self.load()
        for copy_each in (False, True):
            rt = self.runtime()
            samples = [self.sample(2), self.sample(4), self.sample(2), self.sample(7, visible=False)]
            commands = [command for sample in samples for command in sample]
            trial = rt.preview(commands)
            self.assertIsNone(trial['pending'])
            windows = [row['result'] for row in trial['events']]
            self.assertEqual(len(windows), 4)
            writes = []
            plan = []
            for sample, window in zip(samples, windows, strict=True):
                plan.extend(sample)
                for report in window['accepted']:
                    value = report['fields'][self.slots['violet']]
                    writes.append(dict(op='assign', scope=self.target, fields={self.last: value}))
                    if copy_each:
                        plan.append(writes[-1])
            if not copy_each:
                plan.append(writes[-1])
            # This fixture's scoring and eligibility are independent of the destination.
            verified = rt.preview(plan)
            self.assertEqual([e['result'] for e in verified['events'] if 'arbitration' in e], windows)
            receipt = rt.commit(plan, expected_revision=trial['revision'])
            self.assertEqual(receipt['events'], verified['events'])
            self.assertEqual(receipt['queued'], 0)
            result = rt.view(self.target)
            self.assertEqual(result['fields'], {self.last: 2})
            self.assertEqual(result['metrics'][self.level], 2)
            self.assertEqual(result['windows']['a0']['accepted'], [])
            self.assertEqual('details' in result['selections'][self.previous], not copy_each)
            self.assertNotIn('journals', result)

    def test_first_assignment_with_no_prior_is_not_a_crossing_from_zero(self):
        self.load()
        for initialized in (True, False):
            if not initialized:
                del self.seed[self.target]['fields']
            rt = self.runtime()
            self.assertEqual(self.level in rt.view(self.target)['metrics'], initialized)
            rt.commit([dict(op='assign', scope=self.target, fields={self.last: 4})], expected_revision=0)
            view = rt.view(self.target)
            self.assertEqual(view['metrics'][self.level], 4)
            self.assertEqual('details' in view['selections'][self.previous], not initialized)

    def test_downgraded_frame_is_the_only_evidence_for_append(self):
        self.load(recording=True, downgrade=True)
        rt = self.runtime()
        for capacity, expected in [(1, {self.slots['violet']: 4}),
                                   (2, {self.slots['violet']: 4, self.slots['red']: 9})]:
            plan = [dict(op='gauge', scope=self.target, metric=self.capacity, value=capacity)]
            plan.extend(self.sample(4, red=9))
            # Capture the pending contract's inputs, without invoking a reducer or provider.
            branch = rt.fork(f'cap{capacity}', expected_revision=rt.revision)
            branch.commit(plan, expected_revision=branch.revision, defer=True)
            sample, = branch.view(self.target)['windows']['a0']['samples']
            self.assertEqual(sample['fields'], expected)
            envelope, = branch.dispatch()
            self.assertCountEqual([item['value'] for item in envelope['payload']['stimuli']], expected.values())

    def test_preview_does_not_authorize_or_bind_later_scalar_assignment(self):
        self.load()
        rt = self.runtime()
        sample = self.sample(4)
        trial = rt.preview(sample)
        admitted, = trial['events'][0]['result']['accepted']
        write = dict(op='assign', scope=self.target, fields={self.last: admitted['fields'][self.slots['violet']]})
        publish = rt.prepare(sample + [write], expected_revision=0)
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            publish(rt.store, 'main', 0)
        self.assertEqual(rt.revision, 0)
        # An independent local assignment has write authority, not evidence provenance.
        rt.commit([dict(write, fields={self.last: 9})], expected_revision=0)
        self.assertEqual(rt.view(self.target)['fields'][self.last], 9)
        self.assertEqual(rt.view(self.target)['windows'], {})
        with self.assertRaises(Conflict):
            rt.commit([write], expected_revision=trial['revision'])

    def test_copying_into_a_budget_can_change_the_next_window(self):
        self.load()
        rt = self.runtime()
        first, second = self.sample(0), self.sample(4)
        original = rt.preview(first + second)
        zero, = original['events'][0]['result']['accepted']
        self.assertEqual(zero['fields'], {self.slots['violet']: 0})
        change = dict(op='gauge', scope=self.target, metric=self.capacity, value=zero['fields'][self.slots['violet']])
        revised = rt.preview(first + [change] + second)
        self.assertTrue(original['events'][-1]['result']['accepted'])
        self.assertEqual(revised['events'][-1]['result']['accepted'], [])
        self.assertEqual(rt.revision, 0)

    def test_journal_rejects_scalar_assignment_and_unbounded_append(self):
        self.load()
        rt = Runtime(self.ir, lambda: self.access, initial=self.seed)
        for slot in (self.journal, self.previous):
            with self.assertRaisesRegex(ValueError, 'invalid local scalar assignment'):
                rt.commit(self.sample(4) + [dict(op='assign', scope=self.target, fields={slot: 4})],
                          expected_revision=0)
        self.assertEqual(rt.revision, 0)
        self.assertEqual(rt.view(self.target)['windows'], {})
        _, package = declarations()
        package['rules'][0]['effects'] = [dict(append_to='observations')]
        with self.assertRaises(VerifierError) as caught:
            schema.load_package(package)
        self.assertEqual(caught.exception.code, errors.E_INVALID_SCHEMA)
        self.assertIn('/rules/0/effects/0', caught.exception.path)

    def test_fixed_aggregate_contributions_are_not_window_occurrences(self):
        self.load()
        scope, = (s for s in self.ir['meta_topology']['scopes'] if s['id'] == self.target)
        identity = dict(scope=dict(id=self.target, gen=scope['gen']), target=dict(id='meter', gen=1),
                        slot='value', source=dict(id='sensor', gen=1), event='fixed',
                        rule=dict(id='read', version=1), site='input')
        program = dict(op='aggregate', records=[dict(identity=identity, payload=7)], reducer='sum',
                       options={}, max_bytes=4096, max_records=20)
        rt = self.runtime(programs={self.target: {'sum': program}})
        run = dict(op='program', scope=self.target, name='sum')
        result = rt.commit(self.sample(2) + [run] + self.sample(4) + [run], expected_revision=0)
        self.assertEqual([e['result'] for e in result['events'] if 'program' in e],
                         [{'value': 7, 'added': 1}, {'value': 7, 'added': 0}])
        with self.assertRaisesRegex(ValueError, 'invalid command'):
            rt.preview([dict(run, fields={self.slots['violet']: 4})])

    def test_task_append_without_host_distinguishes_pending_from_recorded(self):
        self.load(recording=True)
        rt = self.runtime()
        commands = self.sample(4)
        self.assertEqual(rt.preview(commands)['pending']['execution'], 'isolated')
        with self.assertRaises(SemanticRequired):
            rt.commit(commands, expected_revision=0)
        self.assertEqual(rt.revision, 0)
        queued = rt.commit(commands, expected_revision=0, defer=True)
        self.assertEqual(queued['queued'], 1)
        view = rt.view(self.target)
        self.assertTrue(view['windows']['a0']['accepted'])
        self.assertNotIn('journals', view)

    def test_projected_journal_values_are_independent_of_hidden_source_field(self):
        self.load(recording=True)
        def infer(envelope):
            item, = envelope['payload']['stimuli']
            return {'evidence': [item['alias']]}

        def project(read):
            entries = read(self.target)['journals'][self.journal]
            return dict(readings=[row['result'] for row in entries])

        host = SimpleNamespace(infer=infer, check=lambda ref: SimpleNamespace(execution='isolated'))
        rt = self.runtime()
        for red in (6, 9):
            prepared = rt.prepare_turn(self.sample(4, red=red), expected_revision=0, host=host, project=project)
            try:
                self.assertEqual(prepared.project(), {'readings': [{'violet': 4}]})
            finally:
                prepared.discard()
        self.assertEqual(rt.revision, 0)
