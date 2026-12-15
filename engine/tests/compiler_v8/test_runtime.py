"""Run the three authoring fixtures through the same Level 0 transaction API."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, local
import unittest

from compiler_v8 import VerifierError
from runtime_v8 import Access, Conflict, Runtime, SemanticRequired

from .test_compilation import approve, compile_fixture, fixture
from .test_reference import sample_subgraph


class RuntimeTest(unittest.TestCase):
    def load(self, story):
        self.ir, report = compile_fixture(*fixture(story))
        self.names = report['instances']
        meta = self.ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(self.ir), refs, refs, pairs)

    def runtime(self, initial=None):
        return Runtime(self.ir, lambda: self.access, initial=initial)

    def test_three_years_and_later(self):
        self.load('redstone')
        mick = self.names['mick']
        sid, f, m = mick['scope'], mick['slots'], mick['metrics']
        episode = f['episodes']
        initial = {sid: dict(fields={f['base']: 100, f['stability']: 8, f['last_strengthened']: 0},
                             selections={episode: {'details': {'reading': 77}, 'summary': 'noise', 'edge': 'fear'}})}
        rt = self.runtime(initial)
        def advance(n):
            return dict(scope=sid, op='advance', metric=m['sleep_cycles'], delta=n)
        def rehearse(tick, stability):
            return dict(scope=sid, op='assign', fields={f['base']: 100, f['stability']: stability,
                                                        f['last_strengthened']: tick})
        actions = [advance(120), rehearse(120, 12), advance(240), rehearse(360, 16), advance(735)]
        before = rt.view(sid)
        preview = rt.preview(actions)
        self.assertEqual(rt.view(sid), before)
        self.assertEqual(preview['events'][0]['at'], 856)
        actual = rt.commit(actions, expected_revision=0)
        self.assertEqual(preview['events'], actual['events'])
        after = rt.view(sid)
        self.assertEqual(after['metrics'][m['memory_retention']], 55)
        self.assertNotIn('details', after['selections'][episode])
        self.assertEqual(after['selections'][episode]['summary'], 'noise')
        result = rt.commit([advance(401)], expected_revision=1)
        self.assertEqual(result['events'][0]['at'], 1496)
        self.assertNotIn('summary', rt.view(sid)['selections'][episode])
        self.assertEqual(rt.view(sid)['selections'][episode]['edge'], 'fear')

    def test_window_no_cross_read_or_history_leak(self):
        self.load('redstone')
        world, mick = self.names['reality'], self.names['mick']
        f, sid = world['slots'], mick['scope']
        rt = self.runtime({world['scope']: {'fields': {f['salience']: 28, f['sensory_surprise']: 15,
                                                        f['posture']: 9}}, sid: {'holdings': {'a0': 82}}})
        self.access = replace(self.access, read=frozenset({(sid, 2)}), write=frozenset({(sid, 2)}))
        with self.assertRaises(PermissionError):
            rt.view(world['scope'])
        action = dict(scope=sid, op='window', routes=[1], arbitration='a0')
        result = rt.commit([action], expected_revision=0)
        sample = result['events'][0]['result']['samples'][0]
        self.assertEqual(sample['score'], 43)
        self.assertNotIn(f['posture'], sample['fields'])
        sample['fields'].clear()
        self.assertEqual(len(rt.view(sid)['windows']['a0']['samples'][0]['fields']), 2)
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            rt.preview([action])
        self.assertEqual(rt.revision, 1)

    def test_semantic_barrier_rolls_back_whole_batch(self):
        self.load('redstone')
        world, mick = self.names['reality'], self.names['mick']
        f, sid = world['slots'], mick['scope']
        rt = self.runtime()
        actions = [dict(op='assign', scope=world['scope'], fields={f['salience']: 88,
                        f['sensory_surprise']: 85, f['posture']: 3}),
                   dict(op='window', scope=sid, routes=[1], arbitration='a0')]
        preview = rt.preview(actions)
        self.assertEqual(preview['pending']['execution'], 'isolated')
        self.assertFalse(preview['published'])
        with self.assertRaises(SemanticRequired) as cm:
            rt.commit(actions, expected_revision=0)
        self.assertEqual(cm.exception.task, preview['pending'])
        self.assertFalse(rt.view(world['scope'])['fields'])
        self.assertFalse(rt.view(sid)['windows'])
        self.assertEqual(rt.revision, 0)

    def test_storage_hysteresis_and_stale_head(self):
        self.load('storage')
        unit = self.names['unit']
        sid, sel = unit['scope'], unit['slots']['samples']
        original = sample_subgraph()
        original['scope']['gen'] = 1
        original['nodes'][0]['attrs']['label'] = 'repeat' * 512
        rt = self.runtime({sid: {'selections': {sel: {'graph': original}}}})
        def usage(n):
            return dict(scope=sid, op='gauge', metric=unit['metrics']['storage_usage'], value=n)
        batch = [dict(op='share', arbitration='a0', scope=sid, weights=[2, 1]), usage(90), usage(91), usage(75)]
        result = rt.commit(batch, expected_revision=0)
        self.assertEqual(result['events'][0]['result']['shares'], [7, 3])
        self.assertEqual(len(result['events']), 2)
        packed = rt.view(sid)
        self.assertIn('blob', packed['selections'][sel])
        restore = dict(scope=sid, op='invoke', rule='r1')
        with self.assertRaises(Conflict):
            rt.commit([restore], expected_revision=0)
        with self.assertRaises(ValueError):
            rt.commit([restore, usage(101)], expected_revision=1)
        self.assertEqual(rt.view(sid), packed)
        rt.commit([usage(74), restore], expected_revision=1)
        self.assertEqual(rt.view(sid)['selections'][sel], {'graph': original})

    def test_reports_filter_and_integrate(self):
        self.load('reports')
        hq = self.names['hq']
        sid, m = hq['scope'], hq['metrics']
        seeds = {}
        for name, level, priority in [('geology', 3, 100), ('operations', 2, 85)]:
            dept = self.names[name]
            f = dept['slots']
            seeds[dept['scope']] = {'fields': {f['priority']: priority, f['clearance']: level,
                                               f['classified_source']: 997}}
        rt = self.runtime(seeds)
        actions = [dict(op='window', scope=sid, arbitration='a0', routes=[1, 0]),
                   dict(op='gauge', scope=sid, metric=m['alert_level'], value=1),
                   dict(op='advance', scope=sid, metric=m['fiscal_quarters'], delta=10),
                   dict(op='gauge', scope=sid, metric=m['alert_level'], value=3),
                   dict(op='advance', scope=sid, metric=m['fiscal_quarters'], delta=15)]
        rt.commit(actions, expected_revision=0)
        view = rt.view(sid)
        self.assertEqual(view['metrics'][m['threat_exposure']], 55)
        received = view['windows']['a0']['accepted']
        self.assertEqual([r['fields'] for r in received], [{hq['slots']['priority']: 85}])
        self.assertNotIn('997', str(view))

    def test_late_revocation_and_detached_snapshots(self):
        self.load('storage')
        sid = self.names['unit']['scope']
        calls = 0
        def authority():
            nonlocal calls
            calls += 1
            return replace(self.access, write=frozenset()) if calls == 3 else self.access
        rt = Runtime(self.ir, authority)
        actions = [dict(scope=sid, op='share', weights=[1], arbitration='a0')]
        with self.assertRaises(PermissionError):
            rt.commit(actions, expected_revision=0)
        self.assertEqual(rt.revision, 0)
        view = rt.view(sid)
        view['fields'].update(injected=1)
        self.assertFalse(rt.view(sid)['fields'])
        self.access.trust.scopes[0]['gen'] += 1
        with self.assertRaises(VerifierError):
            rt.view(sid)

    def test_wrong_frame_and_invalid_commands(self):
        self.load('redstone')
        rt = self.runtime()
        sid = self.names['mick']['scope']
        for action in [dict(op='window', scope=sid, routes=[0], arbitration='a0'),
                       dict(op='window', scope=sid, routes=[1, 1], arbitration='a0'),
                       dict(op='invoke', scope=sid, rule='r0'),
                       dict(op='advance', scope=sid, metric='m0', delta=-1),
                       dict(op='assign', scope=sid, fields={'f0': True}),
                       dict(op='assign', scope=sid, fields={}, other=1)]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                rt.commit([action], expected_revision=0)
        self.assertEqual(rt.revision, 0)
        tampered = deepcopy(self.ir)
        tampered['scope_blueprints']['b0']['projections'][0]['levels'][0]['cost'] += 1
        with self.assertRaises(VerifierError):
            Runtime(tampered, lambda: self.access)

    def test_competing_writers_publish_exactly_one_snapshot(self):
        self.load('storage')
        sync = Barrier(2, timeout=5)
        counter = local()

        def authority():
            counter.n = getattr(counter, 'n', 0) + 1
            if counter.n == 2:
                # Both writers finished their private calculation, neither published yet.
                sync.wait()
            return self.access

        rt = Runtime(self.ir, authority)

        def write(value):
            try:
                rt.commit([dict(op='gauge', scope='s0', metric='m1', value=value)], expected_revision=0)
                return value
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(write, (42, 65)))
        self.assertEqual(outcomes.count(None), 1)
        self.assertEqual(rt.revision, 1)
        counter.n = 2
        self.assertIn(rt.view('s0')['metrics']['m1'], outcomes)
