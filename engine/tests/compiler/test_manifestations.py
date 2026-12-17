"""Phase 4: compare the actual, scoped inputs after Native action settlement."""

from unittest.mock import Mock

from runtime import tasks
from runtime.cognition_scheduler import CognitionScheduler
from test_native_facts import say
from test_recall_pages import turn
from .test_cognition_scheduler import ConversationCase, QUESTION
from .test_phenomenal import normalize
from .test_subjective_patch import THOUGHT


WORDS = '我相信你。'
VOICE = dict(feature='vocal_tension', channel='auditory', part='voice', interval='ending', amplitude='slight')
SHOULDERS = dict(feature='shoulder_stiffness', channel='visual', part='shoulders', interval='during', amplitude='slight')


def proposal(payload, *, tension=True):
    attempt = dict(operation='speech.Say', arguments=dict(words=WORDS), performance=dict(tone='casual'))
    if tension:
        attempt['subjective_context'] = payload['associative_context'][0]['ref']
    return dict(graph_patch=dict(operations={}), action_attempts=[attempt])


class ManifestationTest(ConversationCase):
    charlie_card = 'residents.baizhi'

    def line(self, *args, **kwargs):
        return dict(say(*args, **kwargs), roles=dict(actor='character:bob', room='scene:street'))

    def configure(self, facts):
        facts['scenes']['street']['environment'].update(lighting='dim', noise='隐藏来源')
        facts['characters']['bob']['extensions']['visual_mark'] = dict(
            facts['characters']['anna']['extensions']['visual_mark'], value='灰色围巾')
        facts['items']['secret_key'] = dict(facts['items']['cigarette'], name='钥匙')
        facts['characters']['bob']['inventory'].append('secret_key')
        for who, sight, sound in [('tursom', 'blocked', 'open'), ('charlie', 'open', 'reduced')]:
            facts['characters'][who]['spatial']['scene'] = 'street'
            facts['components']['character:' + who]['play.SensoryDeprivation'] = dict(
                sight=sight, sound=sound, touch='open', speech='open', mobility='limited',
                state='active', safe_signal='暂停', duration=10)

    def start(self, s):
        key = self.ask(s)
        (_, envelope, box), = s.dispatch(budget=1)
        return key, box.registry.token, envelope['payload']

    def read(self, who, branch='main'):
        envelope, box = self.api.open(branch, who)
        return normalize(box.registry, envelope['payload'])[0]

    def test_hidden_conflict_and_plain_trust_are_indistinguishable(self):
        judge = Mock(return_value=[])
        results = []
        for branch, conflict in [('main', True), ('other', False)]:
            if not conflict:
                env, box = self.api.open(branch, 'anna')
                ref = env['payload']['associative_context'][0]['ref']
                self.api.submit(branch, box.registry.token, dict(operations=dict(revise=[
                    dict(target=ref, content='我完全相信他。')])))
            s = CognitionScheduler(self.api, branch, arbitrate=judge)
            key, token, payload = self.start(s)
            s.answer(token, proposal(payload, tension=conflict))
            result = s.resume(key)
            self.assertEqual(s.resume(key), result)
            for private in (THOUGHT, 'subjective_context', 'performance', 'casual', token):
                self.assertNotIn(private, str(self.db.read(result['node'], 'turn')))
                self.assertNotIn(private, str(result))
            results.append(self.read('bob', branch))
        self.assertEqual(results[0], results[1])
        self.assertIn(WORDS, str(results[0]))
        judge.assert_called_once_with(dict(scene={'setting': 'local_conversation', 'lighting': 'dim'}, words=WORDS,
                                           performance=dict(tone='casual'), tension=THOUGHT))

    def test_voluntary_rate_needs_no_judge(self):
        judge = Mock(side_effect=AssertionError('unexpected arbitration'))
        s = CognitionScheduler(self.api, arbitrate=judge)
        key, token, data = self.start(s)
        value = proposal(data, tension=False)
        value['action_attempts'][0]['performance']['rate'] = 'slow'
        s.answer(token, value)
        s.resume(key)
        line, = [r for r in self.read('bob')['new_perceptions'] if r.get('words') == WORDS]
        self.assertEqual(line['facets'], dict(speech_rate='slow'))
        judge.assert_not_called()

    def test_real_observers_and_self_after_reopen(self):
        self.epochs['tursom'] = 'player'
        self.api.enable('main', 'tursom')
        s = CognitionScheduler(self.api, arbitrate=lambda _: [VOICE, SHOULDERS])
        key, token, payload = self.start(s)
        s.answer(token, proposal(payload))
        s.resume(key)
        self.db.close()
        self.connect()
        for who, expected in [('bob', dict(vocal_tension='slight', shoulder_stiffness='slight')),
                              ('tursom', dict(vocal_tension='slight')), ('anna', {})]:
            data = self.read(who)
            line, = [r for r in data['new_perceptions'] if r.get('words') == WORDS]
            self.assertEqual(line.get('facets', {}), expected)
            if who == 'anna':
                self.assertEqual(line['precision'], 'self')
            else:
                self.assertNotIn('隐瞒', str(data))
        distant = self.read('charlie')['new_perceptions']
        self.assertTrue(distant)
        self.assertTrue(all(r['precision'] == 'muffled' and 'facets' not in r and 'words' not in r for r in distant))

    def test_refuse_actor_override_foreign_references_and_judgments(self):
        s = self.scheduler
        _, token, data = self.start(s)
        before = self.db.info()
        for forged in (dict(actor='bob'), dict(controlled_id='anna'), dict(result='鲍勃相信了我'),
                       dict(performance=dict(tone='casual', success=True)), dict(subjective_context='n0'),
                       dict(subjective_context=data['new_perceptions'][0]['ref'])):
            value = proposal(data)
            value['action_attempts'][0].update(forged)
            with self.assertRaises(tasks.BadProposal):
                s.answer(token, value)
            self.assertEqual(before, self.db.info())

    def test_judge_cannot_write_interpretation_and_retry_is_safe(self):
        judge = Mock(side_effect=[[dict(VOICE, interpretation='鲍勃相信了我')], [dict(VOICE, amplitude='lying')], []])
        s = CognitionScheduler(self.api, arbitrate=judge)
        key, token, data = self.start(s)
        s.answer(token, proposal(data))
        before = self.db.info()
        for _ in range(2):
            with self.assertRaises(tasks.BadProposal):
                s.resume(key)
            self.assertEqual(self.db.info(), before)
        s.resume(key)
        self.assertNotIn('facets', str(self.read('bob')))

    def test_item_binding_not_a_possession_or_location_oracle(self):
        for branch, item in [('main', 'secret_key'), ('other', 'polar_bear_doll')]:
            _, box = self.api.open(branch, 'anna')
            self.api.submit(branch, box.registry.token, dict(operations=dict(create=[
                dict(ref='$key', kind='subjective.Entity', content='口袋里有钥匙。', affordance='inventory.Hold')])))
            binding = Mock(return_value=item)
            s = CognitionScheduler(self.api, branch, resolve_item=binding)
            s.suspend(turn(self.line('ask', QUESTION)), through='ask', responders=['anna'])
            key = s.status()['window']['id']
            (_, envelope, session), = s.dispatch(budget=1)
            token, data = session.registry.token, envelope['payload']
            entity, = data['self_identity']
            action = dict(operation=entity['affordance'], arguments=dict(item=entity['ref'], hand='left'))
            s.answer(token, dict(graph_patch=dict(operations={}), action_attempts=[action]))
            binding.assert_not_called()
            result = s.resume(key)
            binding.assert_called_once()
            held = self.db.read(result['node'], 'characters', 'anna', 'hands', 'left')
            self.assertEqual([t['cause'] for t in s.opportunities('anna')], ['feedback'])
            env, own = s.reflect('anna', budget=1)
            feedback, = env['payload']['current_state']
            self.assertEqual(feedback['type'], 'proprioceptive.feedback')
            if branch == 'main':
                self.assertIsNone(held)
                self.assertIn('没摸到', feedback['text'])
                self.assertNotIn('secret_key', str(env['payload']))
                self.assertNotIn('bob', str(feedback))
                self.assertNotIn('没摸到', str(self.read('bob', branch)))
            else:
                self.assertEqual(held, item)
                self.assertIn('手里', feedback['text'])
            self.api.submit(branch, own.registry.token, dict(operations={}))
            self.assertFalse(s.opportunities('anna'))
            self.assertFalse(self.read('anna', branch)['current_state'])


class PhysicalTest(ConversationCase):
    def configure(self, facts):
        facts['characters']['anna']['body']['conditions'].append('voice_volume:low')

    def test_physical_constraint_precedes_tension(self):
        judge = Mock(side_effect=AssertionError('unexpected arbitration'))
        s = CognitionScheduler(self.api, arbitrate=judge)
        key = self.ask(s)
        (_, envelope, session), = s.dispatch(budget=1)
        s.answer(session.registry.token, proposal(envelope['payload']))
        s.resume(key)
        env, _ = self.api.open('main', 'bob')
        line, = [r for r in env['payload']['new_perceptions'] if r.get('words') == WORDS]
        self.assertEqual(line['facets'], dict(voice_volume='low'))
        judge.assert_not_called()
