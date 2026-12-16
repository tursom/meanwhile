"""Can an admitted observation and its source be one conditional contribution?"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from runtime import Conflict, Runtime
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from runtime.reducers import record_contributions

from .test_reception_rules import ReceptionFixture, SourcePrograms, declarations


class ConditionalReductionTest(SourcePrograms, ReceptionFixture, unittest.TestCase):
    def setUp(self):
        self.configure()

    def configure(self, *, ordered=False):
        story, package = declarations()
        # Issued by a trusted ingress for this receiver, not an action ID or a world serial.
        package['slots'].append(dict(id='ticket', kind='Integer', min=0, max=100))
        package['projections'][0]['lod_levels'][0]['fields'].append('ticket')
        rule = package['rules'][0]
        rule['effects'][0]['fields'].append('ticket')
        if ordered:
            package['slots'].append(dict(id='last', kind='Integer', min=0, max=100))
            package['metrics'].append(dict(id='high', type='Derived', target='Source', fields=['last'],
                                           expr='last', states=[[0, 100, 'valid']]))
            package['presets']['observer']['attach_metrics'].append('high')
            rule['guard_expr'] = 'before != after and ticket > high'
            rule['effects'].append(dict(bind='last', from_field='ticket'))
        self.compile(story, package)

    def sample(self, ticket, label='same', **options):
        commands = self.frame(label, **options)
        commands[0]['fields'][self.slots['ticket']] = ticket
        return commands

    def tickets(self, rt):
        return [r['result'][self.slots['ticket']] for r in self.rows(rt)]

    def test_guard_and_bind_only_work_for_strictly_ordered_input(self):
        self.configure(ordered=True)
        initial = {self.target: dict(fields={self.slots['last']: 0})}
        rt = Runtime(self.ir, lambda: self.access, initial=initial)
        rt.commit(self.sample(1, sight=False) + self.sample(2, before=1), expected_revision=0)
        self.assertEqual(self.tickets(rt), [])
        self.assertEqual(rt.view(self.target)['fields'][self.slots['last']], 0)
        batch = self.sample(1) + self.sample(1) + self.sample(3)
        rt.commit(batch, expected_revision=1)
        self.assertEqual(self.tickets(rt), [1, 3])
        rt.commit(self.sample(2) + self.sample(3, 'conflict'), expected_revision=2)
        # A late first delivery and a conflicting replay are both silently dropped.
        self.assertEqual(self.tickets(rt), [1, 3])

    def contribution(self, fields):
        token = fields[self.slots['ticket']]
        identity = dict(scope=self.scope, target=self.scope, slot=self.slots['records'],
                        source=dict(receipt=f'local{token}'), event='observed',
                        rule=dict(id='admit', version=1), site='inlet')
        return dict(identity=identity, payload=fields)

    def test_static_aggregate_does_not_gate_window_or_share_ledgers_by_identity(self):
        record = self.contribution({self.slots['ticket']: 1})
        spec = dict(op='aggregate', records=[dict(record, payload=1)], reducer='sum',
                    options={}, max_records=16, max_bytes=8192)
        rt = Runtime(self.ir, lambda: self.access, programs={self.target: {'auto': spec, 'manual': spec}})
        claim = dict(op='program', name='auto', scope=self.target)
        events = rt.commit(self.sample(1, sight=False) + [claim], expected_revision=0)['events']
        self.assertEqual(events[-1]['result']['added'], 1)
        self.assertFalse(self.rows(rt))
        events = rt.commit(self.sample(1) + [claim, dict(claim, name='manual')], expected_revision=1)['events']
        self.assertEqual([e['result']['added'] for e in events if 'program' in e], [0, 1])
        self.assertEqual(self.tickets(rt), [1])

    def start(self, **options):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / 'reception.db'
        self.store = ProgramStore(self.path)
        self.addCleanup(self.store.close)
        return PersistentRuntime.create(self.ir, lambda: self.access, self.store, **options)

    def prepare(self, rt, commands, *, maximum=16, linked=False):
        # Experimental trusted host: the bounded journal itself carries the receipt.
        # No parallel ledger write. Validate only actual post-guard rows, not the offers.
        def check(read):
            local = read(self.target)
            rows = local.get('journals', {}).get(self.slots['records'], [])
            records = [self.contribution(row['result']) for row in rows]
            result = record_contributions({}, records, max_records=maximum)
            if len(result['accepted']) != len(rows):
                raise ValueError('duplicate delivery')
            if linked:
                # Only one preapproved local fact in this experiment. Compare the
                # actual binding, not the number of rows, or another ticket can claim it.
                graph = local['selections'][self.slots['sources']]['graph']
                links = [(e['source']['id'], e['target']['id']) for e in graph['edges']]
                tickets = [r['result'][self.slots['ticket']] for r in rows]
                if (tickets, links) not in [([], []), ([1], [('fact', 'automatic')])]:
                    raise ValueError('inconsistent delivery relation')
            return dict(count=len(rows))

        return rt.prepare_turn(commands, expected_revision=rt.revision, host=None, project=check)

    def deliver(self, rt, commands, **options):
        revision = rt.revision
        prepared = self.prepare(rt, commands, **options)
        prepared.project()
        prepared.publish(self.store, rt.branch, revision)

    def test_candidate_guard_rejects_replay_without_losing_late_first_delivery(self):
        rt = self.start()
        self.deliver(rt, self.sample(1, sight=False) + self.sample(2, before=1))
        self.assertFalse(self.rows(rt))
        self.deliver(rt, self.sample(1) + self.sample(3))
        self.deliver(rt, self.sample(2))
        self.assertEqual(self.tickets(rt), [1, 3, 2])
        before = self.store.load('main')
        for commands, error in [(self.sample(1), 'duplicate delivery'),
                                (self.sample(4) + self.sample(2, 'changed'), 'conflicting contribution replay'),
                                (self.sample(4) + self.sample(4), 'duplicate delivery')]:
            with self.assertRaisesRegex(ValueError, error):
                self.deliver(rt, commands)
            self.assertEqual(self.store.load('main'), before)
        with self.assertRaisesRegex(ValueError, 'retention limit'):
            self.deliver(rt, self.sample(4), maximum=3)
        self.assertEqual(self.store.load('main'), before)
        self.deliver(rt, self.sample(4))
        self.assertEqual(self.tickets(rt), [1, 3, 2, 4])

    def test_projection_guard_is_a_host_obligation_not_an_engine_invariant(self):
        rt = self.start()
        self.deliver(rt, self.sample(1))
        with self.assertRaisesRegex(ValueError, 'duplicate delivery'):
            self.deliver(rt, self.sample(1))
        # A caller bypassing project() can still publish the same candidate.
        prepared = self.prepare(rt, self.sample(1))
        prepared.publish(self.store, 'main', rt.revision)
        self.assertEqual(self.tickets(rt), [1, 1])

    def test_checked_fixed_rewrite_and_actual_delivery_publish_together(self):
        initial, programs = self.programs()
        rt = self.start(initial=initial, programs=programs)
        claim = dict(op='program', scope=self.target, name='automatic')
        before = self.store.load('main')
        for commands in (self.sample(1), self.sample(1, sight=False) + [claim],
                         self.sample(1, before=1) + [claim], self.sample(2) + [claim],
                         self.sample(1) + [dict(claim, name='manual')]):
            with self.assertRaisesRegex(ValueError, 'inconsistent delivery relation'):
                self.deliver(rt, commands, linked=True)
            self.assertEqual(self.store.load('main'), before)
        self.deliver(rt, self.sample(1) + [claim], linked=True)
        accepted = self.store.load('main')
        self.assertEqual(self.tickets(rt), [1])
        with self.assertRaisesRegex(ValueError, 'duplicate delivery'):
            self.deliver(rt, self.sample(1) + [claim], linked=True)
        self.assertEqual(self.store.load('main'), accepted)

    def test_reopen_branch_and_stale_publication(self):
        rt = self.start()
        self.deliver(rt, self.sample(1))
        self.store.fork('main', 'side', rt.revision)
        self.store.close()
        self.store = ProgramStore(self.path)
        self.addCleanup(self.store.close)
        rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store)
        side = PersistentRuntime.open(self.ir, lambda: self.access, self.store, 'side')
        for branch in (rt, side):
            with self.assertRaisesRegex(ValueError, 'duplicate delivery'):
                self.deliver(branch, self.sample(1))
        revision = rt.revision
        stale = self.prepare(rt, self.sample(2))
        self.assertEqual(stale.project(), {'count': 2})
        self.assertEqual(self.tickets(rt), [1])
        self.deliver(rt, self.sample(3))
        with self.assertRaises(Conflict):
            stale.publish(self.store, 'main', revision)
        self.deliver(side, self.sample(2))
        self.assertEqual(self.tickets(rt), [1, 3])
        self.assertEqual(self.tickets(side), [1, 2])
