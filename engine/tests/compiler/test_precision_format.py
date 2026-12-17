"""Readers without the experimental writer must reject its manifests."""

from contextlib import closing
import unittest

from native_db import temporary
from runtime import game
import state
from test_recall_pages import turn
import timeline


class FormatTest(unittest.TestCase):
    def test_unknown_bitmap_format_rejects_story_reads_and_fresh_plays(self):
        for manifest in ('trial.bitmap/1', 'trial.bitmap/5', 'trial.bitmap/6', 'trial.relative/5', 'trial.relative/6'):
            with self.subTest(manifest=manifest):
                self.check_rejection(manifest)

    def check_rejection(self, manifest):
        # Only a format probe: the test-only Rust writer is not in the Python extension.
        db = self.enterContext(closing(temporary()))
        db._call('start', save_id='trial', state=state.initial(seed=19),
                 private={game.MANIFEST: manifest, '$serial': 0})
        before = db.info()
        for reader in (timeline.reader, timeline.local_reader):
            with self.assertRaisesRegex(ValueError, '作用域清单无效'):
                reader(db, 0)
        for preview in (True, False):
            with self.assertRaisesRegex(ValueError, 'Invalid world scope manifest'):
                db.play(turn(), branch='main', expected=before['branches']['main'],
                        request_id='old', preview=preview)
        self.assertIsNone(db.receipt('old'))
        self.assertEqual(db.info(), before)
