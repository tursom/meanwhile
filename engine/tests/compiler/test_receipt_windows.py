"""CR4: physical routes are charged separately; occurrences compete once."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from compiler.verifier import FRAME_BIND_VERSION
from runtime import Conflict, Runtime
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore

from .test_compilation import approve
from .test_frame_contributions import policy
from .test_frame_journal import FrameFixture
from .test_reception_rules import ReceptionFixture
from .test_scope_feedback import scenario
from .test_verifier import stamp
from .test_window_slicing import WindowFixture


class HearingTest(WindowFixture, unittest.TestCase):
    powers = (95, 95, 95, 70)

    def setUp(self):
        self.assemble()

    def runtime(self):
        programs = {self.ear: dict(hear=policy(self.fields['quotes']))}
        return Runtime(self.ir, lambda: self.access, programs=programs)

    def offers(self, routes=(0, 1, 2, 3), tokens=('local-a', 'local-a', 'local-a', 'local-b')):
        batch = self.commands()[:-1]
        for command in batch[1:4]:
            command['fields'][self.fields['words']] = 'same utterance'
        batch.append(dict(self.window(routes), receipts=[tokens[i] for i in routes]))
        return batch

    def test_three_paths_leave_room_for_another_voice(self):
        for routes in [(0, 1, 2, 3), (3, 2, 1, 0), (0, 3)]:
            rt = self.runtime()
            batch = self.offers(routes)
            preview = rt.preview(batch)
            result = rt.commit(batch, expected_revision=0)
            self.assertEqual(preview['events'], result['events'])
            view = rt.view(self.ear)
            self.assertEqual(self.heard(view), [95, 70])
            self.assertEqual(view['windows']['a0']['free'], 0)
            self.assertNotIn('local-a', str([view, result]))
            self.assertNotIn('group', str([view, result]))

    def test_replay_does_not_consume_focus_or_sample_in_same_or_later_batch(self):
        batch = self.offers()
        first = dict(self.window([1]), receipt='local-a')
        for split in (True, False):
            rt = self.runtime()
            if split:
                rt.commit(batch[:-1] + [first], expected_revision=0)
                rt.commit(batch, expected_revision=1)
            else:
                rt.commit(batch[:-1] + [first, batch[-1]], expected_revision=0)
            view = rt.view(self.ear)
            self.assertEqual(self.heard(view), [95, 70])
            self.assertIsNone(view['windows']['a0']['focus'])
            self.assertEqual(view['windows']['a0']['free'], 2)
            rt.commit(batch, expected_revision=rt.revision)
            self.assertEqual(rt.view(self.ear)['windows']['a0']['free'], 4)

    def test_ineligible_route_cannot_claim_or_conflict_and_replays_still_check_grants(self):
        batch = self.offers()
        batch[1] = self.assign(0, 0)
        rt = self.runtime()
        rt.commit(batch, expected_revision=0)
        self.assertEqual(self.heard(rt.view(self.ear)), [95, 70])
        self.assertNotIn('voice 0', str(rt.view(self.ear)))
        route = self.ir['meta_topology']['routes'][0]
        self.access = replace(self.access, routes=self.access.routes - {(route['out_grant'], route['in_grant'])})
        with self.assertRaises(PermissionError):
            rt.commit(batch, expected_revision=1)

    def test_conflict_even_on_losing_path_and_no_ambiguous_text_order(self):
        rt = self.runtime()
        batch = self.offers()
        batch[1] = self.assign(0, 1)
        with self.assertRaisesRegex(ValueError, 'conflicting contribution'):
            rt.commit(batch, expected_revision=0)
        with self.assertRaisesRegex(ValueError, 'projection window'):
            rt.preview(self.offers(tokens=('a', 'b', 'c', 'd')))
        self.assertEqual(rt.revision, 0)
        self.assertFalse(rt.view(self.sources[0])['fields'])

    def test_route_budget_and_receipt_shape(self):
        self.assemble(visit_limit=3)
        rt = self.runtime()
        batch = self.offers()
        with self.assertRaisesRegex(ValueError, 'projection window'):
            rt.commit(batch, expected_revision=0)
        for bad in ([], ['x'], ['x', 'x', 'x', ' '], ['x', 'y', 'z', 1]):
            with self.assertRaisesRegex(ValueError, 'receipt'):
                rt.preview(batch[:-1] + [dict(batch[-1], receipts=bad)])
        rt.commit(self.offers((0, 1, 3)), expected_revision=0)
        self.assertEqual(self.heard(rt.view(self.ear)), [95, 70])


class MeasurementTest(FrameFixture, unittest.TestCase):
    preset = receiver = 'tracked'
    rule_name = 'track'
    version = FRAME_BIND_VERSION

    def setUp(self):
        super().setUp()
        self.second_source()
        report = self.compile()
        self.capacity = report['instances']['observer']['metrics']['capacity']
        self.programs = {self.target: dict(track=policy(self.f['latest']),
                                          log=policy(self.f['observations'], 'r1'))}

    def offers(self, tokens, capacity=2):
        assign, window = self.sample(4)
        sources = [self.ir['meta_topology']['routes'][i]['source'] for i in window['routes']]
        return [dict(op='gauge', scope=self.target, metric=self.capacity, value=capacity),
                *(dict(assign, scope=s) for s in sources), dict(window, receipts=list(tokens))]

    def test_distinct_equal_readings_and_ambiguous_cutoff(self):
        rt = Runtime(self.ir, lambda: self.access, programs=self.programs)
        with self.assertRaisesRegex(ValueError, 'projection window'):
            rt.commit(self.offers(['a', 'b'], capacity=1), expected_revision=0)
        rt.commit(self.offers(['a', 'a'], capacity=1), expected_revision=0)
        rt.commit(self.offers(['a', 'b'], capacity=1), expected_revision=1)
        rt.commit(self.offers(['c', 'd']), expected_revision=2)
        self.assertEqual(len(rt.view(self.target)['journals'][self.f['observations']]), 4)

    def test_two_instruments_consume_the_same_two_routes_independently(self):
        self.story['entities'].append(dict(id='meter', preset='probe.tracked'))
        for wire in self.story['wiring']:
            targets = wire['to_entity_slots']
            targets.extend([t.replace('observer.', 'meter.') for t in targets if t.startswith('observer.')])
        meter = self.compile()['instances']['meter']['scope']
        routes = self.ir['meta_topology']['routes']
        windows = [dict(self.window, scope=sid, routes=[i for i, r in enumerate(routes) if r['target'] == sid],
                        receipts=['one', 'one']) for sid in (self.target, meter)]
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in routes)
        self.access = replace(self.access, routes=pairs)
        self.programs[meter] = self.programs[self.target]
        rt = Runtime(self.ir, lambda: self.access, programs=self.programs)
        rt.commit(self.offers(['one', 'one'])[1:-1] + windows * 2, expected_revision=0)
        for sid in (self.target, meter):
            view = rt.view(sid)
            self.assertEqual(len(view['journals'][self.f['observations']]), 1)
            self.assertEqual(view['windows']['a0']['accepted'], [])

    def test_partial_acceptance_still_leaves_unfinished_rule_eligible(self):
        self.package['rules'][1]['guard_expr'] = 'band >= 3'
        self.compile()
        previous = dict(details='visible', summary='summary', edge='link')
        initial = {self.target: dict(fields={self.f['latest']: 0}, selections={self.f['previous']: previous})}
        rt = Runtime(self.ir, lambda: self.access, initial=initial, programs=self.programs)
        with self.assertRaisesRegex(ValueError, 'ambiguous contribution order'):
            rt.commit(self.offers(['a', 'b']), expected_revision=0)
        self.assertEqual(rt.view(self.target)['fields'][self.f['latest']], 0)
        batch = self.offers(['a', 'a'])
        rt.commit(batch, expected_revision=0)
        self.assertNotIn('journals', rt.view(self.target))
        rt.commit(batch, expected_revision=1)
        self.assertEqual(len(rt.view(self.target)['journals'][self.f['observations']]), 1)
        rt.commit(batch, expected_revision=2)
        self.assertEqual(rt.view(self.target)['windows']['a0']['free'], 2)


class LifecycleTest(ReceptionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.programs = {self.target: dict(change=policy(self.slots['records']))}
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'world.db'
        self.store = self.connect()
        self.rt = PersistentRuntime.create(self.ir, lambda: self.access, self.store, programs=self.programs)

    def connect(self):
        store = ProgramStore(self.path)
        self.addCleanup(store.close)
        return store

    def open(self, store, branch='main'):
        return PersistentRuntime.open(self.ir, lambda: self.access, store, branch, programs=self.programs)

    def sample(self, token):
        assign, window = self.frame('same')
        return [assign, dict(window, receipt=token)]

    def test_reopen_fork_export_and_rewind_restore_exact_receipts(self):
        self.rt.commit(self.sample('one'), expected_revision=0)
        first = self.rt.head
        self.store.fork('main', 'side', 1)
        self.store.close()
        self.store = self.connect()
        main, side = self.open(self.store), self.open(self.store, 'side')
        dest = ProgramStore()
        self.addCleanup(dest.close)
        self.store.export('main', dest)
        clone = self.open(dest)
        for i, rt in enumerate((main, side, clone)):
            rt.commit(self.sample('one') + self.sample(f'new{i}'), expected_revision=rt.revision)
            self.assertEqual(len(self.rows(rt)), 2)
        main.rewind(first, expected_revision=main.revision)
        self.assertEqual(len(self.rows(main)), 1)
        main.commit(self.sample('one') + self.sample('new0'), expected_revision=main.revision)
        self.assertEqual(len(self.rows(main)), 2)
        for rt in (side, clone):
            rt.commit(self.sample('new0'), expected_revision=rt.revision)
            self.assertEqual(len(self.rows(rt)), 3)

    def test_scope_generation_requires_new_assembly_and_ledger(self):
        self.rt.commit(self.sample('one'), expected_revision=0)
        ir = deepcopy(self.ir)
        scopes = ir['meta_topology']['scopes']
        next(row for row in scopes if row['id'] == self.target)['gen'] += 1
        refs = frozenset((s['id'], s['gen']) for s in scopes)
        access = replace(self.access, trust=approve(stamp(ir)), read=refs, write=refs)
        with self.assertRaises(PermissionError):
            PersistentRuntime.open(ir, lambda: access, self.store, programs=self.programs)
        fresh = Runtime(ir, lambda: access, programs=self.programs)
        fresh.commit(self.sample('one'), expected_revision=0)
        self.assertEqual(len(self.rows(fresh)), 1)
        self.assertNotEqual(fresh.view(self.target)['gen'], self.rt.view(self.target)['gen'])

    def test_concurrent_preparations_have_one_winner(self):
        gate = Barrier(2, timeout=10)

        def worker():
            store = ProgramStore(self.path)
            try:
                rt = self.open(store)
                publish = rt.prepare(self.sample('one'), expected_revision=0)
                gate.wait()
                try:
                    publish(store, 'main', 0)
                    return 'published'
                except Conflict:
                    return 'stale'
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = [workers.submit(worker) for _ in range(2)]
            self.assertCountEqual([r.result() for r in results], ['published', 'stale'])
        self.rt.commit(self.sample('one'), expected_revision=1)
        self.assertEqual(len(self.rows(self.rt)), 1)

    def test_expired_salience_does_not_release_receipt(self):
        ir, report = scenario()
        ear = report['instances']['ear']
        sid, slots, metrics = ear['scope'], ear['slots'], ear['metrics']
        meta = ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        routes = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        access = replace(self.access, trust=approve(ir), read=refs, write=refs, routes=routes)
        rt = Runtime(ir, lambda: access, programs={sid: dict(heard=policy(slots['quotes']))})
        assign = dict(scope=meta['routes'][0]['source'], op='assign',
                      fields={slots['loudness']: 100, slots['words']: 'test'})
        window = dict(scope=sid, op='window', routes=[0], arbitration='a0', receipt='past')
        rt.commit([assign, window], expected_revision=0)
        rt.commit([dict(scope=sid, op='advance', metric=metrics['elapsed'], delta=101), window],
                  expected_revision=1)
        view = rt.view(sid)
        self.assertEqual(view['metrics'][metrics['salience']], 0)
        self.assertEqual(len(view['journals'][slots['quotes']]), 1)
        self.assertEqual(view['windows']['a0']['free'], 2)
