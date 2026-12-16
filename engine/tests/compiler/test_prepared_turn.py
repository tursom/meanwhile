"""Request-local native turns, L1/L2 host checks and offline answers."""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from native_db import temporary
import state
import timeline
from runtime import Access, Conflict
from runtime.host import Admission, Contract as HostContract, Host, HostError, LocalProvider, Narrator
from runtime.persistent import PersistentRuntime, PreparedTurn
from runtime.program_store import ProgramStore
from runtime.store import TimelineStore
from runtime.tasks import BadProposal, Contract
from story_server.turn_binding import TurnBinding
from .test_compilation import approve, compile_fixture, fixture
from .test_host import CAPS
from .test_persistent import answer, reduce_record


def commands(*rules):
    return [dict(scope='s2', op='assign', fields={'f0': 1, 'f1': 40}),
            *(dict(scope='s2', op='invoke', rule=rule) for rule in rules)]


class PreparedTurnTest(unittest.TestCase):
    def setUp(self):
        self.store = ProgramStore()
        self.addCleanup(self.store.close)
        ir, report = compile_fixture(*fixture('reports'))
        refs = frozenset((s['id'], s['gen']) for s in ir['meta_topology']['scopes'])
        self.access = Access(approve(ir), refs, refs)
        contracts = {slot: Contract(ref, reduce_record) for ref, slot in report['contracts'].items()}
        self.rt = PersistentRuntime.create(ir, lambda: self.access, self.store, contracts=contracts)
        self.l1, self.l2 = contracts['c1'].ref, contracts['c0'].ref
        self.calls, self.blocks = [], [['candidate', 'second paragraph']]
        self.caps = replace(CAPS, max_timeout_ms=15000)

        def generate(request):
            data = json.loads(request.input_json)
            if 'payload' in data:
                self.calls.append('L1')
                return json.dumps(dict(narrative_blocks=self.blocks.pop(0), semantic_envelope=answer(data, 'L1')))
            self.calls.append('L2')
            return json.dumps(answer(dict(payload=data), 'L2'))

        provider = LocalProvider(generate)
        narrator = Narrator(lambda *_: Admission({}, authorized=True, accepts_priors=True),
                            list, provider, lambda: True)
        self.host = Host(attest=lambda: self.caps, provider=provider, narrator=narrator, contracts={
            self.l1: HostContract('contextual', 'Summarize.'), self.l2: HostContract('isolated', 'Assess.')})

    def prepare(self, *rules, project=lambda read: {}, revision=0):
        return self.rt.prepare_turn(commands(*rules), expected_revision=revision, host=self.host, project=project)

    def opening(self):
        db = temporary()
        self.addCleanup(db.close)
        db.start_facts(state.initial(seed=1))
        return db

    def assert_closed(self, prepared):
        with self.assertRaises(Conflict):
            prepared.project()
        with self.assertRaises(Conflict):
            _ = prepared.candidate_blocks
        with self.assertRaises(Conflict):
            prepared.publish(self.store, 'main', 0)
        prepared.discard()

    def test_project_working_views_publish_once(self):
        readers = []

        def project(read):
            readers.append(read)
            view = read('s2')
            self.assertNotIn('execution', view)
            self.assertNotIn('epistemic_source', str(view))
            view['fields']['f1'] = 99
            return dict(results=[e['result']['text'] for e in view['interpretations']['f3']])

        before = self.store.info()
        prepared = self.prepare('r0', 'r1', project=project)
        self.assertIsInstance(prepared, PreparedTurn)
        prepared.project()['results'].clear()
        self.assertEqual(prepared.project(), {'results': ['L2', 'L1']})
        with self.assertRaises(Conflict):
            readers[0]('s2')
        prepared.candidate_blocks.clear()
        self.assertEqual(prepared.candidate_blocks, ['candidate', 'second paragraph'])
        self.assertNotIn('interpretations', self.rt.view('s2'))
        self.assertEqual(self.store.info(), before)
        with patch.object(self.host, 'check', wraps=self.host.check) as check:
            receipt = prepared.publish(self.store, 'main', 0)
            self.assertCountEqual([c.args[0] for c in check.call_args_list], [self.l2, self.l1])
        self.assertEqual(self.calls, ['L2', 'L1'])
        self.assertEqual((receipt['head'], receipt['revision']), (self.rt.head, 1))
        self.assertEqual(self.rt.view('s2')['fields']['f1'], 40)
        self.assertNotIn('candidate', str(self.store.load('main')))
        self.assert_closed(prepared)

    def test_project_working_views_publish_once_with_native_turn(self):
        def project(read):
            entries = read('s2')['interpretations']['f3']
            return dict(results=[entry['result']['text'] for entry in entries])

        def validate(intent, facts, text):
            return facts == {'results': ['L2', 'L1']} and text == 'Validated.'

        self.blocks = [['Validated.']]
        db = temporary()
        self.addCleanup(db.close)
        db.binding = TurnBinding('reports/1', self.rt._engine._ir, lambda: self.access, self.host,
                                 self.rt._contracts, lambda *_: commands('r0', 'r1'), project, validate, None)
        db.start_facts(state.initial(seed=1))
        store = TimelineStore(db)
        before = db.info()
        finish = db.play(dict(input='wait', minutes=1), branch='main', expected=before['branches']['main'],
                         request_id='report', publish=lambda publish: publish)
        self.assertEqual(db.info(), before)
        self.assertNotIn('interpretations', store.load('main')['state']['s2'])
        result = finish()['result']
        with self.assertRaises(Conflict):
            finish()
        snapshot = store.load('main', head=result['node'])
        self.assertEqual((snapshot['head'], snapshot['revision']), (result['node'], 1))
        self.assertEqual(snapshot['state']['s2']['fields']['f1'], 40)
        self.assertEqual(db.read(result['node'], 'turn', 'narration'), 'Validated.')
        self.assertEqual(snapshot['execution']['narrative'], {})
        self.assertEqual(self.calls, ['L2', 'L1'])

    def test_recheck_resumed_contract_and_rollback_native_play(self):
        self.rt.commit(commands('r0'), expected_revision=0, defer=True)
        before = self.store.load('main')
        prepared = self.prepare(revision=1)
        self.assertEqual(prepared.candidate_blocks, [])
        self.caps = replace(self.caps, trusted=False)
        db = self.opening()
        opening = db.info()
        db.begin(write=True)
        with self.assertRaises(HostError), db, self.store.transaction():
            timeline.play(db, dict(input='wait', narration='Rejected.', minutes=1))
            prepared.publish(self.store, 'main', 1)
        self.assertEqual(db.info(), opening)
        self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.calls, ['L2'])
        self.assert_closed(prepared)

    def test_missing_or_changed_execution_level_invalidates_publication(self):
        for contract in (None, HostContract('contextual', 'Changed.')):
            with self.subTest(contract=contract):
                prepared = self.prepare('r0', 'r0')
                with patch.object(self.host, 'check', return_value=contract) as check:
                    with self.assertRaises(HostError):
                        prepared.publish(self.store, 'main', 0)
                    check.assert_called_once_with(self.l2)
                self.assert_closed(prepared)
                self.assertEqual(self.rt.revision, 0)

    def test_only_one_l1_source_and_empty_channels_allowed(self):
        self.blocks = [['first'], ['other']]
        with self.assertRaises(BadProposal):
            self.prepare('r1', 'r1')
        self.assertEqual(self.rt.revision, 0)
        self.assertFalse(self.rt._deliveries._leases)
        self.blocks = [[], ['only'], []]
        prepared = self.prepare('r1', 'r1', 'r1')
        self.assertEqual(prepared.candidate_blocks, ['only'])
        prepared.discard()
        self.assert_closed(prepared)
        self.assertEqual(self.rt.revision, 0)

    def test_projection_and_publication_recheck_read_only_scopes(self):
        for revoke_before_read in (True, False):
            with self.subTest(revoke_before_read=revoke_before_read):
                prepared = self.prepare(project=lambda read: {'scope': read('s0')['scope']})
                if not revoke_before_read:
                    self.assertEqual(prepared.project(), {'scope': 's0'})
                self.access = replace(self.access, read=frozenset(r for r in self.access.read if r[0] != 's0'))
                with self.assertRaises(PermissionError):
                    if revoke_before_read:
                        prepared.project()
                    else:
                        prepared.publish(self.store, 'main', 0)
                self.assert_closed(prepared)
                self.access = replace(self.access, read=self.access.write)
        self.assertEqual(self.rt.revision, 0)
        self.assertFalse(self.calls)

    def test_failed_projection_and_foreign_publication_are_terminal(self):
        prepared = self.prepare(project=lambda read: ['not a projection'])
        with self.assertRaises(ValueError):
            prepared.project()
        self.assert_closed(prepared)
        other = ProgramStore()
        self.addCleanup(other.close)
        for args in ((other, 'main', 0), (self.store, 'other', 0), (self.store, 'main', 1)):
            prepared = self.prepare()
            with self.assertRaises(Conflict):
                prepared.publish(*args)
            self.assert_closed(prepared)
        self.assertEqual(self.rt.revision, 0)

    def test_legacy_callback_rechecks_l1_and_retains_receipt(self):
        publish = self.rt.prepare(commands('r1'), expected_revision=0, host=self.host)
        caps = self.caps
        self.caps = replace(caps, history_scrubbing=False)
        with self.assertRaises(HostError):
            publish(self.store, 'main', 0)
        self.caps = caps
        with self.assertRaises(Conflict):
            publish(self.store, 'main', 0)
        self.blocks = [['published']]
        receipt = self.rt.commit(commands('r1'), expected_revision=0, host=self.host)
        self.assertEqual(receipt['narrative_blocks'], ['published'])
        self.assertEqual(list(self.store.load('main')['execution']['narrative'].values()), [['published']])
