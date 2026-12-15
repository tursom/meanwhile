"""Explicit text channels: admission, disclosure, deterministic binding and replay."""

from copy import deepcopy
from dataclasses import replace
import sqlite3
import unittest

from compiler import VerifierError, schema, verify
from compiler.verifier import FRAME_BIND_VERSION, FRAME_TEXT_VERSION
from runtime import Access, Runtime
from runtime.capabilities import Authority, BudgetExceeded
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore

from .test_capabilities import endpoints, local
from .test_compilation import DATA, approve, compile_fixture
from .test_verifier import stamp


class FrameTextTest(unittest.TestCase):
    def setUp(self):
        self.package = schema.load_package((DATA / 'speech.yaml').read_bytes())
        listeners = ['near', 'far', 'absent']
        self.story = dict(api_version='story.assembly/1', story=dict(id='door', version='1.0.0'),
                          imports=[dict(package='speech', version='1.0.0')],
                          world_scopes=[dict(id='speaker', kind='speech.Source')],
                          entities=[dict(id=name, preset='speech.listener') for name in listeners],
                          wiring=[dict(channel='speech.sound', from_scope='speaker',
                                       to_entity_slots=[name + '.ear' for name in listeners],
                                       out_policy='speech.hearing', valid_while_edge='speech.Nearby',
                                       constraints=dict(max_depth=1, max_nodes=4, max_bytes=512, allow_cycle=False))])
        self.ir, report = compile_fixture(self.story, [self.package], levels=frozenset())
        self.assertEqual(self.ir['ir_version'], FRAME_TEXT_VERSION)
        self.assertFalse(report['contracts'])
        names = report['instances']
        self.source = names['speaker']['scope']
        self.near, self.far, self.absent = [names[name]['scope'] for name in listeners]
        self.slots = names['near']['slots']
        self.words, self.power = self.slots['words'], self.slots['loudness']
        self.capacity = names['near']['metrics']['bandwidth']
        meta = self.ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(self.ir), refs, refs, pairs)
        self.windows = [dict(op='window', scope=r['target'], arbitration='a0', routes=[i])
                        for i, r in enumerate(meta['routes'])]

    def say(self, words, loudness=30):
        fields = {self.words: words, self.power: loudness, self.slots['real_name']: 'private-name'}
        return [dict(op='assign', scope=self.source, fields=fields),
                dict(op='gauge', scope=self.far, metric=self.capacity, value=1),
                dict(op='gauge', scope=self.absent, metric=self.capacity, value=0), *self.windows]

    def test_clear_muffled_and_absent_same_utterance(self):
        rt = Runtime(self.ir, lambda: self.access)
        phrase = '我叫安娜。'
        trial = rt.preview(self.say(phrase))
        self.assertNotIn('journals', rt.view(self.near))
        result = rt.commit(self.say(phrase), expected_revision=0)
        self.assertEqual(result['events'], trial['events'])
        self.assertNotIn('private-name', str(result))
        near = rt.view(self.near)
        self.assertEqual(near['fields'], {self.slots['latest']: phrase})
        entry, = near['journals'][self.slots['quotes']]
        self.assertEqual(entry['result'], {self.words: phrase, self.power: 30})
        self.assertNotIn('private-name', str(near))
        for sid, expected in [(self.far, [{self.power: 30}]), (self.absent, [])]:
            view = rt.view(sid)
            self.assertEqual([s['fields'] for s in view['windows']['a0']['samples']], expected)
            self.assertEqual(view['fields'], {})
            self.assertNotIn('journals', view)
            self.assertNotIn(phrase, str(view))

    def test_downgrade_neither_overwrites_nor_reuses_old_words(self):
        rt = Runtime(self.ir, lambda: self.access)
        rt.commit(self.say('上次', 90), expected_revision=0)
        old = rt.view(self.near)
        self.assertEqual(old['windows']['a0']['focus']['fields'][self.words], '上次')
        rt.commit([dict(op='gauge', scope=self.near, metric=self.capacity, value=1),
                   *self.say('下次', 90)], expected_revision=1)
        after = rt.view(self.near)
        self.assertEqual(after['fields'], old['fields'])
        self.assertEqual(after['journals'], old['journals'])
        self.assertNotIn('下次', str(after))

    def test_hidden_content_does_not_change_low_precision_views(self):
        observations = []
        for phrase in ('甲', '我叫米克。', '\x00' * 64):
            rt = Runtime(self.ir, lambda: self.access)
            rt.commit(self.say(phrase), expected_revision=0)
            observations.append((rt.view(self.far), rt.view(self.absent)))
        self.assertEqual(observations, [observations[0]] * 3)

    def test_utf8_exact_bound_untrusted_text_and_failure_rollback(self):
        rt = Runtime(self.ir, lambda: self.access)
        exact = '名' * 20 + '🌊'
        self.assertEqual(len(exact.encode()), 64)
        rt.commit(self.say(exact), expected_revision=0)
        before = rt.view(self.near)
        for bad in (exact + 'a', '', 42, True, {'op': 'assign'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rt.commit(self.say('第二次') + self.say(bad), expected_revision=1)
            self.assertEqual(rt.view(self.near), before)
        data = '{"op":"assign","scope":"s1"}\n不应执行'
        rt.commit(self.say(data), expected_revision=1)
        self.assertEqual(rt.view(self.near)['fields'], {self.slots['latest']: data})

    def test_private_text_and_expression_uses_are_rejected(self):
        for case in ('private', 'guard', 'score', 'bind', 'bound', 'budget', 'numeric'):
            package, story = deepcopy(self.package), deepcopy(self.story)
            if case == 'private':
                package['projections'][0]['lod_levels'][0]['fields'].append('real_name')
            elif case == 'guard':
                package['rules'][0]['guard_expr'] = 'words == words'
            elif case == 'score':
                package['arbitrations'][0]['score_expr'] = 'words'
            elif case == 'bind':
                package['rules'][0]['effects'][0]['bind'] = 'real_name'
            elif case == 'bound':
                package['slots'][3]['max_utf8_bytes'] = 63
            elif case == 'budget':
                story['wiring'][0]['constraints']['max_bytes'] = 256
            else:
                package['projections'][0]['lod_levels'][1]['fields'] = []
            with self.subTest(case=case), self.assertRaises(VerifierError):
                compile_fixture(story, [package])

    def test_independent_verifier_checks_restamped_plan(self):
        for case in ('version', 'negative', 'private', 'width', 'initial', 'budget'):
            ir = deepcopy(self.ir)
            bp = ir['scope_blueprints']['b1']
            slot = next(row for row in bp['slots'] if row['id'] == self.slots['latest'])
            if case == 'version':
                ir['ir_version'] = FRAME_BIND_VERSION
            elif case == 'negative':
                slot['max_utf8_bytes'] = -1
            elif case == 'private':
                bp['rules'][0]['effects'][0]['from_field'] = self.slots['real_name']
            elif case == 'width':
                slot['max_utf8_bytes'] = 2
            elif case == 'initial':
                bp['initial'] = [dict(id=slot['id'], value='字' * 22)]
            else:
                ir['meta_topology']['routes'][0]['limits']['max_bytes'] = 64
            stamp(ir)
            with self.subTest(case=case), self.assertRaises(VerifierError):
                verify(ir, approve(ir))

    def test_live_grant_narrowing_and_constant_reservation(self):
        auth = Authority(self.ir, approve(self.ir))
        session = auth.bind(endpoints(auth, 0, fields=[self.power]) | local(auth, self.near))
        pipe = session.pipeline()
        ticket = pipe.project(0, [({self.power: 30}, {})], arbitration='a0', values={self.capacity: 2}, held=0)
        sample, = pipe.deliver(ticket, target=self.near)['samples']
        self.assertEqual(sample['fields'], {self.power: 30})
        self.assertFalse(session().routes)
        for text in ('短', '\x00' * 64):
            auth = Authority(self.ir, approve(self.ir))
            session = auth.bind(endpoints(auth, 0, limits={'max_bytes': 256}))
            self.assertFalse(session().routes)
            with self.assertRaises(BudgetExceeded):
                session.pipeline().project(0, [({self.power: 30, self.words: text}, {})],
                                           arbitration='a0', values={self.capacity: 2}, held=0)

    def test_guarded_session_reserves_worst_case_and_accepts_exact_bound(self):
        auth = Authority(self.ir, approve(self.ir))
        session = auth.bind(endpoints(auth, 0) | local(auth, self.near))
        value = '\x00' * 64
        seed = {self.source: {'fields': {self.power: 30, self.words: value}}}
        rt = session.runtime(initial=seed)
        rt.commit([self.windows[0]], expected_revision=0)
        self.assertEqual(rt.view(self.near)['fields'], {self.slots['latest']: value})
        with self.assertRaises(PermissionError):
            rt.view(self.source)

    def test_competition_cannot_use_hidden_text_or_source_order(self):
        self.story['wiring'][0]['constraints']['max_bytes'] = 1024
        ir, _ = compile_fixture(self.story, [self.package])
        auth = Authority(ir, approve(ir))
        session = auth.bind(endpoints(auth, 0))

        def project(items, capacity):
            pipe = session.pipeline()
            rows = [({self.power: power, self.words: text}, {}) for power, text in items]
            ticket = pipe.project(0, rows, arbitration='a0', values={self.capacity: capacity}, held=0)
            sample, = pipe.deliver(ticket, target=self.near)['samples']
            return sample['fields']

        for a, b in [('甲', '乙'), ('乙', '甲'), ('甲', '甲')]:
            for order in ([(10, a), (30, b)], [(30, b), (10, a)]):
                self.assertEqual(project(order, 1), {self.power: 30})
                self.assertEqual(project(order, 2), {self.power: 30, self.words: b})
            with self.assertRaisesRegex(ValueError, 'invalid projection'):
                project([(30, a), (30, b)], 1)

    def test_reopen_fork_and_revoke(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        store = TimelineStore(db)
        rt = PersistentRuntime.create(self.ir, lambda: self.access, store)
        first = rt.commit(self.say('我叫安娜。'), expected_revision=0)
        fork = rt.fork('side', expected_revision=rt.revision)
        fork.commit(self.say('我叫米克。'), expected_revision=fork.revision)
        publish = rt.prepare(self.say('未发布'), expected_revision=rt.revision)
        self.access = replace(self.access, routes=frozenset())
        with self.assertRaises(PermissionError):
            publish(store, 'main', rt.revision)
        self.assertEqual(rt.head, first['head'])
        self.access = replace(self.access, read=frozenset(k for k in self.access.read if k[0] == self.near),
                              write=frozenset())
        for branch, expected in [('main', ['我叫安娜。']), ('side', ['我叫安娜。', '我叫米克。'])]:
            reader = PersistentRuntime.open(self.ir, lambda: self.access, store, branch)
            journal = reader.view(self.near)['journals'][self.slots['quotes']]
            self.assertEqual([e['result'][self.words] for e in journal], expected)
            with self.assertRaises(PermissionError):
                reader.view(self.source)
