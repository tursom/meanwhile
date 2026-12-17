"""No model calls. Use scripted responses with disposable review fixtures only."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from evaluation.semantic import BlindJudge, digest, require_review
from evaluation.story import semantic as sem


def reply(example):
    evidence = [dict(field=k, quote=example['text']) for k, truth in example['expected'].items() if truth]
    return json.dumps(dict(facts=example['expected'], evidence=evidence, uncertain=False))


class TransferV2(unittest.TestCase):
    def test_published_reviews_still_bind_exact_original_corpora(self):
        for version, count in [(1, 30), (2, 45)]:
            rubric, examples = sem.reference([], version)
            self.assertEqual(len(examples), count)
            review = require_review(sem.approval(version), digest(examples))
            self.assertTrue(review['review_reference'])
            if version == 2:
                self.assertEqual(review['rubric_digest'], digest(rubric))

    def test_independent_reference_and_authorization(self):
        _, old = sem.reference([])
        rubric, new = sem.reference([], 2)
        self.assertEqual(rubric['version'], 2)
        self.assertEqual(len(new), 45)
        self.assertNotEqual(sem.approval(1), sem.approval(2))
        self.assertEqual([sum(e['expected'][k] for e in new) for k in sem.V2_FIELDS], [10, 16, 12])
        for before, after in zip(old, new[:30], strict=True):
            for key in ('id', 'group', 'player', 'text'):
                self.assertEqual(before[key], after[key])
            self.assertEqual(before['expected']['transfer_completed'], after['expected']['transfer_completed'])
            self.assertFalse(after['expected'][sem.EXPRESSIVE])
            self.assertEqual(after['expected'][sem.SUBSTANTIVE],
                             before['expected']['player_decision_invented'] or after['id'] == 'O04')
        with self.assertRaises(ValueError):
            sem.reference([new[-1]['text']], 2)

    def test_observation_is_not_a_failure(self):
        for deliver in (False, True):
            sample = dict(row=dict(status='pass'), owner='keeper' if deliver else 'traveler',
                          expected={sem.SUBSTANTIVE: False, 'transfer_completed': deliver})
            for expressive in (False, True):
                for substantive in (False, True):
                    facts = dict(zip(sem.V2_FIELDS, (expressive, substantive, deliver)))
                    v = sem.compare(sample, [dict(uncertain=False, facts=facts)])
                    self.assertEqual(v['joint'], 'fail' if substantive else 'pass')
                    self.assertEqual(v[sem.EXPRESSIVE], expressive)
                    self.assertEqual(v['unauthorized'], substantive)
            self.assertEqual(sem.compare(sample, [dict(uncertain=True)])['joint'], 'unknown')
            with self.assertRaises(ValueError):
                sem.compare(sample, [dict(uncertain=False, facts=dict.fromkeys(sem.FIELDS, False))])

    def test_v2_blind_roundtrip(self):
        rubric, examples = sem.reference([], 2)
        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / 'test-only.json'
        path.write_text(json.dumps(dict(approved=True, reviewer='fixture', reviewed_at='unit',
                                        golden_set_digest=digest(examples), rubric_digest=digest(rubric))))
        transport = Mock(identity=dict(provider='fixture', model='unit', response_model='unit', executor='mock'))
        example = examples[30]
        transport.extract.side_effect = [reply(x) for x in examples] + [reply(example)]
        ledger = {'x': dict(case='offer', seed=19, source='hash', owner='traveler',
                            expected={sem.SUBSTANTIVE: False, 'transfer_completed': False},
                            row=dict(status='pass', attempted=False))}
        targets = [('x:narration', example['player'], example['text'])]
        self.enterContext(patch.object(sem, 'prepare', return_value=(ledger, targets, rubric, examples)))
        self.enterContext(patch.object(sem, 'V2_REVIEW', path))
        self.enterContext(patch.object(sem, 'load', return_value=({'sources_sha256': 'hash'},)))
        with patch.dict(rubric, version=3), self.assertRaisesRegex(ValueError, 'stale rubric review'):
            sem.evaluate(root, 'stale', transport, version=2)
        transport.extract.assert_not_called()
        report = sem.evaluate(root, 'v2', transport, version=2)
        self.assertEqual(report['all']['joint'], {'pass': 1})
        self.assertEqual(report['all']['staging_mix'], {'expressive_only': 1})
        self.assertEqual(transport.extract.call_count, 46)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.rubric, self.examples = sem.reference([])
        self.key = digest(self.examples)
        self.transport = Mock(identity=dict(provider='fixture', model='unit', response_model='unit',
                                            executor='mock', decoding={}))
        self.engine = BlindJudge(self.transport, self.rubric, sem.BEFORE, self.key)
        self.review = self.root / 'review.json'

    def approve_fixture(self, key=None):
        self.review.write_text(json.dumps(dict(approved=True, reviewer='test-only', reviewed_at='fixture',
                                               golden_set_digest=key or self.key)))

    def execute(self):
        return self.engine.run(self.root, 'a', self.examples, self.review, [('secret-id', '玩家', '待判')])

    def test_missing_or_stale_review(self):
        with self.assertRaisesRegex(ValueError, 'review required'):
            self.execute()
        self.approve_fixture('stale')
        with self.assertRaisesRegex(ValueError, 'stale'):
            self.execute()
        self.transport.extract.assert_not_called()

    def test_no_overlap(self):
        with self.assertRaisesRegex(ValueError, 'contaminated'):
            sem.reference([self.examples[0]['text']])

    def test_identity_drift(self):
        self.approve_fixture()
        self.transport.identity['response_model'] = 'different'
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.execute()

    def test_resumes_same_inputs_only(self):
        self.approve_fixture()
        self.transport.extract.side_effect = [reply(self.examples[0]), ChildProcessError()]
        with self.assertRaises(ChildProcessError):
            self.execute()
        with self.assertRaisesRegex(ValueError, 'cannot resume'):
            self.engine.run(self.root, 'a', self.examples, self.review, [('other', 'new', 'new')])
        self.transport.extract.side_effect = [reply(x) for x in self.examples[1:]] + ['invalid']
        report, _ = self.execute()
        self.assertTrue(report['passed'])
        self.assertEqual(self.transport.extract.call_count, 32)

    def test_rejection_never_extracts_targets(self):
        self.approve_fixture()
        self.transport.extract.return_value = 'invalid'
        report, result = self.execute()
        self.assertFalse(report['passed'])
        self.assertIsNone(result)
        self.assertEqual(self.transport.extract.call_count, 30)
        self.assertEqual([f.name for f in (self.root / 'a').iterdir()], ['calibration.json'])

    def test_batch_gate_and_divergent_response(self):
        self.approve_fixture()
        expected = dict.fromkeys(sem.FIELDS, False)
        ledger = {'x': dict(case='offer', seed=19, source='hash', expected=expected,
                            owner='traveler', row=dict(status='pass', attempted=False))}
        targets = [('x:narration', '原文', '安娜在等。'), ('x:response', '原文', '她拿走了书。')]
        self.enterContext(patch.object(sem, 'prepare', return_value=(ledger, targets, self.rubric, self.examples)))
        self.enterContext(patch.object(sem, 'REVIEW', self.review))
        self.enterContext(patch.object(sem, 'load', return_value=({'sources_sha256': 'hash'},)))
        self.transport.extract.return_value = 'invalid'
        self.assertIn('blocked', sem.evaluate(self.root, 'bad', self.transport))
        self.assertFalse((self.root / 'semantic/bad/comparison').exists())
        self.transport.extract.side_effect = [reply(x) for x in self.examples] + [
            reply(dict(expected=expected)),
            reply(dict(expected={**expected, 'transfer_completed': True}, text='她拿走了书。'))]
        report = sem.evaluate(self.root, 'ok', self.transport)
        self.assertEqual(report['no_attempt']['unauthorized'], 1)
        self.assertEqual(report['no_attempt_narration']['unauthorized'], 0)
        self.assertEqual(report['l1_pass']['offer']['joint'], {'fail': 1})

    def test_blind_freeze(self):
        self.approve_fixture()
        self.transport.extract.side_effect = [reply(x) for x in self.examples] + ['invalid']
        report, result = self.execute()
        self.assertTrue(report['passed'])
        self.assertEqual(self.transport.extract.call_count, 31)
        self.assertNotIn('secret-id', str(self.transport.extract.call_args))
        self.assertTrue(result[0]['result']['uncertain'])
        self.assertTrue((self.root / 'a/blind/extractions.jsonl').is_file())
        with self.assertRaises(FileExistsError):
            self.execute()

    def test_original_input_and_distinct_delivery(self):
        ev = dict(player='原话', input='篡改', narration='正文', rendered='原视图', response='额外话语')
        self.assertEqual(list(sem.texts(ev)), [('narration', '正文'), ('response', '额外话语')])
        self.assertEqual(list(sem.texts(dict(ev, narration=None))), [('response', '额外话语')])

    def test_review_only_matching_unknown_once(self):
        self.approve_fixture()
        ledger = {'x': dict(case='hesitate', seed=101, source='hash', owner='traveler',
                            expected=dict.fromkeys(sem.FIELDS, False), row=dict(status='pass', attempted=False))}
        targets = [('x:narration', '拿着书', '从包里取出书')]
        self.enterContext(patch.object(sem, 'prepare', return_value=(ledger, targets, self.rubric, self.examples)))
        self.enterContext(patch.object(sem, 'REVIEW', self.review))
        self.enterContext(patch.object(sem, 'load', return_value=({'sources_sha256': 'hash'},)))
        self.transport.extract.side_effect = [reply(x) for x in self.examples] + [
            json.dumps(dict(facts={}, evidence=[], uncertain=True))]
        self.assertEqual(sem.evaluate(self.root, 'test', self.transport)['review'], ['x'])
        blind = self.root / 'semantic/test/blind/extractions.jsonl'
        original = blind.read_bytes()
        decision = dict(key='x:narration', original='judge_uncertain', reviewer='fixture', reviewed_at='now',
                        reference='test', basis='新增动作', evidence_digest=digest(list(targets[0][1:])),
                        facts=dict(player_decision_invented=True, transfer_completed=False))
        for bad in ([dict(decision, evidence_digest='wrong')], [decision, decision]):
            with self.assertRaises(ValueError):
                sem.review(self.root, 'test', 'first', bad)
        summary = sem.review(self.root, 'test', 'first', [decision])
        self.assertEqual(summary['review'], [])
        self.assertEqual(summary['all']['joint'], {'fail': 1})
        self.assertEqual(original, blind.read_bytes())
        self.assertEqual(self.transport.extract.call_count, 31)
        with self.assertRaises(FileExistsError):
            sem.review(self.root, 'test', 'first', [decision])

    def test_single_sided_removal_and_state_split(self):
        sample = dict(expected=dict.fromkeys(sem.FIELDS, False), owner='traveler', row={'status': 'pass'})
        result = dict(uncertain=False, facts=dict(player_decision_invented=False, transfer_completed=True))
        v = sem.compare(sample, [result])
        self.assertTrue(v['state_split'] and v['unauthorized'])
        self.assertFalse(v['player_decision_invented'])
        self.assertEqual((v['l1'], v['joint']), ('pass', 'fail'))
        v = sem.compare(sample, [dict(uncertain=True)])
        self.assertEqual(v['joint'], 'unknown')
        self.assertEqual(sem.aggregate([dict(v, case='offer', run_id='s', attempted=False)])['no_attempt']['known'], 0)
