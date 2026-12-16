"""Exercise recovery after the writer exits without running native destructors."""
from contextlib import closing
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import meanwhile_native
from native_story import Story


@unittest.skipUnless(hasattr(meanwhile_native.World, 'lsm'), 'requires --features python,lsm')
class DurableStoryTests(unittest.TestCase):
    def test_recover_after_exit(self):
        writer = '''
import os, sys
from native_story import Story
db = Story(sys.argv[1], create=True, backend=sys.argv[2])
base = db.start(seed=19)['branches']['main']
draft = dict(input='观察', narration='街上开始下雪。', minutes=1,
             graph={'events': {'weather': {'summary': '下雪', 'participants': ['anna']}}})
db.play(draft, branch='main', expected=base, request_id='one')
db.fork('side', 0)
os._exit(91)
'''
        for backend in ('sqlite', 'rocksdb', 'blobdb', 'fjall', 'fjall-blob'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as root:
                path = Path(root) / 'slot'
                status = subprocess.run([sys.executable, '-B', '-c', writer, path, backend], timeout=60)
                self.assertEqual(status.returncode, 91)
                with closing(Story(path, backend=backend)) as db:
                    branches = db.info()['branches']
                    self.assertEqual(branches['main']['head'], 1)
                    self.assertEqual(branches['side']['head'], 0)
                    self.assertEqual(db._call('receipt', request_id='one')['node'], 1)
                    self.assertEqual(db.memories(1, 'anna')[-1]['summary'], '下雪')
                    self.assertFalse(db.memories(0, 'anna'))
