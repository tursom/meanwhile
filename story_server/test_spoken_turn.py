"""Bound native speech, with real ordered actions and a disposable HTTP story."""

from dataclasses import replace

from .test_http import IsolatedHTTP, MAIN
from .turn_binding import TurnBinding
from . import turn_execution
from compiler import schema
from domains.speech import Hearing
from runtime import Access
from runtime.host import Capabilities, Host
from runtime.store import TimelineStore
import story
import timeline
from test_native_facts import close, say, street
from tests.compiler.test_compilation import DATA, approve, bindings, compile_fixture


class SpokenTurnTest(IsolatedHTTP):
    features = frozenset({'execution'})

    def setUp(self):
        super().setUp()
        self.grant_model('execution')
        package = schema.load_package((DATA / 'speech.yaml').read_bytes())
        assembly = dict(api_version='story.assembly/1', story=dict(id='street', version='1.0.0'),
                        imports=[dict(package='speech', version='1.0.0')],
                        world_scopes=[dict(id='speaker', kind='speech.Source')],
                        entities=[dict(id='ear', preset='speech.listener')],
                        wiring=[dict(channel='speech.sound', from_scope='speaker', to_entity_slots=['ear.ear'],
                                     out_policy='speech.hearing', valid_while_edge='speech.Nearby',
                                     constraints=dict(max_depth=1, max_nodes=4, max_bytes=512, allow_cycle=False))])
        ir, report = compile_fixture(assembly, [package], levels=frozenset())
        names, meta = report['instances'], ir['meta_topology']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        access = Access(approve(ir), refs, refs, pairs)
        root = street()
        generations = root['generations']
        ear = names['ear']
        self.fields = ear['slots']
        self.channel = Hearing('tursom', generations['character:tursom'], 'anna', generations['character:anna'],
                               names['speaker']['scope'], ear['scope'], 0, self.fields['loudness'],
                               self.fields['words'], ear['metrics']['bandwidth'], 'a0')
        self.binding = TurnBinding.assemble(
            assembly, [package], bindings=bindings(assembly), authority=lambda: access,
            host=Host(attest=Capabilities, contracts={}), policies={}, ref='speech-test/1',
            sample=self.channel.sample, plan=self.channel.plan, project=lambda read: {}, render=self.render,
            validate=lambda intent, facts, text: text == self.render(intent, facts))
        self.path = story.slot('测试档')
        with story.database(self.path, 'rwc') as db, db:
            timeline.schema(db)
            self.identity = self.binding.start(db, root)
        turn_execution.install(self.identity, self.binding, model_id='test')
        self.addCleanup(turn_execution.install, self.identity, None)
        version = self.call(MAIN + '/studio', token='admin')['version']
        self.body = dict(version=version, request_id='speech-1', intent=dict(
            input='不要把叙事指导当台词', minutes=1, actions=[say(), close()]))

    @staticmethod
    def render(intent, facts):
        return '\n'.join(a['params']['words'] if a['type'] == 'speech.Say' else '关门。'
                         for a in intent['actions'])

    def snapshot(self):
        with story.database(self.path) as db:
            return TimelineStore(db).load('main')

    def execute(self, expected=200, **kwargs):
        body = self.body if kwargs.get('replayed') else self.confirmed_execution(MAIN, self.body)
        return self.call(MAIN + '/turn-executions', body, 'admin', expected, **kwargs)

    def test_speak_then_close_preview_commit_and_retry(self):
        before = self.snapshot()
        trial = self.call(MAIN + '/assist', dict(version=self.body['version'], execution=True,
                                                mode='full', draft=self.body['intent']), 'admin')
        self.assertEqual(trial['status'], 'requires_execution')
        self.assertNotIn('loudness', str(trial))
        self.assertEqual(self.snapshot(), before)
        receipt = self.execute(replayed=False)
        self.assertEqual(self.execute(replayed=True), receipt)
        self.assertNotIn('loudness', str(receipt))
        self.assertIn('我叫安娜。', receipt['rendered'])
        snapshot = self.snapshot()
        ear = snapshot['state'][self.channel.target]
        row, = ear['journals'][self.fields['quotes']]
        self.assertEqual(row['result'], {self.fields['words']: '我叫安娜。', self.fields['loudness']: 80})
        self.assertEqual(snapshot['revision'], 1)
        self.assertEqual(snapshot['execution']['resolved'], {})

    def test_close_then_speak_only_delivers_sound(self):
        self.body['intent']['actions'].reverse()
        self.execute()
        ear = self.snapshot()['state'][self.channel.target]
        self.assertNotIn('journals', ear)
        sample, = ear['windows']['a0']['samples']
        self.assertEqual(sample['fields'], {self.fields['loudness']: 35})
        self.assertNotIn('安娜', str(ear))

    def test_failed_action_and_wrong_speaker_publish_nothing(self):
        before = self.snapshot()
        for action in (dict(say(), roles=dict(actor='character:tursom', room='scene:entrance')),
                       dict(say(), roles=dict(actor='character:anna', room='scene:entrance'))):
            self.body['intent']['actions'] = [action]
            self.call(MAIN + '/assist', dict(version=self.body['version'], execution=True,
                                             draft=self.body['intent']), 'admin', 400)
            self.assertEqual(self.snapshot(), before)

    def test_last_moment_drift_rolls_back_native_node_and_program(self):
        samples = []
        def changed(point, kind, value):
            fact = self.channel.sample(point, kind, value)
            if fact:
                samples.append(fact)
                if len(samples) == 3:  # Actual dispatch after planning and same-baseline verification.
                    return dict(fact, loudness=0)
            return fact

        before = self.snapshot()
        image = self.path.read_bytes()
        turn_execution.install(self.identity, replace(self.binding, sample=changed), model_id='test')
        body = self.confirmed_execution(MAIN, self.body)
        samples.clear()
        self.call(MAIN + '/turn-executions', body, 'admin', 409)
        self.assertEqual(len(samples), 3)
        self.assertEqual(self.snapshot(), before)
        self.assert_unchanged_root(image)
        with story.database(self.path) as db:
            self.assertIsNone(db.receipt(self.body['request_id']))
