"""CR3: conditional effects at the frame boundary, independent of narration."""

from dataclasses import replace
import unittest

from compiler import canonical
from compiler.verifier import FRAME_BIND_VERSION
from runtime import Conflict, Runtime
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from test_native_facts import say

from .test_frame_journal import FrameFixture
from .test_reception_rules import ReceptionFixture, declarations
from .test_scope_feedback import FeedbackFixture


def policy(slot, rule='r0', **limits):
    return dict(dict(op='frame_contribution', rule=rule, site='admit', version=1,
                     slot=slot, max_records=16, max_bytes=8192), **limits)


class ProtectedFramesTest(ReceptionFixture, unittest.TestCase):
    def bindings(self, **limits):
        spec = policy(self.slots['records'], **limits)
        return {self.target: dict(auto=spec, manual=spec)}

    def sample(self, token, label=None, **options):
        assign, window = self.frame(label or str(token), **options)
        return [assign, dict(window, receipt=f'private{token}')]

    def labels(self, rt):
        return [r['result'][self.slots['label']] for r in self.rows(rt)]

    def test_preview_replay_mixed_batch_and_conflict(self):
        rt = Runtime(self.ir, lambda: self.access, programs=self.bindings())
        batch = [op for i in (1, 3, 2, 1) for op in self.sample(i)]
        preview = rt.preview(batch)
        self.assertFalse(self.rows(rt))
        result = rt.commit(batch, expected_revision=0)
        self.assertEqual(preview['events'], result['events'])
        self.assertEqual(self.labels(rt), ['1', '3', '2'])
        self.assertNotIn('private1', str([preview, result, rt.view(self.target)]))
        self.assertNotIn('contributions', rt.view(self.target))
        for token in (1, 4):
            conflict = self.sample(4) + self.sample(token, 'other')
            with self.assertRaisesRegex(ValueError, 'conflicting contribution'):
                rt.preview(conflict)
            with self.assertRaisesRegex(ValueError, 'conflicting contribution'):
                rt.commit(conflict, expected_revision=1)
            self.assertEqual(self.labels(rt), ['1', '3', '2'])
        rt.commit(self.sample(1) + self.sample(4, '1'), expected_revision=1)
        self.assertEqual(self.labels(rt), ['1', '3', '2', '1'])
        self.assertEqual([r['logical_event'] for r in self.rows(rt)], [f'frame:{n}' for n in range(4)])

    def test_no_claim_on_denial_false_guard_or_capacity_and_no_eviction(self):
        rt = Runtime(self.ir, lambda: self.access, programs=self.bindings(max_records=1))
        zero = dict(op='gauge', scope=self.target, metric='m0', value=0)
        batch = self.sample(1, sight=False) + self.sample(1, before=1) + [zero] + self.sample(1)
        rt.commit(batch, expected_revision=0)
        self.assertEqual(self.labels(rt), [])
        rt.commit([dict(zero, value=1)] + self.sample(1, 'ok'), expected_revision=1)
        rt.commit(self.sample(1, 'ok'), expected_revision=2)
        with self.assertRaisesRegex(ValueError, 'retention limit'):
            rt.commit(self.sample(2), expected_revision=3)
        self.assertEqual(self.labels(rt), ['ok'])
        rt = Runtime(self.ir, lambda: self.access, programs=self.bindings(max_bytes=8))
        with self.assertRaisesRegex(ValueError, 'byte limit'):
            rt.commit(self.sample(1), expected_revision=0)
        self.assertFalse(self.rows(rt))
        self.assertFalse(rt.view(self.source)['fields'])

    def test_no_uncredentialed_window_or_standalone_writer(self):
        rt = Runtime(self.ir, lambda: self.access, programs=self.bindings())
        for batch in (self.frame('missing'), [dict(op='program', scope=self.target, name='manual')]):
            with self.assertRaises(ValueError):
                rt.commit(batch, expected_revision=0)
        with self.assertRaises(ValueError):
            Runtime(self.ir, lambda: self.access).preview(self.sample(1))
        for change in (dict(version=True), dict(site='another'), dict(rule='absent'),
                       dict(slot=self.slots['sources']), dict(max_records=0)):
            table = self.bindings()
            table[self.target]['manual'] = dict(table[self.target]['manual'], **change)
            with self.assertRaises(ValueError):
                Runtime(self.ir, lambda: self.access, programs=table)

    def test_two_receivers_are_independent(self):
        story, package = declarations()
        story['entities'].append(dict(id='second', preset='reception.observer'))
        story['wiring'][0]['to_entity_slots'].append('second.input')
        second = self.compile(story, package)['second']['scope']
        programs = self.bindings()
        programs[second] = programs[self.target]
        rt = Runtime(self.ir, lambda: self.access, programs=programs)
        assign, window = self.sample(1)
        windows = [dict(window, scope=r['target'], routes=[i]) for i, r in enumerate(self.ir['meta_topology']['routes'])]
        rt.commit([assign] + windows * 2, expected_revision=0)
        self.assertEqual(self.labels(rt), ['1'])
        self.assertEqual(rt.view(second)['journals'], rt.view(self.target)['journals'])

    def start(self):
        self.store = ProgramStore()
        self.addCleanup(self.store.close)
        self.rt = PersistentRuntime.create(self.ir, lambda: self.access, self.store, programs=self.bindings())

    def prepare(self, token):
        return self.rt.prepare_turn(self.sample(token), host=None, expected_revision=self.rt.revision,
                                    project=lambda read: self.fail('must not depend on project'))

    def test_publish_and_stage_without_project_and_reopen(self):
        self.start()
        self.prepare(1).publish(self.store, 'main', 0)
        self.prepare(1).publish(self.store, 'main', 1)
        self.assertEqual(self.labels(self.rt), ['1'])
        snap, changed, _, checked = self.prepare(1).stage(self.store, 'main', 2)
        with checked:
            self.assertIn(self.target, changed)
            self.assertEqual(len(snap['state'][self.target]['contributions']['r0']), 1)
        self.assertEqual(self.rt.revision, 2)
        self.assertNotEqual(snap['meta']['programs_cid'], canonical.digest(self.bindings()))
        with self.assertRaises(PermissionError):
            PersistentRuntime.open(self.ir, lambda: self.access, self.store)
        self.store.fork('main', 'side', 2)
        other = PersistentRuntime.open(self.ir, lambda: self.access, self.store, 'side', programs=self.bindings())
        other.commit(self.sample(1) + self.sample(2), expected_revision=other.revision)
        self.assertEqual(self.labels(other), ['1', '2'])
        self.assertEqual(self.labels(self.rt), ['1'])

    def test_modified_candidate_private_write_revocation_and_stale_head(self):
        self.start()
        before = self.store.load('main')
        for key in ('contributions', 'journals'):
            snap, changed, _, checked = self.prepare(1).stage(self.store, 'main', 0)
            snap['state'][self.target][key].clear()
            with self.assertRaises(Conflict), checked:
                self.fail('changed candidate reached external CAS')
            with self.assertRaises(PermissionError):
                self.rt._publish(snap, changed)
        pending = self.prepare(1)
        staged = self.prepare(1).stage(self.store, 'main', 0)[-1]
        full = self.access
        self.access = replace(full, routes=frozenset())
        with self.assertRaises(PermissionError):
            pending.publish(self.store, 'main', 0)
        with self.assertRaises(PermissionError), staged:
            self.fail('revoked candidate reached external CAS')
        self.assertEqual(self.store.load('main'), before)
        self.access = full
        stale = self.prepare(2)
        self.rt.commit(self.sample(1), expected_revision=0)
        with self.assertRaises(Conflict):
            stale.publish(self.store, 'main', 0)
        self.assertEqual(self.labels(self.rt), ['1'])

    def test_raw_store_requires_the_exact_candidate_inside_guard(self):
        self.start()
        snap, changed, _, checked = self.prepare(1).stage(self.store, 'main', 0)

        def publish(meta):
            self.store.publish('main', 0, snap['state'], snap['execution'], meta, changed=changed)

        with self.assertRaises(PermissionError):
            publish(snap['meta'])
        with self.assertRaises(PermissionError):
            publish(dict(snap['meta'], contribution_scopes=[]))
        with checked:
            ledger = snap['state'][self.target].pop('contributions')
            with self.assertRaises(Conflict):
                publish(snap['meta'])
            snap['state'][self.target]['contributions'] = ledger
            publish(snap['meta'])
        self.assertEqual(self.labels(self.rt), ['1'])


