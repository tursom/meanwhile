"""Identity contract tests. Only operate on empty, disposable deployments."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

from story_server import ROOT, account_secrets, accounts
from story_server.accounts import AccountError, Accounts

PASSWORD = ' password \U0001f334  '
NEW = 'a second valid password'
BINDING = ('author.apply', 'save-uuid', 'main', '1234', 'request-id', 'business-digest')


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, STORY_MODE='single', STORY_OPEN_SIGNUP='0',
                                     STORY_DATA_DIR=str(self.root)))
        for key in ('STORY_TOKEN', 'STORY_AUTHOR_TOKEN', 'STORY_MANAGE_TOKEN', 'STORY_ADMIN_TOKEN'):
            os.environ.pop(key, None)

    def error(self, status, function, *args, **kwargs):
        with self.assertRaises(AccountError) as caught:
            function(*args, **kwargs)
        self.assertEqual(status, caught.exception.status, caught.exception.detail)
        return caught.exception.detail

    def multi(self, signup=False):
        os.environ.update(STORY_MODE='multi', STORY_OPEN_SIGNUP=str(int(signup)))
        Accounts.initialize('Owner', PASSWORD)
        a = self.enterContext(Accounts.open())
        return a, a.authenticate(a.login('oWNER', PASSWORD)['token'])

    def test_explicit_data_directory_without_home(self):
        with patch.object(os.path, 'expanduser', return_value='~'):
            with Accounts.open() as a:
                self.assertEqual(a.root, self.root)
            with patch.dict(os.environ, STORY_DATA_DIR=''):
                self.assertEqual(self.error(503, Accounts.open), 'invalid_data_directory')

    def test_startup_and_offline(self):
        def open_once(_):
            with Accounts.open() as a:
                return a.deployment_id, a.admin_id

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(1, len(set(pool.map(open_once, range(8)))))
        with Accounts.open() as a, a.offline() as p:
            self.assertEqual((p.role, p.login_method, p.user_id), ('admin', 'local', a.admin_id))
            self.assertLessEqual(p.expires_at, time.time() + 300)
            self.assertEqual(len(a.users(p)), 1)
            with self.assertRaises(FrozenInstanceError):
                p.role = 'user'
            self.error(403, a.register, 'Someone', PASSWORD)
            self.error(403, a.invite, p, 'Someone')
            self.error(401, a.change_password, p, PASSWORD, NEW)
            self.error(400, a.local, 28801)
            self.assertFalse((self.root / 'users').exists())
        with Accounts.open() as again:
            self.assertEqual(again.deployment_id, p.deployment_id)
            self.error(401, again.recheck, p)
            os.environ['STORY_TOKEN'] = ''
            self.error(403, again.offline().__enter__)

    def test_no_automatic_recovery(self):
        for mode in ('multi', 'unknown'):
            with patch.dict(os.environ, STORY_MODE=mode):
                self.error(503, Accounts.open)
                self.assertFalse(list(self.root.iterdir()))
        for name in ('occupied', 'missing_db', 'marker', 'version', 'disabled', 'switch', 'lost_role'):
            root = self.root / name
            with self.subTest(name=name), patch.dict(os.environ, STORY_DATA_DIR=str(root)):
                if name == 'occupied':
                    root.mkdir(mode=0o700)
                    (root / 'previous').touch()
                else:
                    with Accounts.open():
                        pass
                    path = root / 'accounts.sqlite'
                    if name == 'missing_db':
                        path.unlink()
                    elif name == 'marker':
                        (root / '.story-deployment').unlink()
                    elif name == 'switch':
                        (root / '.switching').touch()
                    else:
                        with closing(sqlite3.connect(path)) as db, db:
                            db.execute({'version': 'PRAGMA user_version=42',
                                        'disabled': "UPDATE users SET status='disabled'",
                                        'lost_role': "UPDATE users SET role='user'"}[name])
                before = set(root.iterdir())
                self.error(503, Accounts.open)
                self.assertEqual(before, set(root.iterdir()))

    @unittest.skipIf(os.name == 'nt', 'POSIX links and permissions')
    def test_unsafe_paths(self):
        unsafe = self.root / 'unsafe'
        unsafe.mkdir()
        unsafe.chmod(0o755)
        link = self.root / 'link'
        link.symlink_to(self.root, target_is_directory=True)
        for path in (unsafe, link, link / 'unsafe', ROOT, ROOT / 'admin/dist'):
            with patch.dict(os.environ, STORY_DATA_DIR=str(path)):
                self.error(503, Accounts.open)
        with patch.dict(os.environ, STORY_DATA_DIR=str(self.root / 'db')), Accounts.open() as a:
            p = a.authenticate(a.local()['token'])
            lease = a.root / '.accounts.lock'
            lease.rename(a.root / 'old-lease')
            lease.touch(mode=0o600)
            self.error(503, a.recheck, p)
            (a.root / 'old-lease').replace(lease)
            a.recheck(p)
            path = a.root / 'accounts.sqlite'
            path.rename(a.root / 'real')
            path.symlink_to(a.root / 'real')
            self.error(503, a.recheck, p)
            self.error(503, Accounts.open)

    def test_session_and_token_boundaries(self):
        with Accounts.open() as a:
            p = a.authenticate(a.local()['token'])
            for expiry in (None, True, 0, -1, 2**70):
                self.error(400, a.issue, p, 'game', 'test', expiry)
            self.error(400, a.issue, p, 'session', 'test', p.expires_at)
            self.error(404, a.revoke, p, p.credential_id)
            for kind in ('game', 'author', 'manage'):
                issued = a.issue(p, kind, 'test', p.expires_at)
                t = a.authenticate(issued['token'])
                self.assertEqual(t.kind, kind)
                for function, args in ((a.tokens, ()), (a.logout, ()), (a.preferences, ()), (a.verify, (PASSWORD,)),
                                       (a.issue, ('game', 'x', p.expires_at)), (a.revoke, (t.credential_id,)),
                                       (a.users, ()), (a.confirm, BINDING), (a.check_confirmation, ('c', *BINDING))):
                    self.error(403, function, t, *args)
                self.error(401, a.recheck, replace(t, kind='session'))
                self.assertNotIn(issued['token'], repr(a.tokens(p)))
            self.assertEqual(len(a.tokens(p)), 3)
            a.revoke(p, t.credential_id)
            self.error(401, a.authenticate, issued['token'])
            for field, value in [('deployment_id', 'other'), ('auth_epoch', 0), ('user_epoch', 0), ('role', 'user')]:
                self.error(401, a.recheck, replace(p, **{field: value}))
            with patch('time.time', return_value=p.expires_at):
                self.error(401, a.recheck, p)

    def test_confirmation_and_expiry(self):
        with Accounts.open() as a:
            first, second = (a.authenticate(a.local()['token']) for _ in range(2))
            code = a.confirm(first, *BINDING)
            for _ in range(2):
                a.check_confirmation(first, code, *BINDING)
            for index in range(len(BINDING)):
                changed = list(BINDING)
                changed[index] += 'x'
                self.error(403, a.check_confirmation, first, code, *changed)
            self.error(403, a.check_confirmation, second, code, *BINDING)
            self.assertEqual(self.error(403, a.check_confirmation, first, None, *BINDING), 'confirmation_required')
            with patch('time.time', return_value=int(time.time()) + 301):
                self.error(403, a.check_confirmation, first, code, *BINDING)
            a.logout(first)
            self.error(401, a.check_confirmation, first, code, *BINDING)
            a.recheck(second)

    def test_preferences_compare_and_swap(self):
        a, admin = self.multi(signup=True)
        user = a.authenticate(a.register('Player', PASSWORD)['token'])
        self.assertEqual(a.preferences(user), {'version': 0, 'data': {}})
        data = {'theme': 'dark'}
        self.assertEqual(a.update_preferences(user, 0, data), a.preferences(user))
        self.error(409, a.update_preferences, user, 0, {})
        self.error(409, a.update_preferences, user, 2, {})
        self.error(400, a.update_preferences, user, 1, {'api_key': 'private'})
        self.error(403, a.update_preferences, user, 1, {'model_id': 'not-granted'})
        self.assertEqual(a.preferences(admin)['data'], {})
        self.assertEqual(a.update_preferences(user, 1, {})['version'], 2)

    def test_password_and_login_validation(self):
        a, p = self.multi(signup=True)
        for key in (' a', 'a ', 'a\n', 'a' * 65, '0user', '\u212aate', 'a-b'):
            self.error(400, a.register, key, PASSWORD)
        for key in ('AdMin', 'ALL', 'System'):
            self.error(403, a.register, key, PASSWORD)
            self.error(403, a.invite, p, key)
        for password in (' ', 'a' * 11, 'b' * 257, ' ' * 12, 'x' * 12 + '\0', 'x' * 12 + '\ud800'):
            self.error(400, a.register, 'tester', password)
        session = a.register('A_01', PASSWORD, '\u96e8')
        u = a.authenticate(session['token'])
        self.assertEqual((u.login, u.display_name, u.role), ('A_01', '\u96e8', 'user'))
        self.error(409, a.invite, p, 'a_01')
        self.error(401, a.verify, u, PASSWORD.strip())
        a.verify(u, PASSWORD)
        with a._db() as db:
            encoded = db.execute('SELECT encoded FROM passwords WHERE user_id=?', (u.user_id,)).fetchone()[0]
            self.assertTrue(encoded.startswith('$argon2id$'))
            dump = str(list(db.iterdump()))
            self.assertNotIn(PASSWORD, dump)
            self.assertNotIn(session['token'], dump)
        self.error(403, a.users, u)
        self.error(403, a.set_status, u, u.user_id, 'disabled')
        self.error(403, a.set_status, p, p.user_id, 'disabled')

    def test_invitation_and_activation(self):
        a, admin = self.multi()
        self.error(403, a.local)
        self.error(403, a.offline().__enter__)
        self.error(403, a.register, 'Blocked', PASSWORD)
        invite = a.invite(admin, 'Guest')
        uid = invite['id']
        self.error(409, a.set_status, admin, uid, 'active')
        self.error(409, a.invite, admin, 'GUEST')
        with patch('time.time', return_value=invite['expires_at']):
            invalid = self.error(400, a.activate, invite['code'], PASSWORD)
        next_code = a.invitation(admin, uid)['code']
        a.invitation(admin, uid, revoke=True)
        fresh = a.invitation(admin, uid)['code']
        for bad in (invite['code'], next_code, 'x' * 43):
            self.assertEqual(self.error(400, a.activate, bad, PASSWORD), invalid)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(a.activate, fresh, PASSWORD) for _ in range(2)]
        self.assertEqual([r.exception().detail for r in results if r.exception()], [invalid])
        user = a.authenticate(next(r.result()['token'] for r in results if not r.exception()))
        self.assertEqual(user.user_id, uid)
        self.error(409, a.invitation, admin, uid)
        self.assertNotIn(fresh, repr(a.users(admin)))

    def test_disable_and_owner_checks(self):
        a, admin = self.multi(signup=True)
        session = a.authenticate(a.register('Player', PASSWORD)['token'])
        item = a.issue(session, 'manage', 'my token', session.expires_at)
        self.assertEqual(a.tokens(admin), [])
        self.error(404, a.revoke, admin, item['id'])
        a.set_status(admin, session.user_id, 'disabled')
        a.invite(admin, 'Pending')
        failures = {self.error(401, a.login, login, PASSWORD) for login in ('Player', 'Pending', 'unknown')}
        self.assertEqual(failures, {self.error(401, a.login, 'Owner', NEW)})
        a.set_status(admin, session.user_id, 'active')
        self.error(401, a.recheck, session)
        self.error(401, a.authenticate, item['token'])
        self.assertGreater(a.authenticate(a.login('player', PASSWORD)['token']).user_epoch, session.user_epoch)

    def test_stale_password_check_cannot_issue(self):
        a, p = self.multi()
        verified, finish = Event(), Event()

        def wait_after_verify(*args):
            result = account_secrets.matches(*args)
            verified.set()
            self.assertTrue(finish.wait(10))
            return result

        with ThreadPoolExecutor(max_workers=1) as pool:
            with patch.object(accounts, 'matches', wait_after_verify):
                future = pool.submit(a.login, 'Owner', PASSWORD)
                self.assertTrue(verified.wait(10))
            try:
                a.change_password(p, PASSWORD, NEW)
            finally:
                finish.set()
            self.error(401, future.result)
        self.error(401, a.recheck, p)
        a.login('Owner', NEW)

    def test_hash_slots_do_not_block_local(self):
        with Accounts.open() as a, account_secrets._hash_slot(), account_secrets._hash_slot():
            self.error(429, account_secrets.encode_password, PASSWORD)
            p = a.authenticate(a.local()['token'])
            a.issue(p, 'game', 'local', p.expires_at)

    def test_cross_process_publication(self):
        with Accounts.open() as a, Accounts.open() as other:
            session = a.local()
            p = a.authenticate(session['token'])
            worker = '''
import sys
from story_server.accounts import Accounts
with Accounts.open() as a:
    p = a.authenticate(input())
    print('revoking', flush=True)
    a.logout(p)
'''
            with subprocess.Popen([sys.executable, '-c', worker], cwd=ROOT, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                with a.guard(p), other.guard(p):
                    proc.stdin.write(session['token'] + '\n')
                    proc.stdin.flush()
                    self.assertEqual(proc.stdout.readline().strip(), 'revoking')
                    with self.assertRaises(subprocess.TimeoutExpired):
                        proc.wait(timeout=0.2)
                    a.recheck(p)
                self.assertEqual(proc.wait(timeout=10), 0)
            self.error(401, a.guard(p).__enter__)

    def test_cli_lease_and_recovery(self):
        def run(*args):
            return subprocess.run([sys.executable, '-m', 'story_server.accounts', *args], cwd=ROOT,
                                  capture_output=True, text=True, timeout=10, check=False)

        self.assertEqual(run('init', '--login', 'First').returncode, 0)
        with Accounts.open() as a:
            p = a.authenticate(a.local()['token'])
            self.assertEqual(p.login, 'First')
            self.assertIn('deployment_in_use', run('set-password').stderr)
        with patch('getpass.getpass', side_effect=[PASSWORD, PASSWORD, NEW, NEW]):
            accounts.main(['set-password'])
            self.error(409, accounts._manage, 'set-password')
            accounts.main(['recover-admin'])
        with Accounts.open() as a:
            self.error(401, a.recheck, p)
            with a._db() as db:
                events = [r[0] for r in db.execute('SELECT event FROM audit')]
                self.assertIn('recover-admin', events)
        with patch('getpass.getpass', side_effect=[PASSWORD, NEW]):
            self.error(401, accounts._manage, 'switch-mode', 'multi', True)
            accounts.main(['switch-mode', 'multi', '--public-reviewed'])
        os.environ['STORY_MODE'] = 'multi'
        with Accounts.open() as a:
            self.assertEqual(a.authenticate(a.login('first', NEW)['token']).user_id, p.user_id)

    def test_mode_switch(self):
        with Accounts.open() as a:
            p = a.authenticate(a.local()['token'])
            tok = a.issue(p, 'game', 'session-independent', p.expires_at)
            prefs = a.update_preferences(p, 0, {'theme': 'light'})
        self.error(400, accounts._manage, 'switch-mode', 'multi')
        with patch('getpass.getpass', side_effect=[PASSWORD, NEW, PASSWORD, PASSWORD]):
            self.error(400, accounts._manage, 'switch-mode', 'multi', True)
            accounts._manage('switch-mode', 'multi', True)
        self.error(503, Accounts.open)
        os.environ['STORY_MODE'] = 'multi'
        with Accounts.open() as a:
            new = a.authenticate(a.login('admin', PASSWORD)['token'])
            self.assertEqual((new.user_id, new.deployment_id), (p.user_id, p.deployment_id))
            self.assertGreater(new.auth_epoch, p.auth_epoch)
            self.assertEqual(a.preferences(new), prefs)
            self.error(401, a.authenticate, tok['token'])
            self.error(401, a.recheck, p)
        accounts._manage('switch-mode', 'single')
        os.environ['STORY_MODE'] = 'single'
        with Accounts.open() as a:
            self.error(401, a.recheck, new)
            self.assertEqual(a.authenticate(a.local()['token']).user_id, p.user_id)

    def test_pending_or_disabled_block_switch(self):
        a, p = self.multi()
        invite = a.invite(p, 'Waiting')
        a.close()
        self.error(409, accounts._manage, 'switch-mode', 'single')
        with Accounts.open() as a:
            a.activate(invite['code'], PASSWORD)
            a.set_status(p, invite['id'], 'disabled')
        self.error(409, accounts._manage, 'switch-mode', 'single')
