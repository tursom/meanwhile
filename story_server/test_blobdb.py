"""Real HTTP and filesystem tests against private BlobDB and mixed-format slots."""
import os
import unittest
from unittest.mock import patch

from story_server import test_concurrent_graph, test_http as http
from story_server.service import bridge, story
import archive
import blob_slots
import meanwhile_native as native


class BlobUser:
    def fresh_user(self, **kwargs):
        super().fresh_user(**kwargs)
        os.environ.pop('STORY_SAVE_BACKEND', None)  # restored by ScopedUser's patch
        self.assertEqual(archive.creation_backend(), 'blobdb')


@unittest.skipUnless(blob_slots.available(), 'requires python,lsm')
class BlobConcurrency(BlobUser, test_concurrent_graph.ConcurrentGraphHTTP):
    """Reuse all paused and competing graph request tests on BlobDB."""


@unittest.skipUnless(blob_slots.available(), 'requires python,lsm')
class BlobHTTP(BlobUser, http.IsolatedHTTP):
    features = frozenset({'maintenance'})

    def setUp(self):
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        self.hot = story.slot('测试档')
        self.assertTrue(self.hot.is_dir())
        self.cold = self.hot.with_suffix('.blobdb.zst')

    # Exercise the same version, regeneration and replay assertions as SQLite.
    test_concurrency_and_persistent_receipts = http.StoryHTTP.test_concurrency_and_persistent_receipts
    test_independent_branch_and_regeneration = http.StoryHTTP.test_independent_branch_and_regeneration
    test_context_cursor_and_preview = http.StoryHTTP.test_context_cursor_and_preview

    def test_discard_restores_public_receipt_obligation(self):
        with story.database(self.hot, 'rw') as db:
            info = db.info()
            with self.assertRaisesRegex(ValueError, '缺少回执'), db:
                db.begin(write=True, public_receipt=True)
                result = db.play(http.TURN, branch='main', expected=info['branches']['main'],
                                 request_id='internal')['result']
                with self.assertRaisesRegex(RuntimeError, 'discard'), db.group():
                    db.store_receipt('public', 'digest', result)
                    raise RuntimeError('discard')
            self.assertEqual(db.info(), info)
            self.assertIsNone(db.receipt('public'))

    def test_archive_read_restore_and_replay(self):
        ctx = self.call(http.MAIN + '/context')
        request = dict(version=ctx['version'], turn=http.TURN, request_id='first')
        saved = self.call(http.MAIN + '/turns', request)
        bridge.fork_branch('测试档', 'side')
        ctx = self.call(http.MAIN + '/context')
        with archive.locked(self.slots):
            blob_slots.release(self.hot)
            before = native.store_digest(self.hot, 'blobdb')
        action = http.MAIN + '/maintenance/'
        body = dict(version=ctx['version'], confirm=True)
        self.call(action + 'archive', body, 'manage')
        self.assertTrue(self.cold.is_file())
        self.assertFalse(self.hot.exists())
        raw = self.cold.read_bytes()
        self.assertEqual(self.call(http.MAIN + '/context')['version'], ctx['version'])
        self.assertEqual(self.call(http.SIDE + '/context')['node'], saved['node'])
        with patch.dict(os.environ, STORY_DISK_USER_BYTES='0'):
            self.call(action + 'restore', body, 'manage', 507)
        self.assertEqual(self.cold.read_bytes(), raw)
        self.assertFalse(self.hot.exists())
        self.call(action + 'restore', body, 'manage')
        self.assertFalse(self.cold.exists())
        self.assertEqual(native.store_digest(self.hot, 'blobdb'), before)
        self.assertEqual(self.call(http.MAIN + '/turns', request, replayed=True), saved)
        self.call(action + 'archive', body, 'manage')
        self.call(http.MAIN + '/turns', dict(request, request_id='bad'), expected=409)
        self.assertTrue(self.cold.is_file())
        self.call(http.MAIN + '/turns', dict(request, version=ctx['version'], request_id='second'))
        self.assertFalse(self.cold.exists())
        self.assertTrue(self.hot.is_dir())

    def test_mixed_slots_and_unsafe_paths(self):
        with patch.dict(os.environ, STORY_SAVE_BACKEND='sqlite'):
            self.assertEqual(story.slot('测试档'), self.hot)
            bridge.copy_save('测试档', '副本')
            self.assertTrue(story.slot('副本').is_file())
        self.assertEqual(story.slot('副本').suffix, '.sqlite')
        self.assertEqual(len(bridge.list_saves()['saves']), 2)
        duplicate = self.hot.with_suffix('.sqlite')
        duplicate.touch()
        with self.assertRaises(ValueError):
            bridge.delete_save('测试档')
        duplicate.unlink()
        link = self.hot / 'data' / 'external'
        link.symlink_to(story.slot('副本'))
        with self.assertRaises(ValueError):
            bridge.delete_save('测试档')
        link.unlink()
        with story.database(self.hot) as db:
            db.begin(optimistic=True)
            with self.assertRaises(OSError):
                bridge.delete_save('测试档')
        bridge.delete_save('测试档')
        self.assertFalse(self.hot.exists())
        self.assertEqual(bridge.get_save_detail('副本')['node_count'], 1)

    def test_no_publication_on_failed_create_or_restore(self):
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            with story.database(story.slot('failed'), 'rwc'):
                raise RuntimeError('abort')
        self.assertFalse(story.slot('failed').exists())
        with archive.locked(self.slots):
            archive.pack(self.hot)
            raw = self.cold.read_bytes()
            with patch.object(native, 'copy_store', side_effect=RuntimeError('abort')):
                with self.assertRaisesRegex(RuntimeError, 'abort'):
                    archive.restore(self.hot)
            self.assertEqual(self.cold.read_bytes(), raw)
            self.assertFalse(self.hot.exists())
        self.assertEqual(list(self.slots.iterdir()), [self.cold])
