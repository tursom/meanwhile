"""HTTP-envelope receipts and the world share one command transaction."""
from contextlib import closing
import unittest

from native_db import temporary, VersionConflict


class ReceiptTest(unittest.TestCase):
    def test_missing_receipt_fails_closed_and_no_internal_row_survives(self):
        with closing(temporary()) as db:
            info = db.start(seed=3)
            def publish():
                return db.play(dict(input='等一下', narration='街上很安静。', minutes=1),
                               branch='main', expected=info['branches']['main'], request_id='internal')['result']
            with self.assertRaisesRegex(ValueError, '缺少回执'), db:
                db.begin(write=True, public_receipt=True)
                publish()
            self.assertEqual(db.info(), info)
            with db:
                db.begin(write=True, public_receipt=True)
                result = publish()
                db.store_receipt('public', 'original', result)
            self.assertEqual(db.receipt('public', 'original'), result)
            self.assertIsNone(db.receipt('internal'))
            with self.assertRaises(VersionConflict):
                db.receipt('public', 'different')
