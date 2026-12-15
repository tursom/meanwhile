"""COGNITION.md: fixed semantic replies, real compilation, projections and reductions."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sqlite3
import unittest

from compiler_v8 import canonical, schema
from domains_v8.cognition import ENCODING, reducer
from domains_v8.mind import Mind
from domains_v8.perception import loudness
from runtime_v8 import Access, Runtime
from runtime_v8.persistent import PersistentRuntime
from runtime_v8.store import TimelineStore
from runtime_v8.tasks import BadProposal, Blocked, Contract, Deliveries, reduce_proposal, subject_view

from .test_compilation import approve, compile_fixture


CONTENT = Path(__file__).resolve().parents[3] / 'content_v8'


def load(story, *packages):
    assembly = schema.load_assembly((CONTENT / f'{story}.yaml').read_bytes())
    inputs = [schema.load_package((CONTENT / f'{name}.yaml').read_bytes()) for name in packages]
    ir, report = compile_fixture(assembly, inputs)
    meta = ir['meta_topology']
    refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
    pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
    return ir, report, Access(approve(ir), refs, refs, pairs)


def event(signal, salience=20, surprise=5, **features):
    return dict(signal=signal, salience=salience, surprise=surprise, **features)


GAUGE = [event('gauge', reading=773), event('clock', second=63720)]
PASS = [event('passing', 28, 15, entity_id='vance', carries='caliper', turned_back=False),
        event('footsteps', loudness=22)]
CLATTER = [event('clatter', 88, 85, loudness=80)]
TURN = [event('retreating', face='vance'), event('on_grid', serial=901)]
NEAR = [event('caliper', serial=901)]
BOOTS = [event('boots')]


def proposal(kind, evidence, certainty, source='inferred', **fields):
    return dict(claims=[dict(kind=kind, label='a', evidence=evidence, perceived_source=source,
                             certainty=certainty, **fields)])


def answer(payload):
    refs = {s['type']: s['alias'] for s in payload['stimuli']}
    return dict(claims=[
        dict(label='a', kind='clatter_and_tool', perceived_source='perceived', certainty='0.94',
             evidence=[refs['sharp_metallic_clatter'], refs['small_metal_tool']]),
        dict(label='b', kind='white_figure', perceived_source='perceived', certainty='0.62',
             evidence=[refs['humanoid_figure'], refs['retreating_figure']]),
        dict(label='c', kind='possible_eavesdropping', premises=['a', 'b'],
             perceived_source='inferred', certainty='0.55')])


WEAK = proposal('possible_identity', ['s0', 's1'], .60)
STRONG = proposal('linked_identity', ['s0', 's1', 's2', 'p0'], .88)
REBUILD = proposal('recalled_detail', ['s0'], .84, 'perceived', text='他当时转角时似乎回头冷冷盯了我一眼。')


class Redstone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ir, cls.report, cls.access = load('redstone', 'cognition', 'human', 'mine')

    def mick(self, *, records=((901, '万斯'),), held=82):
        return Mind(self.ir, self.report, 'mick', lambda: self.access, audit=lambda: self.access.read,
                    gains=dict(visual=100, audio=100, instrument=100), held=held, records=records)

    def investigator(self):
        return Mind(self.ir, self.report, 'investigator', lambda: self.access, gains=dict(audio=35))

    def capture(self, m):
        m.sample(GAUGE, instrument=True)
        m.sample(PASS)
        m.sample(CLATTER)
        m.sample(TURN)
        return m.encoding_payload()

    def encode(self, m):
        return m.encode(answer(self.capture(m)))

    def identify(self, m, key):
        self.assertTrue(m.report(key, '万斯', '穿白大褂在岩芯库附近转悠', 76))
        self.assertFalse(m.identify(key, '19:42', WEAK))
        m.sample(NEAR)
        self.assertTrue(m.identify(key, '19:50', STRONG))

    def rehearse(self, m, key):
        for delta, score, action in [(120, 85, 'first'), (240, 80, 'second')]:
            m.advance(delta)
            self.assertEqual(m.view()['episodes'][key]['retention'], score)
            self.assertTrue(m.rehearse(key, action))
            self.assertFalse(m.rehearse(key, action))
            self.assertEqual(m.view()['episodes'][key]['retention'], 100)

    def test_redstone_three_years(self):
        m, i = self.mick(), self.investigator()
        reality = deepcopy(PASS)
        m.sample(GAUGE, instrument=True)
        self.assertFalse(i.sample(GAUGE, instrument=True)['samples'])
        low = m.sample(reality)
        self.assertEqual((low['held'], low['free'], low['tasks']), (82, 6, []))
        sil, = low['samples']
        self.assertEqual((sil['cost'], sil['score']), (12, 43))
        self.assertEqual(sil['features'], dict(type='humanoid_figure', color='white', motion='passing_behind'))
        self.assertFalse(i.sample(reality)['samples'])
        self.assertIsNone(m.encoding_payload())
        high = m.sample(CLATTER)
        self.assertEqual((high['held'], high['focus']['cost'], high['focus']['score']), (25, 75, 100))
        self.assertEqual(len(high['tasks']), 1)
        self.assertEqual(loudness(80, 35), 28)
        far = i.sample(CLATTER)
        self.assertEqual(far['tasks'], [])
        self.assertEqual(i.view()['current'], [dict(type='dull_metallic_sound', direction='core_vault')])
        other = i.view()
        m.sample(TURN)
        payload = m.encoding_payload()
        self.assertEqual([s['type'] for s in payload['stimuli']], ['sharp_metallic_clatter', 'humanoid_figure',
                         'retreating_figure', 'small_metal_tool'])
        self.assertEqual(payload['active_priors'][1]['name'], '万斯')
        for private in ('serial', 'caliper', 'turned_back', 'entity_id', 'vance', '773', '63720'):
            self.assertNotIn(private, str(payload))
        key = m.encode(answer(payload))
        original = m.view()['episodes'][key]
        details = original['details']
        self.assertEqual((details['reading'], details['second']), (773, 63720))
        self.assertEqual([c['certainty'] for c in details['claims']], [9400, 6200, 5500])
        self.assertEqual([c['epistemic_source'] for c in m.inspect()['episodes'][key]['selection']['details']['claims']],
                         ['perceived', 'perceived', 'inferred'])
        self.assertNotIn('万斯', str(original))
        self.assertNotIn('epistemic_source', str(m.view()))
        self.identify(m, key)
        current = m.view()['episodes'][key]
        link, = current['identities']['links']
        self.assertEqual((link['type'], link['discovered_at'], link['certainty']), ('IdentifiedAs', '19:50', 8800))
        self.assertEqual(current['details'], details)
        self.assertEqual(link['source'], details['claims'][1]['subject'])
        self.assertEqual(current['identities']['nodes'][link['source']]['status'], 'superseded')
        self.assertEqual(i.view(), other)
        self.rehearse(m, key)
        self.assertEqual(m.advance(735), [(856, key, 'gist')])
        gist = m.view()['episodes'][key]
        self.assertEqual((gist['form'], gist['retention']), ('gist', 55))
        self.assertIn('后来推断是万斯', gist['summary'])
        for lost in ('773', '63720', 'sequence', 'passing_behind', '901', 'details'):
            self.assertNotIn(lost, str(gist))
        m.sample([event('clatter', 65, 25, loudness=80, object='wrench')])
        before = m.inspect()
        for _ in range(3):
            candidates = m.candidates()
            self.assertEqual([(c['id'], c['score']) for c in candidates], [(key, 10000), ('vigilance', 6500)])
            selected = candidates[0]
            self.assertEqual(m.recall_payload(selected)['stimuli'], [dict(alias='s0', type='gist', text=gist['summary'])])
            m.recall(selected, 'meeting', proposal=REBUILD, preview=True)
        self.assertEqual(m.inspect(), before)
        self.assertTrue(m.recall(selected, 'meeting', proposal=REBUILD))
        self.assertFalse(m.recall(selected, 'meeting', proposal=REBUILD))
        now = m.view()['episodes'][key]
        self.assertEqual(now['retention'], 75)
        self.assertNotIn('details', now)
        detail, = now['reinterpretations']
        self.assertEqual((detail['type'], detail['perceived_source'], detail['certainty']), ('Reinterprets', 'perceived', 8400))
        self.assertEqual(m.inspect()['episodes'][key]['reinterpretations'][0]['epistemic_source'], 'reconstructed')
        self.assertNotIn('epistemic_source', str(now))
        self.assertFalse(reality[0]['turned_back'])
        self.assertNotIn('盯', str(original))

    def test_counterfactual_source_and_peripheral_budget(self):
        m, alternate = self.mick(), self.mick()
        self.assertEqual(self.mick(held=89).sample(PASS)['samples'], [])
        for _ in range(2):
            one = m.sample(PASS)
            two = alternate.sample([dict(reachable=False)] * 99 + [PASS[1], dict(PASS[0], entity_id='other')])
            self.assertEqual(one, two)
            self.assertEqual(one['free'], 6)
        for person in (m, alternate):
            person.sample(CLATTER)
            person.sample(TURN)
        self.assertEqual(m.encoding_payload(), alternate.encoding_payload())

    def test_recall_requires_current_evidence_and_only_strengthens_selected_core(self):
        m = self.mick()
        key = self.encode(m)
        other = self.encode(m)
        m.advance(200)
        self.assertNotIn('details', m.view()['episodes'][key])
        m.sample(BOOTS)
        m.associate('boots', key, weight=7500)
        stale, = m.candidates()
        m.sample(BOOTS)
        with self.assertRaises(ValueError):
            m.recall(stale, 'stale')
        selected, = m.candidates()
        self.assertEqual(selected['score'], 7500)
        m.recall(selected, 'ok')
        self.assertEqual(m.view()['episodes'][other]['retention'], 75)
        self.assertEqual(m.view()['episodes'][key]['retention'], 95)
        self.assertNotIn('details', m.view()['episodes'][key])

    def test_verified_contract_and_delivery(self):
        m = self.mick()
        payload = self.capture(m)
        contract = Contract(ENCODING, reducer)
        record = dict(id='call', payload=payload, version=contract.version, contract=ENCODING,
                      execution='isolated', max_output_tokens=1024, projection_cid=canonical.digest(payload))
        dispatch = Deliveries()
        first = dispatch.issue(record, 'key', 'main', 1)
        second = dispatch.issue(record, 'key', 'main', 1, retry=True)
        self.assertNotEqual(first['payload'], second['payload'])
        with self.assertRaises(PermissionError):
            dispatch.accept(first['delivery_token'], 'main', 1, 'isolated')
        lease = dispatch.accept(second['delivery_token'], 'main', 1, 'isolated')
        with self.assertRaises(ValueError):
            lease.normalize(answer(first['payload']))
        proposal = lease.normalize(answer(second['payload']))
        result = reduce_proposal(contract, record, proposal)
        self.assertEqual(result, reducer(answer(payload), payload, ENCODING))
        self.assertNotIn('epistemic_source', str(subject_view(result)))
        self.assertNotIn('evidence', str(subject_view(result)))

    def test_frozen_encoding_to_journal(self):
        m = self.mick()
        payload = self.capture(m)
        names = self.report['instances']
        world, owner = names['reality'], names['mick']
        sid = owner['scope']
        route, = [n for n, r in enumerate(self.ir['meta_topology']['routes']) if r['target'] == sid]
        f = world['slots']
        frame = {f['salience']: 88, f['sensory_surprise']: 85, f['signal']: 3, f['detail']: 0}
        # One host-approved invocation site: the trigger is the acoustic frame,
        # the domain input includes the preceding and orienting samples too.
        def project(source):
            self.assertEqual(source['stimulus'], frame)
            return payload
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        store = TimelineStore(db)
        contracts = {self.report['contracts'][ENCODING]: Contract(ENCODING, reducer, project)}
        rt = PersistentRuntime.create(self.ir, lambda: self.access, store, contracts=contracts)
        commands = [dict(scope=world['scope'], op='assign', fields=frame),
                    dict(scope=sid, op='window', routes=[route], arbitration='a0')]
        root = rt.head
        self.assertIsNotNone(rt.preview(commands)['pending'])
        self.assertEqual((rt.dispatch(), rt.head), ([], root))
        self.assertEqual(rt.commit(commands, expected_revision=0, defer=True)['queued'], 1)
        with self.assertRaises(Blocked):
            rt.commit([dict(scope=sid, op='advance', metric=owner['metrics']['sleep_cycles'], delta=1)],
                      expected_revision=1)
        first, = rt.dispatch()
        wrong = answer(first['payload'])
        wrong['claims'][1]['evidence'][0] = first['payload']['active_priors'][1]['alias']
        with self.assertRaises(BadProposal):
            rt.reply(first['delivery_token'], wrong)
        self.assertNotIn('journals', rt.view(sid))
        payload['active_priors'].clear()
        second, = rt.dispatch()
        self.assertEqual(len(second['payload']['active_priors']), 2)
        token, accepted = second['delivery_token'], answer(second['payload'])
        self.assertTrue(rt.reply(token, accepted)['applied'])
        self.assertFalse(rt.reply(token, accepted)['applied'])
        entry, = rt.view(sid)['journals'][owner['slots']['observations']]
        self.assertNotIn('epistemic_source', str(entry))
        self.assertNotIn('evidence', str(entry))
        self.assertEqual(entry['result']['claims'][2]['certainty'], 5500)
        audit, = store.load('main')['execution']['resolved'].values()
        self.assertEqual(audit['result']['claims'][2]['epistemic_source'], 'inferred')

    def test_bad_proposals_never_partially_encode(self):
        m = self.mick()
        payload = self.capture(m)
        before = m.inspect()
        for index, patch in [(0, dict(epistemic_source='imagined')), (1, dict(evidence=['p1', 's2'])),
                             (1, dict(evidence=['reality/vance', 's2'])), (1, dict(evidence=['s0', 's3'])),
                             (0, dict(evidence=['s0', 's0'])), (0, dict(label='b')), (2, dict(premises=['b', 'c'])),
                             (2, dict(perceived_source='perceived')), (1, dict(kind='saw_vance_drop_caliper')),
                             *[(0, dict(certainty=v)) for v in (True, -1, 1.01, 'NaN', float('nan'))]]:
            reply = answer(payload)
            reply['claims'][index].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                m.encode(reply)
        self.assertEqual(m.inspect(), before)
        payload['stimuli'][1]['color'] = 'black'
        with self.assertRaises(ValueError):
            reducer(answer(payload), payload, ENCODING)

    def test_no_merge_without_attribution_and_revise(self):
        for records in [(), ((901, '万斯'), (901, '乙'))]:
            m = self.mick(records=records)
            k = self.encode(m)
            self.assertFalse(m.report(k, '万斯', '白衣', 69))
            self.assertIsNone(m.identity_payload(k))
            m.report(k, '万斯', '白衣', 76)
            with self.assertRaises(ValueError):
                m.identify(k, '19:42', STRONG)
            m.sample(NEAR)
            if records:
                self.assertFalse(m.identify(k, '19:50', STRONG))
            else:
                with self.assertRaises(ValueError):
                    m.identify(k, '19:50', STRONG)
            self.assertFalse(m.view()['episodes'][k]['identities']['links'])
        m = self.mick()
        k = self.encode(m)
        self.identify(m, k)
        previous = m.view()['episodes'][k]
        current = previous['identities']['current']
        new = m.split(k, current, '编号误读')
        updated = m.view()['episodes'][k]
        self.assertNotEqual(new, current)
        self.assertEqual(updated['details'], previous['details'])
        self.assertEqual(updated['identities']['links'][0], previous['identities']['links'][0])

    def test_sleep_equivalence_protection_and_relearning(self):
        m = self.mick()
        key = self.encode(m)
        self.rehearse(m, key)
        fast, protected, alive = m.fork(), m.fork(), m.fork()
        self.assertEqual(fast.advance(1600), [(856, key, 'gist'), (1496, key, 'impression'), (1960, key, 'evictable')])
        for delta, score in [(495, 70), (1, 69), (639, 30), (1, 29), (463, 1)]:
            m.advance(delta)
            self.assertEqual(m.view()['episodes'][key]['retention'], score)
        self.assertNotIn('summary', m.view()['episodes'][key])
        m.advance(1)
        self.assertEqual(m.inspect(), fast.inspect())
        new = m.relearn('日记说有人在岩芯库掉了东西')
        self.assertNotEqual(new, key)
        self.assertEqual(m.inspect()['episodes'][new]['selection']['edge']['epistemic_source'], 'reported')
        m.sample(CLATTER)
        self.assertEqual([c['id'] for c in m.candidates()], ['vigilance'])
        for branch, protection in [(protected, 'keep_dormant'), (alive, 'keep_alive')]:
            branch.sample(BOOTS)
            branch.associate('boots', key, protection=protection)
            branch.advance(1600)
            self.assertEqual(branch.candidates(), [])
            branch.sample(BOOTS)
            self.assertEqual(branch.candidates()[0]['id'], key)
        self.assertEqual(alive.view()['episodes'][key]['form'], 'vivid')
        self.assertEqual(protected.view()['episodes'][key]['form'], 'dormant')
        self.assertIsNone(protected.recall_payload(protected.candidates()[0]))
        protected.detach('boots', key)
        self.assertNotIn(key, protected.view()['episodes'])

    def test_language_four_retention_paths(self):
        phrase = '以后我可能不会再回来了'
        for words, anchor in [(True, True), (True, False), (False, True), (False, False)]:
            m = self.mick()
            key = m.observe('visitor', words=phrase, movement=dict(object='coffee_machine'),
                            strength=dict(verbatim=3 if words else 2, anchor=2 if anchor else 1))
            # Same elapsed three days, five explicitly supplied sleep cycles.
            m.advance(5)
            channels = m.view()['speech'][key]
            self.assertNotIn('destination', channels['observed_fact'])
            payload = m.interpretation_payload(key)
            if not (words or anchor):
                self.assertIsNone(payload)
                continue
            self.assertEqual(phrase in str(payload), words)
            self.assertEqual('possible_departure' in str(payload), anchor)
            kind = ('interpret_context' if anchor else 'interpret_words') if words else 'reconstructed_words'
            m.interpret(key, proposal(kind, [s['alias'] for s in payload['stimuli']], .6,
                                      'inferred' if words else 'perceived', text='可能是告别'))
            result = m.inspect()['speech'][key]['interpretation']['value']
            self.assertEqual(result['at'], 5)
            self.assertEqual(result['epistemic_source'], 'inferred' if words else 'reconstructed')
        m = self.mick()
        key = m.observe('visitor', words=phrase, understands=False)
        self.assertEqual(m.view()['speech'][key]['anchor']['cues'], [])

    def test_exclusive_spans_and_confidence(self):
        m = self.mick()
        for who, place, start, end, source in [('a', 'kitchen', 1, 1, 'one'), ('a', 'lounge', 2, 3, 'two'),
                                              ('b', 'kitchen', 2, 3, 'one'), ('a', 'lounge', 2, 3, 'two')]:
            self.assertEqual(m.assert_fact(who, 'place', place, start, end, .90, source)['surprise'], 0)
        self.assertEqual(m.belief('a', 'place', 'lounge', 2), 9000)
        m.assert_fact('a', 'place', 'lounge', 2, 2, .5, 'three')
        self.assertEqual(m.belief('a', 'place', 'lounge', 2), 9500)
        result = m.assert_fact('a', 'place', 'mine', 3, None, .89, 'four', relevant=True)
        self.assertEqual(result, dict(surprise=89, review=True))
        self.assertTrue(all(c['valid_span']['start'] == c['valid_span']['end'] == 3 for c in m.view()['conflicts']))

    def test_authority_is_live_and_not_transitive(self):
        i, m = self.investigator(), self.mick()
        other = i.view()
        m.model('investigator', '他知道秘密')
        self.assertEqual(i.view(), other)
        with self.assertRaises(PermissionError):
            i.inspect()
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            m.sample(PASS)
        self.assertEqual(m.view()['current'], [])
        self.access = replace(self.access, read=frozenset())
        with self.assertRaises(PermissionError):
            m.view()

    def test_other_assemblies_run_without_domain_switch(self):
        ir, report, access = load('storage', 'machine')
        unit = report['instances']['unit']
        batch = [dict(scope=unit['scope'], op='share', weights=[2, 1], arbitration='a0')]
        result = Runtime(ir, lambda: access).commit(batch, expected_revision=0)
        self.assertEqual(result['events'][0]['result']['shares'], [7, 3])
        ir, report, access = load('reports', 'organization')
        names = report['instances']
        initial = {}
        for source, clearance in [('geology', 4), ('operations', 2)]:
            slots = names[source]['slots']
            initial[names[source]['scope']] = dict(fields={slots['clearance']: clearance,
                slots['priority']: 70, slots['classified_source']: 818})
        batch = [dict(scope=names['hq']['scope'], op='window', routes=[0, 1], arbitration='a0')]
        result = Runtime(ir, lambda: access, initial=initial).commit(batch, expected_revision=0)
        received, = result['events'][0]['result']['accepted']
        self.assertEqual(received['fields'], {names['hq']['slots']['priority']: 70})
