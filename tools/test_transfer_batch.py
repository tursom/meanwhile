"""Offline checks of the external paired-run scheduler; no model or fixture calls."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import transfer_batch as batch
from evaluation.story.experiment import matches_baseline


def test_offline_fingerprints_reject_mixed_batches():
    facts = batch.metadata('preflight', '', batch.pi.MODEL, False)
    pins = {key: facts[key] for key in batch.PINS}
    config = dict(pins=pins, plan=[list(k) for k in batch.transfer_plan()], model=batch.pi.MODEL)
    provider, model = batch.pi.MODEL.split('/')
    manifest = dict(facts, provider=provider, model=model, response_model=model, executor='pi-rpc', contrast='transfer-v1')
    assert matches_baseline(manifest, config)
    for field in (*batch.PINS, 'target_ref', 'response_model', 'provider', 'requested_model', 'executor'):
        assert not matches_baseline({**manifest, field: 'drift'}, config)
    assert not matches_baseline(manifest, {})
    old = dict(git='55e36a89b81fcf32d9782378bd66cadd01a1be5e', git_dirty=False)
    assert matches_baseline(old, {})
    assert not matches_baseline(dict(old, git_dirty=True), {})
    assert not matches_baseline(dict(old, runtime='meanwhile-v2'), {})
    assert not matches_baseline(old, config)


class Checkpoint(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.run = self.root / 'runs' / 'sample'
        self.run.mkdir(parents=True)
        self.verify = self.enterContext(patch.object(batch, 'verify'))
        self.key = next(batch.transfer_plan())

    def test_preserve_model_failure(self):
        sample = dict(healthy=True, row=dict(infra_error=False, writes=0, status='fail'))
        self.verify.return_value = self.key, sample
        with patch.object(batch.pi, 'session') as session, patch.object(batch, 'report') as report, patch('builtins.print'):
            batch.schedule(self.root, {}, 1, 'probe', resume_infra=True)
            session.assert_not_called()
            self.assertEqual(report.call_args.args[1], {self.key: sample})
        self.assertTrue(self.run.exists())

    def test_duplicate_key_blocks_resume(self):
        (self.run.parent / 'second').mkdir()
        self.verify.return_value = self.key, dict(healthy=True)
        with self.assertRaisesRegex(RuntimeError, 'duplicate'):
            batch.restore(self.root, {})

    def test_resume_only_proven_infra_nonwrite(self):
        row = dict(infra_error=True, writes=None, reconciliation='settlement_unknown')
        self.verify.return_value = self.key, dict(healthy=False, row=row)
        for writes, result in [(None, 'settlement_unknown'), (1, 'silent_commit'), (1, 'confirmed')]:
            row.update(writes=writes, reconciliation=result)
            with self.assertRaisesRegex(RuntimeError, 'unresolved'):
                batch.schedule(self.root, {}, 1, 'probe', resume_infra=True)
        row.update(writes=0, reconciliation='zero_write')
        self.assertIn(self.key, batch.restore(self.root, {}))
        self.assertEqual(batch.restore(self.root, {}, resume_infra=True), {})
        self.assertTrue((self.root / 'infra' / self.run.name).is_dir())

    def test_requires_full_probe(self):
        self.verify.return_value = self.key, dict(healthy=True)
        with self.assertRaisesRegex(RuntimeError, 'probe'):
            batch.schedule(self.root, {}, 50, 'continue')
