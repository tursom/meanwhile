"""Run from the repository root: python3 -B -m unittest tools.test_workshop_keys."""

import hashlib
import json
import os
from pathlib import Path
import secrets
import select
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if __name__ == '__main__' and not __package__:
    from launch import as_module
    as_module(__file__)

from workshop.attest import fingerprint, key_id, subject, validate, verify


CLI = Path(__file__).resolve().with_name('workshop_keys.py')


def digest(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


@unittest.skipUnless(os.name == 'posix', 'POSIX terminal and file permission tests')
class WorkshopKeys(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.passphrase = secrets.token_hex(20)
        raw = b'# test\r\nid: demo\r\n'
        (self.root / 'package.yaml').write_bytes(raw)
        self.identity = dict(format='meanwhile.release/2', package_id=str(uuid4()), version='1.0.0',
                             provides=[], size=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
                             license='许可甲', requires={'base': 'a' * 64})
        self.doc = dict(self.identity, release_digest=digest(self.identity), namespace='example')
        self.put('preview', {'release': self.doc, 'plan_id': str(uuid4())})
        self.source = ['--release', 'preview', '--original', 'package.yaml']

    def put(self, name, obj):
        (self.root / name).write_text(json.dumps(obj), encoding='utf-8')

    def read(self, name):
        return json.loads((self.root / name).read_text(encoding='utf-8'))

    def cli(self, *args, prompts=0, answers=None, fail=False):
        # No controlling tty: getpass must disable echo on the slave, or fail closed on a pipe.
        import termios
        if answers is None:
            answers = [self.passphrase] * prompts
        master, slave = os.openpty()
        try:
            with subprocess.Popen([sys.executable, '-B', CLI, *args], cwd=self.root, start_new_session=True,
                                  stdin=slave if answers else subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, umask=0) as child:
                err = b''
                try:
                    for answer in answers:
                        while not err.endswith(b'passphrase: '):
                            self.assertTrue(select.select([child.stderr], [], [], 8)[0], 'prompt timeout')
                            block = os.read(child.stderr.fileno(), 4096)
                            self.assertTrue(block, 'process exited before prompting')
                            err += block
                        self.assertFalse(termios.tcgetattr(slave)[3] & termios.ECHO)
                        os.write(master, answer.encode() + b'\n')
                        err += b'\n'
                    out, tail = child.communicate(input=None if answers else b'no-tty\n', timeout=10)
                    err += tail
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
        finally:
            os.close(master)
            os.close(slave)
        for secret in [self.passphrase, *answers]:
            if secret and secret.encode() in out + err:
                self.fail('passphrase disclosed')
        self.assertFalse(b'PRIVATE KEY' in out + err or b'Traceback' in err)
        self.assertEqual(child.returncode != 0, fail, err.decode())
        if fail:
            self.assertFalse(out)
            return err.decode()
        return out.decode().strip()

    def generate(self, name):
        return self.cli('generate', name, prompts=2)

    def test_encrypted_exclusive_private_and_no_echo(self):
        public = self.generate('main.pem')
        path = self.root / 'main.pem'
        pem = path.read_bytes()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertTrue(pem.startswith(b'-----BEGIN ENCRYPTED PRIVATE KEY-----'))
        private = serialization.load_pem_private_key(pem, self.passphrase.encode())
        self.assertIsInstance(private, Ed25519PrivateKey)
        self.assertEqual(key_id(private), public)
        self.assertEqual(self.cli('key-id', 'main.pem', prompts=1), public)
        self.cli('key-id', 'main.pem', answers=[secrets.token_hex(12)], fail=True)
        self.cli('generate', 'main.pem', fail=True)
        self.assertTrue(path.read_bytes() == pem)
        path.chmod(0o644)
        self.assertIn('0600', self.cli('key-id', 'main.pem', fail=True))
        (self.root / 'link').symlink_to('absent')
        self.assertIn('exists', self.cli('generate', 'link', fail=True))
        self.assertFalse((self.root / 'absent').exists())

    def test_no_fallback_or_secret_in_diagnostics(self):
        self.assertIn('terminal', self.cli('generate', 'key', fail=True))
        self.cli('generate', 'key', answers=[''], fail=True)
        self.cli('generate', 'key', answers=[self.passphrase, secrets.token_hex(20)], fail=True)
        err = self.cli('generate', 'key', '--password', 'invalid-argument-marker', fail=True)
        self.assertNotIn('invalid-argument-marker', err)
        self.assertFalse((self.root / 'key').exists())

    def test_release_authorship_and_verify(self):
        public = self.generate('main')
        expiry = str(int(time.time()) + 3600)
        mark = self.cli('release', *self.source, '--key', 'main', '--expires-at', expiry,
                        '-o', 'signed', prompts=1)
        signed = self.read('signed')
        self.assertEqual(mark, digest(signed))
        self.assertEqual(self.cli('fingerprint', 'signed'), mark)
        self.assertEqual(verify(signed)['issuer'], public)
        self.assertEqual(verify(signed)['expires_at'], int(expiry))
        self.assertEqual(verify(signed)['subject'], subject(self.doc))
        self.put('preview', dict(self.doc, namespace='mirror'))
        self.cli('authorship', *self.source, '--key', 'main', '-o', 'author', prompts=1)
        report = json.loads(self.cli('verify', *self.source, 'signed', 'author', '-o', 'bundle'))
        self.assertFalse(report['trust_checked'])
        self.assertEqual([s['type'] for s in report['verified']], ['release', 'authorship'])
        self.assertEqual(self.read('bundle'), [signed, self.read('author')])
        self.cli('verify', *self.source, 'bundle', '-o', 'signed', fail=True)
        self.assertEqual(self.read('signed'), signed)
        signed['statement']['type'] = 'authorship'
        self.put('tampered', signed)
        self.cli('verify', *self.source, 'tampered', '-o', 'invalid', fail=True)
        other = dict(self.identity, license='different')
        self.put('preview', dict(other, release_digest=digest(other)))
        self.cli('verify', *self.source, 'bundle', '-o', 'invalid', fail=True)
        self.assertFalse((self.root / 'invalid').exists())

    def test_mismatch_before_unlock(self):
        self.generate('main')
        err = self.cli('release', *self.source, '--key', 'main', '--issuer', '', '-o', 'bad', fail=True)
        self.assertIn('issuer', err)
        for change in [dict(release_digest='0' * 64), dict(license='new'), dict(provides=[{}]),
                       dict(requires={'base': 'c' * 64})]:
            with self.subTest(change=change):
                self.put('preview', dict(self.doc, **change))
                err = self.cli('release', *self.source, '--key', 'main', '-o', 'bad', fail=True)
                self.assertIn('digest mismatch', err)
        for change in [dict(size=self.doc['size'] + 1), dict(sha256='b' * 64)]:
            identity = dict(self.identity, **change)
            self.put('preview', dict(identity, release_digest=digest(identity)))
            err = self.cli('authorship', *self.source, '--key', 'main', '-o', 'bad', fail=True)
            self.assertIn('Original file', err)
        (self.root / 'preview').write_text('{"release":null,"release":{}}', encoding='utf-8')
        self.assertIn('Duplicate', self.cli('release', *self.source, '--key', 'main', '-o', 'bad', fail=True))
        self.assertFalse((self.root / 'bad').exists())

    def test_rotation_delegation_and_revocation(self):
        issuer = self.generate('old')
        new = self.generate('new')
        worker = self.generate('worker')
        self.cli('rotate', '--init', '--key', 'old', '--new-key', 'new', '-o', 'h1', prompts=2)
        rotation, = self.read('h1')
        self.assertEqual(verify(rotation)['key_id'], issuer)
        self.assertEqual(verify(rotation)['cosigners'], [new])
        delegation = self.cli('delegate', '--history', 'h1', '--key', 'new', '--delegate', worker,
                              '--package-id', self.doc['package_id'], '--until', str(int(time.time()) + 3600),
                              '-o', 'h2', prompts=1)
        self.assertEqual(self.cli('fingerprint', 'h2', '--index', '1'), delegation)
        self.assertEqual(self.read('h1'), [rotation])
        self.assertEqual(fingerprint(self.read('h2')[1]), delegation)
        signed = self.cli('release', *self.source, '--key', 'worker', '--issuer', issuer,
                          '-o', 'signed', prompts=1)
        self.assertEqual(verify(self.read('signed'))['issuer'], issuer)
        self.cli('verify', *self.source, 'h2', 'signed', '-o', 'bundle')
        validate(self.read('bundle'), self.doc)
        self.cli('revoke', '--history', 'h2', '--target', delegation, '--key', 'old', '-o', 'bad',
                 prompts=1, fail=True)
        self.cli('revoke', '--history', 'h2', '--target', delegation, '--key', 'new', '-o', 'h3', prompts=1)
        self.cli('revoke', '--history', 'h3', '--target', signed, '--key', 'new', '-o', 'h4', prompts=1)
        history = self.read('h4')
        self.assertEqual([s['target'] for s in validate(history, self.doc)[2:]], [delegation, signed])
        history[0]['cosignatures'] = []
        self.put('tampered', history)
        self.cli('verify', *self.source, 'tampered', 'signed', fail=True)
        self.assertFalse((self.root / 'bad').exists())

    def test_threshold_recovery(self):
        issuer = self.generate('primary')
        a, b = self.generate('a'), self.generate('b')
        new = self.generate('replacement')
        self.cli('policy', '--init', '--key', 'primary', '--member', a, '--member', b,
                 '--threshold', '2', '-o', 'policy', prompts=1)
        recovery = ['recover', '--history', 'policy', '--new-key', 'replacement', '--recovery-key', 'a']
        self.cli(*recovery, '-o', 'bad', prompts=2, fail=True)
        self.cli(*recovery, '--recovery-key', 'a', '-o', 'bad', prompts=3, fail=True)
        self.cli(*recovery, '--recovery-key', 'b', '-o', 'restored', prompts=3)
        self.assertFalse((self.root / 'bad').exists())
        policy, restored = validate(self.read('restored'), self.doc)
        self.assertEqual(policy['threshold'], 2)
        self.assertEqual(restored['issuer'], issuer)
        self.assertEqual(restored['cosigners'], [b, new])
        self.assertEqual(restored['new_key'], new)


if __name__ == '__main__':
    unittest.main()