class InstrumentTest(FrameFixture, unittest.TestCase):
    preset = receiver = 'tracked'
    rule_name = 'track'
    version = FRAME_BIND_VERSION

    def test_deferred_writers_not_enabled_for_protected_receiver(self):
        receiver = self.package['presets']['tracked']
        receiver['attach_rules'].remove('retain')
        receiver['attach_tasks'] = ['record']
        self.compile(levels=frozenset({'isolated'}))
        rules = self.ir['scope_blueprints'][self.bp]['rules']
        rid, = [r['id'] for r in rules if self.f['latest'] in r['writes']]
        programs = {self.target: dict(track=policy(self.f['latest'], rid))}
        with self.assertRaisesRegex(ValueError, 'semantic tasks'):
            Runtime(self.ir, lambda: self.access, programs=programs)

    def test_alternate_route_does_not_rebind_or_fire_transition(self):
        self.second_source()
        second = self.compile()['instances']['second']['scope']
        programs = {self.target: dict(track=policy(self.f['latest']),
                                      retain=policy(self.f['observations'], 'r1'))}
        previous = dict(details='visible', summary='summary', edge='link')
        initial = {self.target: dict(fields={self.f['latest']: 0}, selections={self.f['previous']: previous})}
        rt = Runtime(self.ir, lambda: self.access, initial=initial, programs=programs)
        high, window = self.sample(4)
        low = self.sample(1)[0]
        windows = {r['source']: dict(window, routes=[i], receipt='first')
                   for i, r in enumerate(self.ir['meta_topology']['routes']) if r['target'] == self.target}
        with self.assertRaisesRegex(ValueError, 'one route'):
            rt.preview([high, dict(window, receipt='first')])
        batch = [high, windows[self.source], low, dict(windows[self.source], receipt='next'),
                 dict(high, scope=second), windows[second]]
        result = rt.commit(batch, expected_revision=0)
        self.assertEqual(sum('transform' in e for e in result['events']), 1)
        view = rt.view(self.target)
        self.assertEqual(view['fields'][self.f['latest']], 1)
        self.assertEqual(len(view['journals'][self.f['observations']]), 2)

    def test_transform_ownership_and_direct_program_conflict(self):
        self.rule['effects'].append(dict(transform='condense'))
        self.compile()
        programs = {self.target: dict(track=policy(self.f['latest']))}
        with self.assertRaises(ValueError):  # The transition also writes this selector.
            Runtime(self.ir, lambda: self.access, programs=programs)
        self.package['presets']['tracked']['attach_rules'].remove('crossing')
        self.compile()
        selector = self.f['previous']
        for kind in ('evolution', 'rewrite'):
            conflict = dict(programs[self.target], other=dict(op=kind, selector=selector))
            with self.assertRaises(ValueError):
                Runtime(self.ir, lambda: self.access, programs={self.target: conflict})
        initial = {self.target: dict(selections={selector: dict(details='raw', summary='sum', edge='link')})}
        rt = Runtime(self.ir, lambda: self.access, initial=initial, programs=programs)
        assign, window = self.sample(4)
        result = rt.commit([assign, dict(window, receipt='a')] * 2, expected_revision=0)
        self.assertEqual(sum('transform' in e for e in result['events']), 1)


