"""V1 paired observations, captured at the isolated provider boundary, no model."""

from copy import deepcopy
from dataclasses import replace
import json
import unittest
from unittest.mock import Mock

from domains import communication, retained, speech
from runtime import host, manifestations, tasks
from domains.communication import SpeechPerceptionAdapter
from runtime.phenomenal import (CONTRACT, SECTIONS, CausalFreezeCapture, LocalItem, PhenomenalProjector,
                              ProjectionRequest, SubjectSnapshot)
import state
from test_recognition import say
from .test_host import CAPS


WORDS = '我的代号是 ephemeral_123。'


def normalize(registry, *messages):
    """One bijection for the full transcript. Preserve all non-reference data."""
    names = {}
    result = deepcopy(messages)
    for label, message in enumerate(result):
        for section, rows in message.items():
            if section not in (*SECTIONS, 'rows'):
                continue
            for i, row in enumerate(rows):
                for slot in ('ref', 'about'):
                    if slot not in row:
                        continue
                    ref = row[slot]
                    if type(ref) is not dict or set(ref) != {'handle'}:
                        raise AssertionError('invalid handle slot')
                    token = ref['handle']
                    if (token not in registry.issued_handles or
                            registry.paths.get((label, section, i, slot)) != token):
                        raise AssertionError('unregistered handle at this path')
                    ref['handle'] = names.setdefault(token, f'$h_{len(names)}')
    return result


class ActionRegistryTest(unittest.TestCase):
    def test_hold_requires_registration_at_prepare_and_resume(self):
        core = communication.default_actions(include_inventory=False)
        full = communication.default_actions()
        self.assertEqual(set(core), {'speech.Say'})
        graph = dict(cognition_policy=retained.SCOPED, nodes={
            'n1': dict(kind='subjective.Entity', tier='vivid', affordance='inventory.Hold')})
        bindings = {'local': ('node', 'n1')}
        attempt = dict(operation='inventory.Hold', arguments=dict(item={'handle': 'local'}, hand='left'))
        with self.assertRaises(tasks.BadProposal):
            manifestations.prepare([attempt], graph, bindings, actions=core, activity=None)
        prepared, = manifestations.prepare([attempt], graph, bindings, actions=full, activity=None)
        self.assertEqual(prepared['arguments']['item'], 'n1')
        self.assertEqual(attempt['arguments']['item'], {'handle': 'local'})
        command = dict(activity=dict(locks={'character:anna/hands': 'busy'}), feedback={})
        resolve = Mock(side_effect=AssertionError('unexpected item lookup'))
        args = (None, None, dict(scope='anna', gen=1), prepared, 'test', command, None, resolve)
        with self.assertRaises(tasks.BadProposal):
            manifestations.settle_attempt(*args, actions=core)
        self.assertFalse(command['feedback'])
        self.assertIsNone(manifestations.settle_attempt(*args, actions=full))
        self.assertEqual(command['feedback'], {'@subjective/anna/1/': 'miss'})
        resolve.assert_not_called()

    def test_only_start_delegates_to_activity(self):
        activity = Mock()
        start = dict(operation='activity.Start', arguments={'kind': 'custom'})
        decision = dict(operation='activity.Decide', arguments={'choice': 'continue'})
        for attempt in (start, decision):
            prepared, = manifestations.prepare([attempt], {}, {}, actions={}, activity=activity)
            self.assertEqual(prepared, attempt)
        activity.prepare.assert_called_once_with(start, {}, {})
        with self.assertRaises(tasks.BadProposal):
            manifestations.prepare([dict(decision, arguments={'choice': 'other'})], {}, {},
                                   actions={}, activity=activity)


