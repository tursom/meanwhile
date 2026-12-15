"""Exercise the wire protocol through the same endpoints as an external Agent."""

import json
import os
import subprocess

from story_server.test_http import CLIENT, IsolatedHTTP, MAIN


class BuildingHTTP(IsolatedHTTP):
    def test_exchange_and_replay(self):
        self.call('/api/v1/saves/new', {'name': '测试档', 'story_id': 'kitchen'}, 'admin')
        ctx = self.call(MAIN + '/context')
        self.assertIn('brew', ctx['building']['recipes'])
        version = ctx['version']
        turn = {'input': '煮杯咖啡', 'narration': '台面上多了一杯咖啡。', 'minutes': 2, 'actions': [{
            'type': 'building.Prepare', 'id': 'prepare',
            'roles': {'actor': 'character:player', 'ingredient': 'item:grounds'},
            'params': {'item': 'machine', 'detail': 'brewer', 'product': 'drink', 'recipe': 'brew'}}]}
        post = {'turn': turn, 'version': version, 'request_id': 'kitchen1'}
        error = self.call(MAIN + '/turns', post, expected=409)
        self.assertEqual((error['code'], error['written']), ('preview_required', False))
        self.assertEqual(self.call(MAIN + '/context')['version'], version)
        query = {'command': 'graph', 'args': ['preview', '--brief'], 'structured': True, 'draft': turn}
        first = self.call(MAIN + '/query', query)['data']
        task, = first['building']['requests']
        self.assertEqual(task['projection']['key'], 'brewer')
        ack = {'protocol': 'building/1', 'draft': turn, 'replies': {task['task_id']: task['reply']}}
        checked = self.call(MAIN + '/query', {**query, 'draft': ack})['data']
        self.assertTrue(checked['valid'])
        post['turn'] = {**ack, 'ticket': checked['building']['ticket']}
        result = self.call(MAIN + '/turns', post, replayed=False)
        self.assertEqual(self.call(MAIN + '/turns', post, replayed=True), result)
        self.call(MAIN + '/turns', {**post, 'turn': ack}, expected=409)
        self.assertEqual(result['step'], 1)
        locate = ['locate', '--ref', 'item:machine', '--version', result['version'],
                  '--recent', '1', '--action-type', 'building.Process']
        found = self.call(MAIN + '/query', {'command': 'graph', 'args': locate, 'structured': True})['data']
        self.assertEqual(found['recent']['actions'][0]['roles']['product'], 'item:drink')
        if CLIENT.is_file():
            out = subprocess.run([CLIENT, '--save', '测试档', '--branch', 'main', 'graph', *locate],
                                 check=True, capture_output=True, env={**os.environ, 'STORY_TOKEN': 'game',
                                                                       'STORY_URL': self.url}, timeout=10)
            self.assertEqual(json.loads(out.stdout), found)
