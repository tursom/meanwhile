"""Offline checks of the external paired-run scheduler; no model or fixture calls."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import transfer_batch as batch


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
