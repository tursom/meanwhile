"""Where do native facts survive? No new commands, production bindings or model calls."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

from compiler import VerifierError, errors, schema
from domains.timeline import MindTimeline
from native_db import NativeDB
from native_scopes import Binding
from runtime import Access, Conflict, Runtime
from runtime.capabilities import Authority
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
from runtime.store import TimelineStore
from runtime.tasks import Contract
import state
from story_server.turn_binding import TurnBinding
from test_nightbus import measure, walk

from .test_capabilities import endpoints
from .test_cognition import load as load_domain
from .test_compilation import DATA, approve, compile_fixture


def declarations():
    return (schema.load_assembly((DATA / 'pulse_rooms.yaml').read_bytes()),
            schema.load_package((DATA / 'pulse.yaml').read_bytes()))


def pulses(*distances):
    draft = measure('Pulse', 'skylight', distance=distances[0])
    draft['actions'] = [dict(draft['actions'][0], id=f'p{i}', params={'distance': d})
                        for i, d in enumerate(distances)]
    return draft


def copy_reading(proposal, payload, ref):
    # Accept a reference, never a provider-supplied measurement.
    item, = payload['stimuli']
    if proposal != {'evidence': [item['alias']]}:
        raise ValueError('unverified reading')
    return {'violet': item['value']}


class GraphExpressivenessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = state.initial(story_id='automatic-door', seed=1)
        cls.walk = walk('hall', 'nursery', 'skylight')
        cls.room = state.advance(cls.root, cls.walk)

    def load(self, observer='observer'):
        story, package = declarations()
        if observer is None:
            story['entities'].pop()
            story['wiring'].pop()
        else:
            story['entities'][1]['preset'] = f'probe.{observer}'
        self.ir, report = compile_fixture(story, [package])
        self.contracts = {slot: Contract(ref, copy_reading) for ref, slot in report['contracts'].items()}
        names = report['instances']
        self.source = names['source']['scope']
        self.device = names['device']['scope']
        self.fields = names['source']['slots']
        self.initial = {}
        if observer:
            self.observer = names['observer']['scope']
            self.initial[self.observer] = {'selections': {self.fields['previous']: {
                'details': 'old detail', 'summary': 'old summary', 'edge': 'old link'}}}
        meta = self.ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(self.ir), refs, refs, pairs)
        self.windows = [dict(op='window', scope=route['target'], arbitration='a0', routes=[i])
                        for i, route in enumerate(meta['routes'])]

    def commands(self, outcomes):
        # Test-only policy: the observer needs a direct open doorway at the pulse.
        # The device is local. Only replay this one known door's ordered effects.
        door = self.room['passages']['steps']['door']
        commands = []
        for row in outcomes:
            if row['type'] == 'spatial.SetDoor':
                effect, = row['effects']
                self.assertEqual((effect['owner'], effect['field'], effect['before']),
                                 ('passage:steps', 'door', door))
                door = effect['after']
                continue
            self.assertEqual(row['type'], 'world.PulseReading')
            frame = {self.fields[k]: int(row['captured'][k]) for k in ('violet', 'red')}
            frame[self.fields['visible']] = door == 'open'
            commands.append(dict(op='assign', scope=self.source, fields=frame))
            commands.extend(self.windows)
        return commands

    def run_native(self, draft):
        after = state.advance(self.room, draft)
        return after, self.commands(after['turn']['outcomes'])

    def test_device_only_two_equal_receipts_are_two_samples(self):
        self.load(observer=None)
        self.assertFalse(self.contracts)
        after, commands = self.run_native(pulses(6, 6))
        rows = after['turn']['outcomes']
        self.assertEqual([r['id'] for r in rows], ['p0', 'p1'])
        self.assertEqual(rows[0]['at'], rows[1]['at'])
        rt = Runtime(self.ir, lambda: self.access)
        events = rt.commit(commands, expected_revision=0)['events']
        values = [e['result']['accepted'][0]['fields'] for e in events]
        self.assertEqual(values, [{self.fields['violet']: 2, self.fields['red']: 6}] * 2)
        self.assertEqual(rt.view(self.device)['windows'], {'a0': events[-1]['result']})

    def test_no_receiver_needs_no_dummy_command(self):
        story, package = declarations()
        story['entities'] = []
        story['wiring'] = []
        ir, report = compile_fixture(story, [package])
        source = report['instances']['source']
        refs = frozenset((s['id'], s['gen']) for s in ir['meta_topology']['scopes'])
        rt = Runtime(ir, lambda: Access(approve(ir), refs, refs))
        after = state.advance(self.room, pulses(6))
        row, = after['turn']['outcomes']
        self.assertEqual(row['type'], 'world.PulseReading')
        with self.assertRaisesRegex(ValueError, 'invalid batch size'):
            rt.preview([])
        fields = {source['slots']['violet']: int(row['captured']['violet'])}
        result = rt.commit([dict(op='assign', scope=source['scope'], fields=fields)], expected_revision=0)
        self.assertEqual(result['events'], [])
        self.assertEqual(rt.view(source['scope'])['fields'], fields)

    def test_identical_endpoints_different_visibility_and_no_cross_read(self):
        self.load()
        door = dict(id='close', type='spatial.SetDoor', roles={'actor': 'character:passenger'},
                    params={'passage': 'steps', 'door': 'closed'})
        results = []
        for index in (0, 1):
            draft = pulses(6)
            draft['actions'].insert(index, door)
            after, commands = self.run_native(draft)
            rt = Runtime(self.ir, lambda: self.access, initial=self.initial)
            rt.commit(commands, expected_revision=0)
            results.append((after['passages'], after['components'], rt.view(self.device), rt.view(self.observer)))
        closed, visible = results
        self.assertEqual(closed[:3], visible[:3])
        self.assertEqual(closed[3]['windows']['a0']['accepted'], [])
        accepted, = visible[3]['windows']['a0']['accepted']
        self.assertEqual(accepted['fields'], {self.fields['violet']: 2})
        self.assertIn('details', closed[3]['selections'][self.fields['previous']])
        self.assertNotIn('details', visible[3]['selections'][self.fields['previous']])
        self.access = replace(self.access, read=frozenset(r for r in self.access.read if r[0] == self.observer))
        self.assertEqual(rt.view(self.observer), visible[3])
        for other in (self.source, self.device):
            with self.assertRaises(PermissionError):
                rt.view(other)

    def test_latest_value_samples_and_same_window_competition_differ(self):
        self.load()
        _, commands = self.run_native(pulses(12, 6))
        assignments = [c for c in commands if c['op'] == 'assign']
        rt = Runtime(self.ir, lambda: self.access, initial=self.initial)
        window = self.windows[1]
        def readings(batch):
            return [e['result']['accepted'][0]['fields'][self.fields['violet']]
                    for e in rt.preview(batch)['events'] if e['scope'] == self.observer and 'result' in e]
        self.assertEqual(readings(assignments + [window]), [2])
        self.assertEqual(readings(commands), [4, 2])
        with self.assertRaisesRegex(ValueError, 'invalid route selection'):
            rt.preview(assignments + [dict(window, routes=window['routes'] * 2)])

        # The existing lower-level authorized pipeline accepts multiple snapshots on one route.
        auth = Authority(self.ir, approve(self.ir))
        route, = window['routes']
        session = auth.bind(endpoints(auth, route))
        for order in (assignments, assignments[::-1]):
            pipe = session.pipeline()
            ticket = pipe.project(route, [(a['fields'], {}) for a in order], arbitration='a0',
                                  values=rt.view(self.observer)['metrics'], held=[])
            best, = pipe.deliver(ticket, target=self.observer)['accepted']
            self.assertEqual(best['fields'], {self.fields['violet']: 4})
        self.assertEqual(rt.view(self.observer)['windows'], {})
        self.assertEqual(rt.revision, 0)

    def test_same_guard_effect_does_not_append_dynamic_content(self):
        self.load()
        snapshots = []
        for distance in (6, 12):
            _, commands = self.run_native(pulses(distance))
            rt = Runtime(self.ir, lambda: self.access, initial=self.initial)
            rt.commit(commands, expected_revision=0)
            view = rt.view(self.observer)
            accepted, = view.pop('windows')['a0']['accepted']
            self.assertEqual(accepted['fields'], {self.fields['violet']: distance // 3})
            self.assertEqual(view['selections'][self.fields['previous']],
                             {'summary': 'old summary', 'edge': 'old link'})
            snapshots.append(view)
        self.assertEqual(*snapshots)

    def test_text_is_local_not_a_projection_field(self):
        self.load()
        rt = Runtime(self.ir, lambda: self.access)
        field = self.fields['claim']
        rt.commit([dict(op='assign', scope=self.source, fields={field: '安娜'})], expected_revision=0)
        self.assertEqual(rt.view(self.source)['fields'][field], '安娜')
        story, package = declarations()
        package['projections'][1]['lod_levels'][0]['fields'].append('claim')
        with self.assertRaises(VerifierError) as caught:
            compile_fixture(story, [package])
        self.assertEqual(caught.exception.code, errors.E_TYPE_MISMATCH)
        self.assertTrue(caught.exception.path.endswith('/lod_levels/0/fields/1'))

    def test_domain_adapter_retains_delivered_words_without_identification(self):
        ir, report, access = load_domain('redstone', 'cognition', 'human', 'mine')
        store = ProgramStore()
        self.addCleanup(store.close)
        rt = PersistentRuntime.create(ir, lambda: access, store)
        observer = MindTimeline(rt, report, 'mick', gains={'audio': 100})
        before = observer.view()
        # This API takes already delivered evidence; it does not infer audibility.
        def hear(mind):
            return [mind.observe('visitor', words=words) for words in ('我叫安娜。', '我叫米克。', None)]

        first, second, absent = observer.commit(hear, expected_revision=0)['result']
        self.assertIsNone(absent)
        view = MindTimeline(rt, report, 'mick', gains={'audio': 100}).view()
        self.assertEqual(set(view['speech']), {first, second})
        for key, words in [(first, '我叫安娜。'), (second, '我叫米克。')]:
            channels = view['speech'][key]
            self.assertEqual(channels['verbatim']['text'], words)
            self.assertEqual(channels['anchor']['status'], 'uninterpreted')
        self.assertEqual(view['assertions'], before['assertions'])
        self.assertEqual(view['episodes'], before['episodes'])

    def start(self, observer):
        self.load(observer)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'pulse.sqlite'
        self.db = NativeDB(self.path, 'rwc')
        self.addCleanup(self.db.close)
        self.host = SimpleNamespace(check=lambda ref: SimpleNamespace(execution='isolated'))
        turn = TurnBinding('pulse/1', self.ir, lambda: self.access, self.host, self.contracts,
                           lambda actor, intent, rows: self.commands(rows), lambda read: {},
                           lambda intent, facts, text: text == 'Measured.', lambda intent, facts: 'Measured.')
        self.db.binding = Binding('pulse', turn, initial=self.initial)
        # The binding admits actions, not arbitrary routes/changes. Start at the measured location.
        opening = dict(self.root, characters=self.room['characters'], passages=self.room['passages'],
                       world=dict(self.root['world'], location=self.room['world']['location']))
        self.db.start_facts(opening)
        store = TimelineStore(self.db)
        return PersistentRuntime.open(self.ir, lambda: self.access, store, contracts=self.contracts)

    def fork(self, rt):
        self.db.fork('side', rt.head)
        return PersistentRuntime.open(self.ir, lambda: self.access, rt.store, 'side', contracts=self.contracts)

    def prepare(self, rt, draft, host=None):
        before = self.db.info()
        position = before['branches'][rt.branch]
        intent = {k: draft[k] for k in ('input', 'minutes', 'actions')}
        options = dict(branch=rt.branch, expected=position, request_id=uuid4().hex)
        outcomes = self.db.play(intent, preview=True, **options)['result']['outcomes']
        commands = self.commands(outcomes)
        preview = rt.preview(commands)
        self.assertEqual(preview['pending'] is not None, bool(self.contracts))
        if host is not None:
            self.host.infer = host.infer
        finish = self.db.play(intent, publish=lambda publish: publish, **options)
        self.assertEqual(self.db.info(), before)

        def commit():
            result = finish()['result']
            self.assertEqual(self.db.read(result['node'], 'turn', 'outcomes'), outcomes)
            self.assertEqual(rt.head, result['node'])
            self.assertEqual(rt.revision, result['revision'])
            self.assertFalse(rt.store.load(rt.branch)['execution']['pending'])
            return preview['events']
        return commit

    def test_revocation_after_prepare_rolls_back_both_roots(self):
        rt = self.start('automatic')
        before = rt.store.load('main')
        commit = self.prepare(rt, pulses(6, 12))
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            commit()
        self.assertEqual(rt.store.load('main'), before)
        self.assertEqual(self.db.read(rt.head, 'components'), self.room['components'])

    def test_automatic_journal_shared_publication_and_branch_isolation(self):
        rt = self.start('tracked')
        self.assertFalse(self.contracts)
        slot = self.fields['observations']
        violet = self.fields['violet']
        commit = self.prepare(rt, pulses(6, 12, 6))
        self.assertNotIn('journals', rt.view(self.observer))
        events = commit()
        self.assertEqual(sum('transform' in event for event in events), 1)
        self.assertEqual(rt.dispatch(), [])
        with self.assertRaises(Conflict):
            commit()
        side = self.fork(rt)
        self.prepare(side, pulses(12))()
        before = rt.store.load('main')
        with self.assertRaisesRegex(ValueError, 'frame journal full'):
            self.prepare(rt, pulses(12, 6))
        self.assertEqual(rt.store.load('main'), before)
        self.db.close()
        db = NativeDB(self.path, 'ro')
        self.addCleanup(db.close)
        before = db.info()
        for name, values in [('main', [2, 4, 2]), ('side', [2, 4, 2, 4])]:
            reader = PersistentRuntime.open(self.ir, lambda: self.access, TimelineStore(db), name)
            observer = reader.view(self.observer)
            self.assertEqual(observer['fields'], {self.fields['latest']: values[-1]})
            self.assertNotIn('details', observer['selections'][self.fields['previous']])
            rows = observer['journals'][slot]
            self.assertEqual(rows, [dict(logical_event=f'frame:{i}', at=None, result={violet: v})
                                    for i, v in enumerate(values)])
            self.assertNotIn('journals', reader.view(self.device))
        self.assertEqual(db.info(), before)

    def test_accepted_evidence_appends_via_contract_reopens_and_forks(self):
        rt = self.start('recording')
        calls = []

        def infer(envelope):
            self.assertFalse(self.db.in_transaction)
            item, = envelope['payload']['stimuli']
            calls.append(item['value'])
            return {'evidence': [item['alias']]}

        host = SimpleNamespace(infer=infer)
        branch = self.fork(rt)
        self.prepare(rt, pulses(6, 12, 6), host)()
        self.assertEqual(calls, [2, 4, 2])
        self.assertNotIn('journals', branch.view(self.observer))
        self.prepare(branch, pulses(12, 12), host)()
        self.assertEqual(calls, [2, 4, 2, 4, 4])
        self.db.close()

        db = NativeDB(self.path, 'ro')
        self.addCleanup(db.close)
        before = db.info()
        self.access = replace(self.access, read=frozenset(r for r in self.access.read if r[0] == self.observer),
                              write=frozenset(), routes=frozenset())
        for name, expected in [('main', [2, 4, 2]), ('side', [4, 4])]:
            reader = PersistentRuntime.open(self.ir, lambda: self.access, TimelineStore(db), name,
                                            contracts=self.contracts)
            view = reader.view(self.observer)
            journal = view['journals'][self.fields['observations']]
            self.assertEqual([row['result'] for row in journal], [{'violet': v} for v in expected])
            self.assertEqual(view['windows']['a0']['accepted'][0]['fields'], {self.fields['violet']: expected[-1]})
            with self.assertRaises(PermissionError):
                reader.view(self.source)
        self.assertEqual(db.info(), before)
