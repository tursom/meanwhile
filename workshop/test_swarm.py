"""Real loopback peers, isolated installation index and downloader cache."""

import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from . import seed, swarm
from .locks import digest, release_digest, serialize


def package(name, dep=None):
    manifest = dict(format='meanwhile.package/2', package_id=str(uuid4()), id=name, version='1.0.0', resources=[])
    requires, children = {}, {}
    if dep:
        manifest.update(requires={dep['id']: dep['version']}, dependency_ids={dep['id']: dep['package_id']})
        requires[dep['id']] = {k: dep[k] for k in ('namespace', 'version', 'sha256')}
        children[dep['id']] = dep['release_digest']
    encoded = serialize(manifest).encode()
    raw = encoded + (b' ' * swarm.BLOCK + b'\n' * swarm.BLOCK + b'\n' if dep else b'')
    entry = dict(source='site', namespace='alice', id=name, format='meanwhile.release/2', provides=[],
                 version='1.0.0', package_id=manifest['package_id'], requires=requires, license='MIT',
                 rating='general', description='', digest=digest(encoded), size=len(raw), sha256=digest(raw))
    entry['release_digest'] = release_digest(entry, children)
    return entry, raw


class Peer(seed.Seed):
    """Production TCP handler with faults injected after looking up a block."""

    def __init__(self, releases, clients=()):
        super().__init__(('127.0.0.1', 0), releases, clients)
        self.sent = []
        self.faults = {}

    def lookup(self, key, index):
        self.sent.append(index)
        return self.faults.get(index, super().lookup(key, index))


class SwarmTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, STORY_WORKSHOP_HOME=str(self.root), STORY_SWARM_PEERS='',
                                     STORY_REGISTRY_TOKEN_SITE='do-not-forward'))
        self.dep, dep_raw = package('library')
        self.entry, self.raw = package('demo', self.dep)
        self.lock = dict(format=3, source='site', packages=[self.dep, self.entry],
                         registries={'site': {'url': 'http://127.0.0.1:1', 'site_id': 'offline'}},
                         roots=['alice/demo@1.0.0'], overrides={})
        self.db = self.enterContext(closing(sqlite3.connect(self.root / 'index.sqlite', isolation_level=None)))
        self.db.executescript('''
            CREATE TABLE profiles (name TEXT PRIMARY KEY, current_id TEXT, previous_id TEXT, revision INTEGER);
            CREATE TABLE locks (id TEXT PRIMARY KEY, data TEXT);
            CREATE TABLE blobs (sha TEXT PRIMARY KEY, raw BLOB);
        ''')
        for raw in (dep_raw, self.raw):
            self.db.execute('INSERT INTO blobs VALUES (?,?)', (digest(raw), raw))
        self.install()
        self.selected = [self.entry['release_digest']]
        self.releases = seed.snapshot('组合', self.lock_id, self.selected)
        os.environ['STORY_WORKSHOP_HOME'] = str(self.root / 'client')

    def install(self):
        encoded = serialize(self.lock)
        self.lock_id = digest(encoded.encode())
        self.db.execute('INSERT INTO locks VALUES (?,?)', (self.lock_id, encoded))
        self.db.execute('INSERT OR REPLACE INTO profiles VALUES (?,?,NULL,1)', ('组合', self.lock_id))

    def peer(self, clients=()):
        peer = self.enterContext(Peer(self.releases, clients))
        thread = Thread(target=peer.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(peer.shutdown)
        return peer

    def approve(self, *peers):
        os.environ['STORY_SWARM_PEERS'] = json.dumps(['%s:%s' % p.server_address for p in peers])
        self.assertTrue(swarm.configured())

    def test_no_permission_or_invalid_config_never_connects(self):
        with patch.object(socket, 'socket') as connect:
            for config in ('', '[]', 'null', '{}', '["https://127.0.0.1:9"]', '["example.org:9"]',
                           '["169.254.169.254:80"]', '["0.0.0.0:9"]', '["8.8.8.8:9"]',
                           '["127.0.0.1:1","127.0.0.1:65536"]', '["127.0.0.1:0"]'):
                os.environ['STORY_SWARM_PEERS'] = config
                self.assertFalse(swarm.configured())
                with self.assertRaises(ValueError):
                    swarm.fetch(self.entry)
            os.environ['STORY_SWARM_PEERS'] = '["192.168.1.2:1234"]'
            self.assertTrue(swarm.configured())
            for change in (dict(source='@local'), dict(size=True), dict(size=0), dict(size=swarm.MAX_BYTES + 1),
                           dict(release_digest=None), dict(sha256='../path')):
                with self.assertRaises(ValueError):
                    swarm.fetch(dict(self.entry, **change))
            with self.assertRaises(ValueError):
                seed.Seed(('192.168.1.2', 4433), self.releases)
            connect.assert_not_called()
        self.assertFalse(swarm.home().exists())

    def test_two_live_peers_round_robin_and_corrupt_block_failover(self):
        first, second = self.peer(), self.peer()
        self.approve(first, second)
        second.faults[1] = b'!' * swarm.BLOCK
        pins = {k: self.entry[k] for k in ('size', 'sha256', 'release_digest')}
        self.assertEqual(swarm.fetch(pins), self.raw)
        self.assertEqual(first.sent, [swarm.MAP, 0, 1])
        self.assertEqual(second.sent, [swarm.MAP, 1, 2])
        self.assertFalse((swarm.home() / 'index.sqlite').exists())

    def test_forged_map_and_matching_blocks_fail_whole_hash_then_recover(self):
        bad = self.peer()
        hashes, _ = self.releases[swarm.pin(self.entry)]
        bad.faults[0] = b'x' * swarm.BLOCK
        bad.faults[swarm.MAP] = sha256(bad.faults[0]).digest() + hashes[32:]
        self.approve(bad)
        with self.assertRaises(ValueError):
            swarm.fetch(self.entry)
        good = self.peer()
        self.approve(bad, good)
        self.assertEqual(swarm.fetch(self.entry), self.raw)
        self.assertEqual(good.sent, [swarm.MAP, 0])

    def test_complementary_missing_blocks(self):
        first, second = self.peer(), self.peer()
        first.faults[0] = None
        second.faults[2] = None
        self.approve(first, second)
        self.assertEqual(swarm.fetch(self.entry), self.raw)
        self.assertEqual(first.sent, [swarm.MAP, 0, 1, 2])
        self.assertEqual(second.sent, [swarm.MAP, 0, 2])

    def test_unreachable_and_cache_errors_are_value_errors(self):
        with socket.socket() as offline:
            offline.bind(('127.0.0.1', 0))
            os.environ['STORY_SWARM_PEERS'] = json.dumps(['%s:%s' % offline.getsockname()])
            with self.assertRaises(ValueError):
                swarm.fetch(self.entry)
        self.approve(self.peer())
        os.environ['STORY_WORKSHOP_HOME'] = str(self.root / 'index.sqlite')
        with self.assertRaises(ValueError):
            swarm.fetch(self.entry)

    def test_resume_and_recheck_cache(self):
        first = self.peer()
        self.approve(first)
        first.faults[2] = None
        with self.assertRaises(ValueError):
            swarm.fetch(self.entry)
        with closing(sqlite3.connect(swarm.home() / 'swarm/blocks.sqlite')) as db, db:
            self.assertEqual(db.execute('SELECT count(*) FROM blocks').fetchone()[0], 2)
            db.execute('UPDATE blocks SET raw=? WHERE sha=?',
                       (b'?' * swarm.BLOCK, sha256(self.raw[:swarm.BLOCK]).digest()))
        other = self.peer()
        self.approve(other)
        self.assertEqual(swarm.fetch(self.entry), self.raw)
        self.assertEqual(other.sent, [swarm.MAP, 0, 2])
        self.approve(first)
        self.assertEqual(swarm.fetch(self.entry), self.raw)
        self.assertEqual(first.sent, [swarm.MAP, 0, 1, 2, swarm.MAP])

    def test_pins_access_and_frames(self):
        refused = self.peer(['127.0.0.2'])
        self.approve(refused)
        with self.assertRaises(ValueError):
            swarm.fetch(self.entry)
        self.assertFalse(refused.sent)
        peer = self.peer()
        self.approve(peer)
        self.assertEqual(swarm.fetch(self.entry), self.raw)
        for entry in (self.dep, dict(self.entry, release_digest='a' * 64), dict(self.entry, sha256='b' * 64),
                      dict(self.entry, size=self.entry['size'] - 1)):
            with self.assertRaises(ValueError):
                swarm.fetch(entry)
        for data in (b'x' * 95, b'x' * 97):
            peer.faults[swarm.MAP] = data
            with self.assertRaises(ValueError):
                swarm.fetch(self.entry)

    def test_seed_requires_current_remote_release_and_intact_blob(self):
        os.environ['STORY_WORKSHOP_HOME'] = str(self.root)
        for selected in ([], ['a' * 64], self.selected * 2, self.selected + ['bad']):
            with self.assertRaises(ValueError):
                seed.snapshot('组合', self.lock_id, selected)
        with self.assertRaises(ValueError):
            seed.snapshot('组合', 'b' * 64, self.selected)
        self.assertEqual(len(seed.snapshot('组合', self.lock_id, self.selected + [self.dep['release_digest']])), 2)
        self.db.execute('UPDATE blobs SET raw=? WHERE sha=?', (b'?' * len(self.raw), self.entry['sha256']))
        with self.assertRaises(ValueError):
            seed.snapshot('组合', self.lock_id, self.selected)
        self.db.execute('UPDATE blobs SET raw=? WHERE sha=?', (self.raw, self.entry['sha256']))
        self.entry['license'] = 'changed'
        self.install()
        with self.assertRaises(ValueError):
            seed.snapshot('组合', self.lock_id, self.selected)
        self.entry['license'] = 'MIT'
        self.lock['source'] = '@local'
        self.install()
        with self.assertRaises(ValueError):
            seed.snapshot('组合', self.lock_id, self.selected)

    def test_two_independent_cli_seeds_and_one_offline(self):
        async def run():
            processes, addresses = [], []
            try:
                for _ in range(2):
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable, '-B', '-m', 'workshop.seed', '--profile', '组合', '--lock-id', self.lock_id,
                        '--release-digest', *self.selected, '--port', '0', stdout=asyncio.subprocess.PIPE,
                        env=dict(os.environ, STORY_WORKSHOP_HOME=str(self.root), PYTHONIOENCODING='utf-8'))
                    processes.append(proc)
                    line = await asyncio.wait_for(proc.stdout.readline(), 10)
                    self.assertTrue(line.startswith(b'127.0.0.1:'))
                    addresses.append(line.split()[0].decode())
                os.environ['STORY_SWARM_PEERS'] = json.dumps(addresses)
                self.assertEqual(swarm.fetch(self.entry), self.raw)
                processes[0].terminate()
                await processes[0].wait()
                os.environ['STORY_WORKSHOP_HOME'] = str(self.root / 'another-client')
                self.assertEqual(swarm.fetch(self.entry), self.raw)
            finally:
                for proc in processes:
                    if proc.returncode is None:
                        proc.kill()
                    await proc.wait()

        asyncio.run(run())
