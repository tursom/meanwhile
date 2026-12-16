"""Exercise the real management and gameplay paths together on an isolated slot."""

import json
import subprocess
import unittest

from .test_http import IsolatedHTTP, MAIN, ROOT, SAVE, SIDE, TURN, bridge


class AuthorIntegration(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        self.draft = {'intent': '让全世界晴朗两分钟', 'operations': [
            {'op': 'status', 'target': 'world', 'id': 'clear', 'label': '晴朗', 'minutes': 2,
             'audience': 'public'}]}

    def test_branch_type_install(self):
        draft = {'intent': '安装魔力类型', 'operations': [{'op': 'install_types', 'packages': ['magic']}]}
        preview = self.call(MAIN + '/author/preview', {'draft': draft})
        self.assertIn('magic.Caster', preview['installed_types']['magic']['declarations'])
        body = {'draft': draft, 'version': preview['version'], 'approval': preview['approval'], 'request_id': 'types'}
        self.call(MAIN + '/author/apply', body, expected=403)
        self.call(MAIN + '/author/apply', body, 'admin', 403)
        result = self.call(MAIN + '/author/apply', self.confirmed(MAIN, body), 'admin', replayed=False)
        self.assertEqual(self.call(MAIN + '/author/apply', body, 'admin', replayed=True), result)
        self.assertEqual(result['installed_types'], preview['installed_types'])
        self.assertIn('magic.Caster', self.call(MAIN + '/query', {
            'command': 'types', 'args': ['describe', 'magic.Caster']})['text'])
        self.call(MAIN + '/author/preview', {'draft': draft}, expected=400)

    def test_real_preview_apply_history_and_normal_turns(self):
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        ctx = self.call(MAIN + '/context')
        preview = self.call(MAIN + '/author/preview', {'draft': self.draft})
        self.assertEqual(preview['version'], ctx['version'])
        body = {'draft': self.draft, 'version': ctx['version'], 'approval': preview['approval'], 'request_id': 'sun'}
        self.call(MAIN + '/author/apply', body, expected=403)
        self.call(MAIN + '/author/confirm', dict(body, approval='a' * 64, confirm=True), 'admin', 409)
        self.call(SIDE + '/author/confirm', dict(body, confirm=True), 'admin', 409)
        confirmed = self.confirmed(MAIN, body)
        self.call(MAIN + '/author/apply', dict(confirmed, request_id='different'), 'admin', 403)
        applied = self.call(MAIN + '/author/apply', confirmed, 'admin', replayed=False)
        self.assertEqual(applied, self.call(MAIN + '/author/apply', body, 'admin', replayed=True))
        self.assertEqual(applied['step'], ctx['step'] + 1)
        self.assertNotIn('晴朗', self.call(SIDE + '/context')['text'])
        self.assertIn('晴朗', self.call(MAIN + '/context')['text'])
        history = json.loads(self.call(MAIN + '/author/history')['text'])
        self.assertEqual([r['intent'] for r in history['history']], [self.draft['intent']])
        self.call(MAIN + '/context?regenerate=true', expected=400)
        self.call(MAIN + '/turns', {'version': applied['version'], 'turn': dict(TURN, author=True),
                                    'request_id': 'spoof'}, expected=400)
        result = self.call(MAIN + '/turns', {'version': applied['version'], 'turn': dict(TURN, minutes=2),
                                             'request_id': 'tick'})
        self.assertEqual(result['step'], ctx['step'] + 2)
        self.assertNotIn('晴朗', self.call(MAIN + '/context')['text'])

    @unittest.skipUnless((ROOT / 'client/story').is_file(), 'build Go client first')
    def test_go_client_round_trip(self):
        def run(*args):
            env = self.client_env(author=True)
            result = subprocess.run([ROOT / 'client/story', '--json', '--save', '测试档', '--branch', 'main',
                                     'author', *args], env=env, input=json.dumps(self.draft), text=True,
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        preview = run('preview')
        applied = run('apply', preview['version'], '--approval', preview['approval'])
        self.assertEqual(applied['node'], json.loads(run('history')['text'])['history'][0]['node'])
