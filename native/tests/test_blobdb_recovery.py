"""Process exit at BlobDB host transaction boundaries. See test_lsm.py for direct stores."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from meanwhile_native import World


def payload(node):
    return hashlib.shake_256(f'node-{node}'.encode()).hexdigest(32768)


def call(db, op, **fields):
    return json.loads(db.execute(json.dumps(dict(op=op, **fields))))


def turn(db, node):
    return call(db, 'commit', turn={
        'branch': 'main', 'expected': {'head': node - 1, 'revision': node - 1},
        'request_id': f'r{node}',
        'edits': [{'op': 'set', 'path': ['data'], 'value': payload(node)}],
    })


def writer(path, boundary):
    db = World(path, mode='blobdb-create')
    db.transaction('write')
    call(db, 'start', save_id='exit', state={'step': 0, 'data': payload(0)})
    turn(db, 1)
    db.transaction('commit')

    db.transaction('stage')
    turn(db, 2)
    turn(db, 3)
    call(db, 'fork', name='side', node=2)
    if call(db, 'read', node=3, path=['data']) != payload(3):
        raise AssertionError('staged write not visible to writer')
    if boundary != 'staged':
        db.transaction(boundary)
    # Keep the handle alive. No close, finalizers, atexit hooks or explicit flush.
    os._exit(91)


@unittest.skipUnless(hasattr(World, 'lsm'), 'requires --features python,lsm')
class BlobHostRecovery(unittest.TestCase):
    def test_publication_boundaries(self):
        for boundary in ('staged', 'rollback', 'commit'):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as root:
                path = Path(root) / 'slot'
                status = subprocess.run(
                    [sys.executable, '-B', str(Path(__file__).resolve()), '--writer', path, boundary],
                    timeout=60,
                )
                self.assertEqual(status.returncode, 91)
                head = 3 if boundary == 'commit' else 1
                with closing(World(path, mode='blobdb-ro')) as db:
                    db.transaction('snapshot')
                    info = call(db, 'info')
                    self.assertEqual(info['next'], head + 1)
                    self.assertEqual(info['branches']['main'], {'head': head, 'revision': head})
                    if head == 3:
                        self.assertEqual(info['branches']['side']['head'], 2)
                    else:
                        self.assertNotIn('side', info['branches'])
                    self.assertEqual(call(db, 'check_timeline'), head + 1)
                    for node in range(head + 1):
                        self.assertEqual(call(db, 'read', node=node, path=['data']), payload(node))
                    for node in range(1, 4):
                        receipt = call(db, 'find_receipt', request_id=f'r{node}')
                        if node <= head:
                            self.assertEqual(receipt['node'], node)
                        else:
                            self.assertIsNone(receipt)
                            with self.assertRaises(ValueError):
                                call(db, 'read', node=node)
                    db.transaction('commit')

                with closing(World(path, mode='blobdb-rw')) as db:
                    db.transaction('stage')
                    self.assertTrue(turn(db, head)['replayed'])
                    self.assertFalse(turn(db, head + 1)['replayed'])
                    db.transaction('commit')
                with closing(World(path, mode='blobdb-ro')) as db:
                    self.assertEqual(call(db, 'check_timeline'), head + 2)
                    self.assertEqual(call(db, 'read', node=head + 1, path=['data']), payload(head + 1))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--writer']:
        writer(*sys.argv[2:])
    else:
        unittest.main()
