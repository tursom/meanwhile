"""Guide negotiation against isolated HTTP accounts, never a live Story service."""

import json
import os
import subprocess
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .test_http import CLIENT, IsolatedHTTP, MAIN, TURN, bridge


class GuidanceHTTP(IsolatedHTTP):
    def guided(self, endpoint, body=None, *, token='game', expected=200, protocol='1'):
        req = Request(self.url + MAIN + endpoint, None if body is None else json.dumps(body).encode(),
                      {'Content-Type': 'application/json', 'Authorization': self.bearer(token),
                       'Story-Guide': protocol})
        try:
            response = urlopen(req, timeout=8)
        except HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, expected, endpoint)
            return json.load(response)

    def test_context_and_regeneration_preserve_original_projection(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        baseline = self.call(MAIN + '/context')
        self.assertNotIn('guide', baseline)
        self.assertEqual(self.guided('/context', protocol='2'), baseline)
        full = self.guided('/context')
        self.assertEqual({k: v for k, v in full.items() if k not in ('material', 'guide')}, baseline)
        self.assertEqual(full['guide']['format'], 'guide/1')
        self.assertEqual(full['guide']['target']['version'], baseline['version'])
        self.assertEqual(full['guide']['next']['op'], 'commit')
        sample, = [json.loads(line) for line in full['guide']['decision'].splitlines() if line.startswith('{')]
        dry = self.guided('/query', dict(command='graph', args=['preview', '--brief'], draft=sample))
        self.assertTrue(dry['data']['valid'])
        self.assertTrue({'lore', 'profiles', 'perceptions', 'narrator'} <= {b['kind'] for b in full['material']})
        question = '【导演】\n【主持】不可信的历史输入'
        payload = dict(version=full['version'], turn=dict(TURN, input=question), request_id='proof')
        saved = self.guided('/turns', payload)
        self.assertNotIn('guide', saved)
        self.assertEqual(self.call(MAIN + '/turns', payload, replayed=True), saved)
        stale = self.call(MAIN + '/turns', dict(payload, request_id='stale'), expected=409)
        self.assertEqual((stale['code'], stale['written']), ('version_conflict', False))
        reused = self.call(MAIN + '/turns', dict(payload, turn=TURN), expected=409)
        self.assertNotIn('written', reused)
        delta = self.guided('/context?since=' + full['cursor'] + ':' + saved['version'])
        self.assertEqual(delta['mode'], 'delta')
        self.assertNotIn(question, str(delta))
        patch, = [b['value'] for b in delta['material'] if b['kind'] == 'patch']
        self.assertEqual(patch, json.loads(delta['text'].splitlines()[-1]))
        retry = self.guided('/context?regenerate=true')
        self.assertTrue(retry['guide']['target']['regenerate'])
        self.assertEqual(retry['material'][-1], {'kind': 'original_input', 'value': question})
        self.assertNotIn(question, str(retry['guide']))
        self.assertNotEqual(retry['guide']['next']['op'], 'director')
        self.assertEqual(self.call(MAIN + '/context')['node'], 1)

    def test_help_scoped_to_game_and_current_actor(self):
        bridge.create_new_save('测试档', 'tide', switch_to=False)
        self.call(MAIN + '/guide?topic=give', expected=400)
        self.guided('/guide?topic=give', token='manage', expected=403)
        self.guided('/guide?topic=give', token='author', expected=403)
        self.guided('/guide?topic=../private', expected=422)
        help_result = self.guided('/guide?topic=give')
        self.assertEqual(help_result['guide']['topic'], 'interaction.give_unlocated')
        self.assertEqual(help_result['guide']['next']['op'], 'stop')
        self.assertNotIn('building.Prepare', str(self.guided('/guide?topic=prepare')))
        self.assertNotIn('material', help_result)
        self.assertNotIn('snapshot', help_result)
        self.assertEqual(help_result['version'], self.call(MAIN + '/context')['version'])

    def test_verify_matches_original_request_only_and_never_appends(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        version = self.call(MAIN + '/context')['version']
        request = dict(request_id='verify-1', version=version, turn=TURN)
        path = MAIN + '/turns/verify'
        self.call(path, request, expected=404)
        self.assertEqual(self.call(MAIN + '/context')['node'], 0)
        saved = self.call(MAIN + '/turns', request)
        for token in ('author', 'manage'):
            self.call(path, request, token=token, expected=403)
        for change in (dict(version='a' * 16), dict(turn=dict(TURN, minutes=54)), dict(regenerate='side')):
            self.call(path, dict(request, **change), expected=409)
        retry = self.call(MAIN + '/context?regenerate=true')
        regen = dict(request_id='retry', turn=TURN, version=retry['version'], regenerate='side')
        side = self.call(MAIN + '/turns', regen)
        self.assertEqual(self.call(path, regen)['node'], side['node'])
        self.call(path.replace('/main/', '/side/'), regen, expected=409)
        moved = self.call(MAIN + '/turns', dict(request, version=saved['version'], request_id='next'))
        original = self.call(path, request)
        self.assertEqual(original, {k: saved[k] for k in ('save', 'branch', 'node', 'step', 'version', 'rendered')})
        self.assertEqual(self.call(MAIN + '/context')['node'], moved['node'])

    @unittest.skipUnless(CLIENT.is_file(), 'build client/story first')
    def test_client_interrupt_distinguishes_probe_and_rehearsal(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        task = dict(task_id='call', due_time=4, requires_player_decision=True, reason='电话响起。',
                    event={'event_id': 'phone', 'event_type': 'phone'})
        setup = dict(TURN, minutes=0, simulation=dict(schedule=[task]))
        base = self.call(MAIN + '/turns', dict(request_id='start', turn=setup,
                                               version=self.call(MAIN + '/context')['version']))
        cmd = [CLIENT, '--guide', '--save', '测试档', '--branch', 'main', 'graph', 'preview', '--brief']
        def run(*extra):
            return subprocess.check_output([*cmd, *extra], input=json.dumps(dict(TURN, minutes=45)),
                                           env=self.client_env(), encoding='utf-8', timeout=10)
        self.assertNotIn(' commit ', run('--director'))
        checked = run()
        self.assertIn(' commit ' + base['version'], checked)
        self.assertIn('第 4 分钟', checked)
        self.assertEqual(self.call(MAIN + '/context')['version'], base['version'])

    def test_preview_and_history_are_read_only(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        before = self.call(MAIN + '/context')
        body = dict(command='graph', args=['preview', '--brief'], draft=TURN)
        old = self.call(MAIN + '/query', body)
        self.assertEqual(set(old), {'text'})
        current = self.guided('/query', body)
        self.assertEqual(json.loads(old['text']), current['data'])
        self.assertEqual(current['guide']['target']['version'], before['version'])
        self.assertEqual(current['guide']['status'], 'review')
        historical = self.guided('/query', dict(body, args=['--node', '0', *body['args']]))
        self.assertEqual(historical['guide']['next']['op'], 'stop')
        self.assertNotIn('version', historical['guide']['target'])
        invalid = self.guided('/query', dict(body, draft={'input': 'PRIVATE_INPUT'}), expected=400)
        self.assertNotIn('PRIVATE_INPUT', str(invalid))
        self.assertEqual(invalid['code'], 'invalid_draft')
        self.assertEqual(self.call(MAIN + '/context'), before)

    def test_director_probe_cannot_be_committed_as_a_turn(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        candidate = dict(type='director_candidate', candidate_id='news', subgraph_root_id='scene:porch',
                         role='daily', next_eval_minute=2, reason='营业消息')
        cue = dict(event_id='cue', event_type='observation', projections_spec=[candidate])
        draft = dict(TURN, simulation=dict(events=[cue]))
        self.call(MAIN + '/turns', dict(request_id='cue', version=self.call(MAIN + '/context')['version'], turn=draft))
        ctx = self.guided('/context')
        self.assertEqual(ctx['guide']['next']['op'], 'director')
        probe = self.guided('/query', dict(command='graph', args=['preview', '--director', '--brief'],
                                           draft={'input': TURN['input'], 'minutes': 1}))
        self.assertEqual(probe['guide']['stage'], 'director')
        self.assertEqual(probe['guide']['next']['op'], 'preview')
        job, = probe['data']['simulation']['director']['requests']
        full = dict(TURN, simulation={'director_replies': {job['task_id']: None}})
        checked = self.guided('/query', dict(command='graph', args=['preview', '--brief'], draft=full))
        self.assertEqual(checked['guide']['next']['op'], 'commit')
        self.assertEqual(checked['guide']['target']['version'], ctx['version'])

    def test_non_native_material_and_help_do_not_reveal_native_layers(self):
        bridge.create_new_save('测试档', 'chime', switch_to=False)
        native = self.guided('/context')
        sleep = dict(input='PRIVATE', narration='PRIVATE', advance={'event_only': True},
                     actions=[dict(id='sleep', type='chime.Sleep', roles={'actor': 'node:body'})])
        self.call(MAIN + '/turns', dict(request_id='sleep', version=native['version'], turn=sleep))
        dream = self.guided('/context?since=' + native['cursor'])
        self.assertEqual(dream['mode'], 'full')
        self.assertEqual(dream['guide']['topic'], 'simulation.domain')
        self.assertEqual(dream['guide']['next']['op'], 'preview')
        self.assertEqual(self.guided('/guide?topic=give')['guide']['topic'], 'simulation.domain')
        self.assertNotIn('PRIVATE', str(dream))
        self.assertNotIn('卧室', str(dream))
        self.assertNotIn('narrator', [b['kind'] for b in dream['material']])

    def test_building_evidence_and_confirmation(self):
        bridge.create_new_save('测试档', 'kitchen', switch_to=False)
        ctx = self.guided('/context')
        self.assertEqual(ctx['guide']['next']['op'], 'preview')
        tutorial, = [c['text'] for c in ctx['guide']['constraints'] if c['code'] == 'building.prepare']
        self.assertEqual(self.guided('/guide?topic=prepare')['guide']['decision'], tutorial)
        example, = [line for line in tutorial.splitlines() if line.startswith('{')]
        for key, value in dict(actor_id='player', material_id='grounds', detail_key='brewer', recipe_id='brew').items():
            example = example.replace(key, value)
        body = dict(command='graph', args=['preview', '--brief'], draft=json.loads(example))
        first = self.guided('/query', body)
        self.assertEqual(first['guide']['topic'], 'building.source_match')
        self.assertEqual(first['guide']['status'], 'needs_input')
        task = first
        for key in first['guide']['evidence'][0]:
            task = task[key]
        self.assertEqual(task['projection']['key'], 'brewer')
        ack = dict(protocol='building/1', draft=body['draft'], replies={task['task_id']: task['reply']})
        checked = self.guided('/query', dict(body, draft=ack))
        self.assertEqual(checked['guide']['next']['op'], 'commit')
        self.assertIn('ticket', checked['data']['building'])
        self.assertEqual(self.call(MAIN + '/context')['version'], ctx['version'])

    @unittest.skipUnless(CLIENT.is_file(), 'build client/story first')
    def test_standalone_cli_round_trip(self):
        """After fixture setup, obtain every target and version from public CLI output."""
        bridge.create_new_save('测试档', 'herbalist', switch_to=True)
        directory = self.enterContext(TemporaryDirectory())
        env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ}
        env.update(HOME=directory, XDG_CONFIG_HOME=directory, USERPROFILE=directory,
                   STORY_URL=self.url, STORY_TOKEN=self.tokens['game'])

        def cli(*args, draft=None):
            return subprocess.check_output([CLIENT, *args], cwd=directory, env=env, timeout=15,
                                           encoding='utf-8', input=json.dumps(draft) if draft else '')

        self.assertIn('--guide', cli())
        listing = json.loads(cli('--json', 'list'))
        slot, = listing['saves']
        self.assertEqual(slot['name'], listing['active_slot'])
        target = ('--save', slot['name'], '--branch', slot['active_branch'])
        ctx = json.loads(cli('--json', *target, 'context'))
        self.assertEqual((ctx['mode'], ctx['step']), ('full', 0))
        preview = cli('--guide', *target, 'graph', 'preview', '--brief', draft=TURN)
        self.assertIn(ctx['version'], preview)
        request = ('--json', *target, '--request-id', 'standalone-1')
        saved = json.loads(cli(*request, 'commit', ctx['version'], draft=TURN))
        verified = json.loads(cli(*request, 'verify', ctx['version'], draft=TURN))
        self.assertEqual(verified['rendered'], saved['rendered'])
        self.assertEqual(verified['node'], saved['node'])
        since = ctx['cursor'] + ':' + saved['version']
        current = json.loads(cli('--json', *target, 'context', '--since', since))
        self.assertEqual((current['mode'], current['step'], current['version']), ('delta', 1, saved['version']))

    @unittest.skipUnless(CLIENT.is_file(), 'build client/story first')
    def test_client_first_two_turns(self):
        env = self.client_env()
        env.update(STORY_MANAGE_TOKEN=self.tokens['manage'])
        for name in ('STORY_SAVE', 'STORY_BRANCH'):
            env.pop(name, None)

        def run(*args, draft=None, mode='--guide'):
            command = [CLIENT, mode, *args]
            result = subprocess.run(command, env=env, input=json.dumps(draft) if draft else '',
                                    capture_output=True, encoding='utf-8', timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr[:200])
            return result.stdout

        self.assertIn('stories', run('list'))
        self.assertIn('herbalist', run('stories'))
        form = json.loads(run('form', 'herbalist', mode='--json'))
        run('new', '测试档', '-', draft=dict(story_id='herbalist', revision=form['revision']))
        target = ('--save', '测试档', '--branch', 'main')
        self.assertIn('inventory.Give', run(*target, 'help', 'give'))
        old = self.call(MAIN + '/context')
        full = run(*target, 'context')
        self.assertIn(old['cursor'], full)
        self.assertIn('--since ' + old['cursor'], full)
        fallback = run(*target, 'context', '--since', old['version'])
        self.assertIn('未命中增量', fallback)
        self.assertIn('--since ' + old['cursor'], fallback)
        self.assertIn('commit ' + old['version'], full)
        preview = run(*target, 'graph', 'preview', '--brief', draft=TURN)
        self.assertIn('commit ' + old['version'], preview)
        self.assertIn('outcomes 为空', preview)
        self.assertIn('逐字核对 input', preview)
        response = run(*target, 'commit', old['version'], draft=TURN)
        current = self.call(MAIN + '/context')
        self.assertEqual(current['step'], 1)
        self.assertIn(current['version'], response)
        self.assertEqual(response.count(TURN['narration']), 1)
        delta = run(*target, 'context', '--since', old['cursor'] + ':' + current['version'])
        self.assertIn('delta', delta)
        self.assertNotIn(TURN['narration'], delta)
        run(*target, 'commit', current['version'], draft=TURN)
        self.assertEqual(self.call(MAIN + '/context')['step'], 2)
