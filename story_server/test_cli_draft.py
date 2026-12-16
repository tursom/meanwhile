"""Public CLI only after setup. No agent, user account, or live data required."""

import json
import os
import subprocess
from tempfile import TemporaryDirectory
import unittest

from .test_http import CLIENT, MAIN, IsolatedHTTP, bridge


@unittest.skipUnless(CLIENT.is_file(), 'build client/story first')
class DraftCLI(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        self.cwd = self.enterContext(TemporaryDirectory())
        self.env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ}
        self.env.update(HOME=self.cwd, XDG_CONFIG_HOME=self.cwd, USERPROFILE=self.cwd, APPDATA=self.cwd,
                        STORY_URL=self.url, STORY_TOKEN=self.tokens['game'])

    def cli(self, *args, stdin='', fail=False):
        result = subprocess.run([CLIENT, *args], input=stdin, cwd=self.cwd, env=self.env,
                                capture_output=True, encoding='utf-8', timeout=15)
        self.assertEqual(result.returncode, int(fail), result.stderr[:300])
        return result.stderr if fail else result.stdout

    def test_kitchen(self):
        bridge.create_new_save('测试档', 'kitchen', seed=19, switch_to=True)
        player = '我用台面上的咖啡机煮一杯咖啡。正文约 80 字。'
        self.assertIn('draft new', self.cli('look'))
        self.cli('draft', 'new', '--stdin', stdin=player)
        self.assertIn('grounds', self.cli('draft', 'action', 'prepare', '--help'))
        self.cli('draft', 'action', 'prepare', '--device', 'brewer', '--ingredient', 'grounds', '--recipe', 'brew')
        self.cli('draft', 'time', '2')
        self.cli('draft', 'text', stdin='咖啡落入杯中。')
        first = self.cli('draft', 'preview')
        self.assertIn('source_1', first)
        self.assertNotIn('ticket', first)
        self.cli('draft', 'reply', 'source_1', '--match')
        preview = self.cli('draft', 'preview')
        self.assertIn('product', preview)
        self.assertNotIn('ticket', preview)
        self.assertLess(len(preview), 1500)
        self.assertEqual(self.call(MAIN + '/context')['step'], 0)
        receipt = json.loads(self.cli('--json', 'draft', 'submit', '--revision', '5'))
        recovery = json.loads(self.cli('--json', 'draft', 'recover'))
        self.assertEqual(receipt['rendered'], recovery['rendered'])
        self.assertIn('咖啡落入杯中。', receipt['rendered'])
        self.assertIn('ALREADY_COMMITTED', self.cli('draft', 'submit', '--revision', '5', fail=True))
        state = self.call(MAIN + '/query', dict(command='show', args=['--json'], structured=True))['data']['snapshot']
        self.assertEqual((state['step'], state['turn']['input']), (1, player))
        self.assertEqual(sum('product' in row['roles'] for row in state['turn']['outcomes']), 1)

    def test_give(self):
        bridge.create_new_save('测试档', 'herbalist', seed=19, switch_to=True, answers={'gear': ['蓝皮书']})
        self.cli('draft', 'new', '--stdin', stdin='我把蓝皮书递给安娜。')
        self.cli('draft', 'action', 'give', '--item', 'traveler_gear_0', '--to', 'keeper')
        self.cli('draft', 'patch', '--stdin', stdin=json.dumps({'minutes': 1, 'narration': '安娜接过书。'}))
        preview = self.cli('draft', 'preview')
        self.assertIn('inventory.Give', preview)
        self.assertIn('物品归属："蓝皮书"（"traveler" → "安娜"）', preview)
        self.assertIn('只是询问', preview)
        self.cli('draft', 'submit', '--revision', '3')
        state = self.call(MAIN + '/query', dict(command='show', args=['--json'], structured=True))['data']['snapshot']
        self.assertEqual([key for key, actor in state['characters'].items()
                          if 'traveler_gear_0' in actor.get('inventory', [])], ['keeper'])