class NativeFrameTest(FeedbackFixture, unittest.TestCase):
    def bindings(self):
        return {}, {self.target: dict(heard=policy(self.slots['quotes']))}

    def test_native_repeated_offer_and_muffled_tuple(self):
        # One occurrence, repeated by the trusted adapter before Native CAS.
        channel = self.channel

        class Duplicate:
            sample = channel.sample

            @staticmethod
            def plan(actor, intent, rows):
                assign, gauge, window = channel.plan(actor, intent, rows)
                return [assign, gauge, dict(window, receipt='local-retry')] * 2

        self.channel = Duplicate()
        view = self.speak('main', say())
        self.assertEqual(len(view['journals'][self.slots['quotes']]), 1)
        self.assertNotIn('local-retry', str(view))
        before = self.db.info()['branches']['main']
        with self.assertRaisesRegex(ValueError, 'conflicting contribution'):
            self.speak('main', say(words='另一个值。'))
        self.assertEqual(self.db.info()['branches']['main'], before)

        rt = Runtime(self.ir, lambda: self.full, programs=self.programs)
        assign = dict(op='assign', scope=channel.source, fields={channel.loudness: 30, channel.words: '话音'})
        gauge = dict(op='gauge', scope=self.target, metric=channel.bandwidth, value=1)
        window = dict(op='window', scope=self.target, arbitration='a0', routes=[0], receipt='local-retry')
        rt.commit([assign, gauge, window], expected_revision=0)
        self.assertTrue(rt.view(self.target)['windows']['a0']['samples'])
        self.assertFalse(rt.view(self.target)['fields'])
        rt.commit([dict(gauge, value=2), window], expected_revision=1)
        self.assertEqual(rt.view(self.target)['fields'][self.slots['strength']], 30)