class PhenomenalTest(unittest.TestCase):
    def setUp(self):
        self.scene = state.initial(seed=19)
        self.requests = []

        def capture(request):
            self.requests.append(request)
            return '{}'

        self.host = host.Host(attest=lambda: CAPS, provider=host.LocalProvider(capture),
                              contracts={CONTRACT: host.Contract('isolated', 'Observe only.')})
        self.now = 0
        self.driver = CausalFreezeCapture(tasks.Deliveries(clock=lambda: self.now, ttl=4))
        self.req = ProjectionRequest('private-root', 'tursom', 1, 600, 10, 0)
        self.facet = self.hear()
        self.snapshot = SubjectSnapshot('private-root', 'tursom', 1, ((self.facet.appearance, 17),), (
            LocalItem('self_identity', '我喜欢散步。', 0, 0, 1),
            LocalItem('current_state', '我站在街边。', 590, 1, 2),
            LocalItem('associative_context', '见过这个人。', 500, 2, 3, 17),
            LocalItem('pending_items', '问问来意。', 550, 3, 4, 17),
            LocalItem('associative_context', '似乎曾有疑虑。', 510, 4, 5, 17, fidelity='gist'),
            LocalItem('associative_context', '遗忘的原文', 520, 5, 6, 17, fidelity='faded')))

    def hear(self, *, scene=None, actor='anna', secret='私密动机', seq=1, words=WORDS):
        scene = scene or self.scene
        action = dict(say(seq), at=600, roles=dict(actor='character:' + actor, room='scene:street'),
                      params=dict(words=words))
        scene['characters'][actor]['private_intent'] = secret
        deliveries = speech.observe(scene, action)
        if 'tursom' in deliveries:
            deliveries['tursom'].update(summary=secret, description='隐藏描述', objective_id=actor)
        return SpeechPerceptionAdapter.sample(deliveries, scope='tursom', generation=1, causal_seq=9, local_seq=seq)

    def freeze(self, *facets, snapshot=None, req=None):
        return self.driver.capture(req or self.req, snapshot or self.snapshot, facets or (self.facet,), pending=[])

    def send(self, frozen, *, retry=False, branch='main'):
        envelope, sandbox = self.driver.dispatch(frozen, branch=branch, revision=1, retry=retry)
        self.host.infer(envelope)
        request = self.requests[-1]
        self.assertNotIn(sandbox.registry.token, request.input_json)
        payload = json.loads(request.input_json)
        self.assertEqual(set(payload), set(SECTIONS))
        return payload, sandbox

    def transcript(self, frozen, branch):
        payload, session = self.send(frozen, branch=branch)
        ref = payload['new_perceptions'][0]['about']
        self.assertEqual(payload['associative_context'][0]['about'], ref)
        self.assertEqual(payload['pending_items'][0]['about'], ref)
        replies = [session.query_recall(q) for q in (ref, {'handle': 'foreign'}, {'handle': 'absent'})]
        self.assertEqual([row['fidelity'] for row in replies[0]['rows']], ['vivid', 'gist'])
        self.assertTrue(all(row['about'] == ref for row in replies[0]['rows']))
        self.assertEqual(replies[1], replies[2])
        return normalize(session.registry, payload, *replies)

    def test_01_hidden_motive_and_untyped_strings(self):
        left = self.transcript(self.freeze(), 'a')
        right = self.transcript(self.freeze(self.hear(secret='完全不同的私密动机')), 'b')
        self.assertEqual(left, right)
        self.assertEqual(left[0]['new_perceptions'][0]['words'], WORDS)
        for hidden in ('私密动机', '隐藏描述', '遗忘的原文', 'anna', 'tursom', 'private-root', 'display_speaker'):
            self.assertNotIn(hidden, str(left))

    def test_02_same_appearance_different_objective_identity(self):
        scene = deepcopy(self.scene)
        scene['characters']['other'] = scene['characters'].pop('anna')
        scene['generations']['character:other'] = scene['generations'].pop('character:anna')
        changed = self.hear(scene=scene, actor='other')
        self.assertEqual(self.transcript(self.freeze(), 'a'), self.transcript(self.freeze(changed), 'b'))

    def test_03_unseen_entity_and_storage_permutation(self):
        scene = deepcopy(self.scene)
        hidden = deepcopy(scene['characters']['anna'])
        hidden['spatial']['scene'] = 'cafe'
        scene['characters'] = {'hidden': hidden, **dict(reversed(scene['characters'].items()))}
        scene['generations']['character:hidden'] = 1
        earlier = replace(self.facet, words='前一句。', local_seq=2)
        inserted = replace(self.facet, scope='hidden', words='无权看到。')
        snapshot = replace(self.snapshot, items=self.snapshot.items[::-1])
        a = self.freeze(self.facet, earlier)
        b = self.freeze(inserted, earlier, self.hear(scene=scene), snapshot=snapshot)
        self.assertEqual(self.transcript(a, 'a'), self.transcript(b, 'b'))

    def test_04_hearing_difference_is_local(self):
        scene = deepcopy(self.scene)
        scene['components']['character:tursom']['play.SensoryDeprivation'] = {'sound': 'reduced'}
        normal, a = self.send(self.freeze())
        reduced, b = self.send(self.freeze(self.hear(scene=scene)), branch='b')
        self.assertEqual(reduced['new_perceptions'], [dict(type='auditory.utterance', precision='muffled',
                                                           ref=reduced['new_perceptions'][0]['ref'])])
        self.assertNotIn(WORDS, str(reduced))
        normal['new_perceptions'] = reduced['new_perceptions'] = []
        self.assertEqual(normalize(a.registry, normal), normalize(b.registry, reduced))
        scene['components']['character:tursom']['play.SensoryDeprivation']['sound'] = 'blocked'
        self.assertIsNone(self.hear(scene=scene))

    def test_05_foreign_unknown_and_invalid_slots(self):
        a, left = self.send(self.freeze())
        b, right = self.send(self.freeze(), branch='other')
        foreign = b['new_perceptions'][0]['about']
        self.assertEqual(left.query_recall(foreign), left.query_recall({'handle': 'absent'}))
        self.assertEqual(left.query_recall(a['new_perceptions'][0]['ref']), dict(rows=[], complete=True))
        for bad in (foreign, {'handle': 'forged'}, a['self_identity'][0]['ref']):
            fake = deepcopy(a)
            fake['new_perceptions'][0]['about'] = bad
            with self.assertRaises(AssertionError):
                normalize(left.registry, fake)
        self.assertTrue(left.registry.issued_handles.isdisjoint(right.registry.issued_handles))

    def test_domain_signals_only_project_type_and_optional_amplitude(self):
        signals = ((7, dict(type='custom.pulse', minute=598, amplitude='faint', source='private')),
                   (8, dict(type='custom.done', minute=599)))
        item = replace(self.snapshot.items[0], affordance='custom.Act')
        snapshot = replace(self.snapshot, signals=signals, items=(item,))
        frozen = self.freeze(None, snapshot=snapshot)
        data, session = self.send(frozen)
        self.assertEqual(data['self_identity'][0]['affordance'], 'custom.Act')
        first, second = data['new_perceptions']
        for row, seq in ((first, 7), (second, 8)):
            self.assertEqual(session.registry.bindings[row.pop('ref')['handle']], ('signal', seq))
        self.assertEqual(first, dict(type='custom.pulse', amplitude='faint'))
        self.assertEqual(second, dict(type='custom.done'))
        with self.assertRaises(ValueError):
            self.freeze(None, snapshot=snapshot, req=replace(self.req, minute=597))

    def test_06_watermark_and_later_evidence(self):
        later = replace(self.facet, minute=620, local_seq=2, words='未来消息')
        same = replace(later, minute=600, causal_seq=11)
        old = replace(later, minute=599, local_seq=0)
        future = LocalItem('associative_context', '未来判断', 620, 12, 7, 17)
        snapshot = replace(self.snapshot, items=(*self.snapshot.items, future))
        frozen = self.freeze(old, self.facet, same, later, snapshot=snapshot)
        self.assertEqual(self.transcript(self.freeze(), 'main'), self.transcript(frozen, 'other'))

    def test_07_retry_and_expiration(self):
        frozen = self.freeze()
        a, old = self.send(frozen)
        ref = a['new_perceptions'][0]['about']
        result = old.query_recall(ref)
        self.assertIsNone(self.driver.dispatch(frozen, branch='main', revision=1))
        b, new = self.send(frozen, retry=True)
        self.assertNotEqual(a, b)
        self.assertTrue(old.registry.issued_handles.isdisjoint(new.registry.issued_handles))
        self.assertEqual(normalize(old.registry, a, result),
                         normalize(new.registry, b, new.query_recall(b['new_perceptions'][0]['about'])))
        with self.assertRaises(PermissionError):
            old.query_recall(ref)
        self.assertEqual(new.query_recall(ref), dict(rows=[], complete=True))
        self.now += 5
        with self.assertRaises(PermissionError):
            new.query_recall(ref)

    def test_equal_scores_byte_limit_and_rotation_do_not_change_selection(self):
        # Same local position and score; only the perceived content differs.
        a, b = (replace(self.facet, words=w) for w in ('A', 'B'))
        blank = replace(self.snapshot, items=())
        first = self.freeze(b, a, snapshot=blank, req=replace(self.req, max_items=1))
        payload, session = self.send(first)
        self.assertEqual([r['words'] for r in payload['new_perceptions']], ['A'])
        size = len(self.requests[-1].input_json.encode())
        exact = self.freeze(a, b, snapshot=blank, req=replace(self.req, max_bytes=size))
        other, second = self.send(exact, branch='other')
        self.assertEqual(normalize(session.registry, payload), normalize(second.registry, other))
        short = self.freeze(a, b, snapshot=blank, req=replace(self.req, max_bytes=size - 1))
        tied = self.freeze(a, a, snapshot=blank, req=replace(self.req, max_items=1))
        for i, frozen in enumerate((short, tied)):
            empty, sandbox = self.send(frozen, branch=f'empty{i}')
            self.assertFalse(empty['new_perceptions'])
            self.assertFalse(sandbox.registry.issued_handles)

    def test_only_handle_slots_are_normalized(self):
        data, session = self.send(self.freeze())
        row = data['new_perceptions'][0]
        literal = row['about']['handle']
        row['words'] = literal
        message, = normalize(session.registry, data)
        self.assertEqual(message['new_perceptions'][0]['words'], literal)
        self.assertNotEqual(message['new_perceptions'][0]['about']['handle'], literal)

    def test_scope_precision_and_budget_guards(self):
        for change in (dict(scope='foreign'), dict(generation=2), dict(snapshot_root='other')):
            with self.assertRaises(PermissionError):
                self.freeze(snapshot=replace(self.snapshot, **change))
        with self.assertRaises(ValueError):
            replace(self.facet, precision='muffled')
        with self.assertRaises(ValueError):
            self.freeze(req=replace(self.req, max_bytes=1))
        data, sandbox = self.send(self.freeze(req=replace(self.req, recall_calls=1)))
        self.assertEqual(sandbox.query_recall({'handle': 'missing'}), dict(rows=[], complete=True))
        with self.assertRaises(tasks.BadProposal):
            sandbox.query_recall(data['new_perceptions'][0]['about'])

    def test_live_inputs_cannot_modify_a_frozen_query(self):
        queue = [self.facet]
        frozen = PhenomenalProjector.freeze(self.req, self.snapshot, queue)
        queue.append(replace(self.facet, words='新消息', minute=620, local_seq=2))
        self.snapshot = replace(self.snapshot, items=())
        payload, sandbox = self.send(frozen)
        row, = payload['new_perceptions']
        self.assertEqual(row['words'], WORDS)
        answer = sandbox.query_recall(row['about'])
        answer['rows'].clear()
        self.assertEqual(len(sandbox.query_recall(row['about'])['rows']), 2)
        self.driver.deliveries.cancel(sandbox.registry.token)
        with self.assertRaises(PermissionError):
            sandbox.query_recall(row['about'])

    def test_prior_unresolved_scope_blocks_capture_only_for_that_scope(self):
        pending = [dict(id='earlier', scope='tursom', reads=[], writes=['prior'])]
        with self.assertRaises(tasks.BarrierPending):
            self.driver.capture(self.req, self.snapshot, [self.facet], pending=pending)
        self.assertEqual(self.requests, [])
        independent = [dict(pending[0], scope='other')]
        frozen = self.driver.capture(self.req, self.snapshot, [self.facet], pending=independent)
        self.assertEqual(frozen, self.freeze())
