"""D12: compare the declared journal effect, not the two stores' private metadata."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from compiler import canonical
from domains import retained
from native_db import temporary
from runtime import game
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
import state
from test_local_matters import promise
from test_recall_pages import turn
import timeline

from .test_frame_contributions import policy
from .test_precision_plan import FIXTURE, INPUTS, PrecisionFixture


HIT = dict.fromkeys(INPUTS, True)
MISS = dict(HIT, topic=False)


class PrecisionBatchFixture(PrecisionFixture):
    def setUp(self):
        super().setUp()
        self.spec = self.export()
        self.programs = {self.target: dict(admit=policy(self.spec['effect']['append_to'], max_records=64))}

    def batch(self, token, *parts):
        frames = [f for part in parts for f in part]
        if not 1 <= len(frames) <= len(self.routes):
            raise ValueError('incomplete or oversized batch')
        writes = [dict(op='assign', scope=self.routes[i]['source'], fields=self.lower(f))
                  for i, f in enumerate(frames)]
        # All eligible reports in this slice have exactly the same payload.
        window = dict(op='window', scope=self.target, arbitration=self.arb['id'],
                      routes=list(range(len(frames))), receipts=[token] * len(frames))
        reset = dict.fromkeys(self.inputs.values(), False)
        return writes + [window] + [dict(op, fields=reset) for op in writes]


class PrecisionEffectTest(PrecisionBatchFixture, unittest.TestCase):
    def create(self, path=None):
        self.store = ProgramStore(path)
        if path is None:
            self.addCleanup(self.store.close)
        return PersistentRuntime.create(self.ir, lambda: self.access, self.store, programs=self.programs)

    def check(self, rt, count):
        entries = [dict(logical_event=f'frame:{i}', at=None, result={'f3': True}) for i in range(count)]
        self.assertEqual(rt.view(self.target).get('journals', {}), {'f4': entries} if entries else {})

    def samples(self, prior, batches):
        # A zero-minute prefix play supplies the before-state for the next receipt.
        # Only the graph transaction groups these physical plays into one window.
        with closing(temporary()) as db:
            timeline.start(db, state.initial(seed=19), local_matters=True, layered_recall=True)

            def play(*actions):
                info = db.info()
                receipt = db.play(turn(*actions, minutes=0), branch='main', expected=info['branches']['main'],
                                  request_id=f"sample{info['next']}")
                return timeline.local_reader(db, receipt['result']['node'])

            for start in range(0, prior, 32):
                view = play(*(promise(i, words='房租') for i in range(min(32, prior - start))))
            root = game._root(view.hot, 'anna')
            sources = self.spec['sources']
            proxy = sources['topic']['proxy']
            self.assertEqual(view.get(root + 'recognition/topic/1')['房租'], proxy)
            for topics in batches:
                frames = []
                for topic in topics:
                    active = retained.local(view, root)['active']
                    frame = {k: active.get(str(sources[k]['before_detail']), {}).get('detail', False)
                             for k in ('left', 'right')}
                    seq = view.get(root + 'observations/next')
                    view = play(promise(reverse=True, words='房租' if topic else '你好'))
                    self.assertEqual(view.get(root + 'observations/next'), seq + 1)
                    row = view.get(root + f'observations/rows/{seq:020}')
                    self.assertEqual(row['subject'], 'anna')
                    frame.update(clear=row['precision'] == 'clear' and row['role'] == 'core.Witnessed',
                                 topic=proxy in row.get('cues', {}).get('topic/1', []))
                    self.assertEqual(frame['topic'], topic)
                    frames.append(frame)
                yield frames

    def test_actual_receipt_sequences_and_chunking(self):
        cases = canonical.loads(FIXTURE.with_name('precision_cases.json').read_bytes())
        for case in cases:
            rt = self.create()
            batches = self.samples(case['prior'], case['batches'])
            for i, (frames, count) in enumerate(zip(batches, case['counts'], strict=True)):
                commands = self.batch(f'trial{i}', frames)
                self.assertEqual(commands, self.batch(f'trial{i}', frames[:1], frames[1:]))
                before = self.store.load('main')
                preview = rt.preview(commands)
                self.assertEqual(self.store.load('main'), before)
                result = rt.commit(commands, expected_revision=rt.revision)
                self.assertEqual(result['events'], preview['events'])
                self.check(rt, count)
                for route in self.routes[:len(frames)]:
                    self.assertFalse(any(rt.view(route['source'])['fields'].values()))

    def test_closed_routes_and_rollback(self):
        rt = self.create()
        commands = self.batch('full', [HIT] * 32)
        for frames in ([], [HIT] * 33, [HIT, dict(MISS, left=1)]):
            with self.assertRaises(ValueError):
                self.batch('bad', frames)
        before = self.store.load('main')
        full = self.access
        last = self.routes[-1]
        self.access = replace(full, routes=full.routes - {(last['out_grant'], last['in_grant'])})
        with self.assertRaises(PermissionError):
            rt.commit(commands, expected_revision=0)
        self.assertEqual(self.store.load('main'), before)
        self.access = full
        rt.commit(commands, expected_revision=0)
        self.check(rt, 1)
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            rt.commit([op for i in range(32) for op in self.batch(f'next{i}', [HIT])], expected_revision=1)
        self.check(rt, 1)
        rt.commit([op for i in range(31) for op in self.batch(f'next{i}', [HIT])], expected_revision=1)
        self.check(rt, 32)
        before = self.store.load('main')
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            rt.commit(self.batch('extra', [HIT]), expected_revision=2)
        self.assertEqual(self.store.load('main'), before)
        rt.commit(self.batch('extra', [MISS]), expected_revision=2)
        self.check(rt, 32)

    def test_reopen_fork_replay_and_scope_of_deduplication(self):
        path = Path(self.enterContext(TemporaryDirectory())) / 'trial.sqlite'
        rt = self.create(path)
        commands = self.batch('first', [HIT, HIT])
        with closing(self.store):
            rt.commit(commands, expected_revision=0)
            self.store.fork('main', 'side', 1)
        with closing(ProgramStore(path)) as store:
            main, side = [PersistentRuntime.open(self.ir, lambda: self.access, store, name, programs=self.programs)
                          for name in ('main', 'side')]
            full = self.access
            self.access = replace(full, routes=frozenset())
            with self.assertRaises(PermissionError):
                main.commit(commands, expected_revision=1)
            self.access = full
            main.commit(commands, expected_revision=1)
            self.assertEqual(main.revision, 2)
            self.check(main, 1)
            side.commit(commands + self.batch('second', [HIT, HIT]), expected_revision=side.revision)
            self.check(side, 2)
            self.check(main, 1)
            # A contribution receipt authenticates no input: a miss never claimed it.
            main.commit(self.batch('unused', [MISS]), expected_revision=2)
            self.check(main, 1)
            main.commit(self.batch('unused', [HIT]), expected_revision=3)
            self.check(main, 2)
