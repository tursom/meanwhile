"""A redstone subject can be resumed without its host conversation or proposal history."""

from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import state
import timeline
from domains.timeline import MindTimeline
from runtime import Conflict
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore
from runtime.tasks import Blocked, Contract
from .test_cognition import load, answer, GAUGE, PASS, CLATTER, TURN
from .test_persistent import answer as respond, reduce_record


class DomainTimelineTest(unittest.TestCase):
    def setUp(self):
        self.ir, self.report, self.access = load('redstone', 'cognition', 'human', 'mine')
        self.authority = lambda: self.access
        self.mick = self.report['instances']['mick']

    def bind(self, rt):
        return MindTimeline(rt, self.report, 'mick', gains=dict(visual=100, audio=100, instrument=100), held=82)

    def test_three_years_after_database_reopen(self):
        def first_day(mind):
            mind.sample(GAUGE, instrument=True)
            for events in (PASS, CLATTER, TURN):
                mind.sample(events)
            return mind.encode(answer(mind.encoding_payload()))

        def rehearse(mind):
            mind.advance(120)
            mind.rehearse(key, 'first')
            mind.advance(240)
            mind.rehearse(key, 'second')

        tmp = self.enterContext(TemporaryDirectory())
        path = Path(tmp) / 'redstone.sqlite'
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        rt = PersistentRuntime.create(self.ir, self.authority, TimelineStore(db))
        early = self.bind(rt).commit(first_day, expected_revision=0)
        self.assertNotIn('domain_private', rt.view(self.mick['scope']))
        key = early['result']
        middle = self.bind(rt).commit(rehearse, expected_revision=1)
        rt.fork('earlier', expected_revision=2)
        db.close()

        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        store = TimelineStore(db)
        rt = PersistentRuntime.open(self.ir, self.authority, store)
        mick = self.bind(rt)
        mick.commit(lambda subject: subject.advance(735), expected_revision=2)
        self.assertEqual(mick.view()['episodes'][key]['retention'], 55)
        self.assertNotIn('details', mick.view()['episodes'][key])
        self.assertNotIn('epistemic_source', str(mick.view()))
        earlier = self.bind(PersistentRuntime.open(self.ir, self.authority, store, 'earlier'))
        self.assertEqual(earlier.view(), mick.view(head=middle['head']))
        self.assertEqual(earlier.view()['episodes'][key]['retention'], 100)
        self.assertNotIn('details', earlier.view()['episodes'][key])
        self.assertEqual(mick.view(head=early['head'])['episodes'][key]['details']['reading'], 773)
        with self.assertRaises(Blocked):
            rt.commit([dict(scope=self.mick['scope'], op='advance', metric='m0', delta=2)], expected_revision=3)

    def test_native_outside_transaction_and_replay(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        db.commit()
        store = TimelineStore(db)
        ir, report, access = load('reports', 'organization')
        with store.bind():
            timeline.start(db, state.initial(seed=1))
            PersistentRuntime.create(ir, lambda: access, store)
        bindings = {slot: Contract(ref, reduce_record) for ref, slot in report['contracts'].items()}
        rt = PersistentRuntime.open(ir, lambda: access, store, contracts=bindings)
        sid = report['instances']['hq']['scope']
        def infer(request):
            self.assertFalse(db.in_transaction)
            return respond(request)
        commands = [dict(scope=sid, op='assign', fields={'f0': 1, 'f1': 40}),
                    dict(scope=sid, op='invoke', rule='r0')]
        publish = rt.prepare(commands, expected_revision=0, host=SimpleNamespace(infer=infer))
        turn = dict(input='wait', narration='A minute passes.', minutes=1)
        with store.bind(expected_revision=0):
            node = timeline.play(db, turn)
            receipt = publish(store, 'main', 0)
        self.assertEqual((receipt['head'], receipt['revision']), (1, 1))
        native, snapshot = timeline.load(db, node), store.load('main')
        self.assertNotIn('epistemic_source', str(native))
        self.assertTrue(snapshot['execution']['resolved'])
        with self.assertRaises(Conflict):
            publish(store, 'main', 0)

    def test_native_deferred_settlement_has_no_world_time_cost(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        timeline.schema(db)
        db.commit()
        store = TimelineStore(db)
        ir, report, access = load('reports', 'organization')
        with store.bind():
            timeline.start(db, state.initial(seed=1))
            PersistentRuntime.create(ir, lambda: access, store)
        bindings = {slot: Contract(ref, reduce_record) for ref, slot in report['contracts'].items()}
        rt = PersistentRuntime.open(ir, lambda: access, store, contracts=bindings)
        sid = report['instances']['hq']['scope']
        commands = [dict(scope=sid, op='assign', fields={'f0': 1, 'f1': 40}),
                    dict(scope=sid, op='invoke', rule='r0')]
        publish = rt.prepare(commands, expected_revision=0, defer=True)
        with store.bind(expected_revision=0):
            node = timeline.play(db, dict(input='wait', narration='Waiting.', minutes=1))
            publish(store, 'main', 0)
        before = timeline.load(db, node)
        first, = rt.dispatch()
        with self.assertRaises(ValueError):
            rt.reply(first['delivery_token'], {})
        self.assertEqual(rt.revision, 2)
        request, = rt.dispatch()
        token, proposal = request['delivery_token'], respond(request)
        self.assertEqual(rt.reply(token, proposal), {'revision': 3, 'applied': True})
        self.assertEqual(rt.reply(token, proposal), {'revision': 3, 'applied': False})
        self.assertEqual(store.history('main'), [3, 2, 1, 0])
        after, private = timeline.load(db, rt.head), store.load('main')
        self.assertFalse(private['execution']['pending'])
        self.assertEqual(before['turn'], after['turn'])
        self.assertEqual(before['tracking']['turn'], after['tracking']['turn'])
        self.assertEqual(before['world']['elapsed_minutes'], after['world']['elapsed_minutes'])
