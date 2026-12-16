"""Exercise the actual CLI parser and HTTP routes against the same disposable DB12 slot."""

from contextlib import redirect_stdout
import io
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from .test_http import CLIENT, IsolatedHTTP, MAIN, SAVE, SIDE, TURN, bridge, story


def cli(*args, draft=None):
    output = io.StringIO()
    with patch.object(sys, 'argv', ['story.py', *args]), patch.object(sys, 'stdin', io.StringIO(json.dumps(draft))), \
            redirect_stdout(output):
        story.main()
    return output.getvalue()


def letter():
    event = {'summary': 'OBJECTIVE', 'participants': ['traveler'], 'witnesses': ['keeper'],
             'perspectives': {'traveler': 'TRAVELER_ONLY', 'keeper': 'KEEPER_ONLY'}}
    return dict(TURN, graph={'events': {'letter': event}}, changes={'memory': {'recent': 'NARRATOR_ONLY'}})


class SubjectiveHTTP(IsolatedHTTP):
    features = frozenset({'export', 'maintenance'})

    def query(self, command, *args, draft=None, path=MAIN):
        body = dict(command=command, args=args, structured=True, draft=draft)
        return self.call(path + '/query', body)['data']

    def submit(self, ctx, draft, **options):
        return self.call(MAIN + '/turns', dict(version=ctx['version'], request_id=ctx['version'], turn=draft, **options))

    def test_cli_http_studio_preview_and_context(self):
        cli('new', '测试档', '--story', 'herbalist', '--seed', '42')
        local = cli('context').split()[1]
        ctx = self.call(MAIN + '/context')
        self.assertNotEqual(ctx['version'], local)
        self.call(MAIN + '/turns', dict(version=local, request_id='wrong', turn=letter()), expected=409)
        preview = self.query('graph', 'preview', draft=letter())
        offline = json.loads(cli('graph', 'preview', draft=letter()))
        studio = self.call(MAIN + '/studio/preview', dict(version=ctx['version'], draft=letter()), 'admin')
        self.assertEqual(offline.pop('version'), local)
        self.assertEqual(preview.pop('version'), ctx['version'])
        self.assertEqual(offline, preview)
        self.assertEqual(self.query('graph', 'memories'), [])
        self.assertEqual(self.call(MAIN + '/context'), ctx)
        receipt = self.submit(ctx, letter())
        self.assertEqual(preview['rendered'], receipt['rendered'])
        self.assertEqual(studio['rendered'], receipt['rendered'])
        self.assertEqual(cli('show').split('\n', 1)[1], receipt['rendered'] + '\n')
        with self.assertRaises(story.VersionConflict):
            cli('commit', local, draft=TURN)
        current = self.call(MAIN + '/context')
        self.assertEqual(current['version'], receipt['version'])
        self.assertEqual(cli('context').splitlines()[2:], current['text'].splitlines()[2:])
        self.assertIn('TRAVELER_ONLY', current['text'])
        self.assertNotIn('KEEPER_ONLY', current['text'])
        self.assertNotIn('OBJECTIVE', current['text'])
        delta = self.call(MAIN + '/context?since=' + ctx['cursor'] + ':' + receipt['version'])
        self.assertEqual(delta['mode'], 'delta')
        change = json.loads(delta['text'].splitlines()[-1])['changed']
        self.assertEqual(change['memories'], self.query('graph', 'memories'))
        self.assertNotIn('KEEPER_ONLY', delta['text'])
        for who, text in [('traveler', 'TRAVELER_ONLY'), ('keeper', 'KEEPER_ONLY')]:
            scene = self.query('scene', '--as', who)
            self.assertEqual(scene, json.loads(cli('scene', '--as', who)))
            records = self.query('graph', 'memories', who, '--limit', '1')
            self.assertEqual(records, json.loads(cli('graph', 'memories', who)))
            self.assertEqual(records, [{'event': 'letter', 'summary': text, 'role':
                                        'core.Participated' if who == 'traveler' else 'core.Witnessed'}])
            self.assertEqual(scene['cognition']['memories'], records)
            self.assertEqual(scene['cognition']['scope']['actor'], who)
            self.assertNotIn('NARRATOR_ONLY', str(scene))
            self.assertNotIn('OBJECTIVE', str(scene))
            self.assertEqual(self.query('scene', '--as', who, '--node', '0')['cognition']['memories'], [])
        self.call(SAVE + '/control', {'who': 'keeper'}, 'admin')
        switched = self.call(MAIN + '/context?since=' + current['cursor'])
        self.assertEqual(switched['mode'], 'full')
        self.assertIn('KEEPER_ONLY', switched['text'])
        self.assertNotIn('TRAVELER_ONLY', switched['text'])

    def test_deleted_world_event_is_not_the_memory_source(self):
        bridge.create_new_save('测试档', 'herbalist')
        saved = self.submit(self.call(MAIN + '/context'), letter())
        retry = self.call(MAIN + '/context?regenerate=true')
        self.assertNotIn('TRAVELER_ONLY', retry['text'])
        self.submit(retry, TURN, regenerate='side')
        self.assertEqual(self.query('graph', 'memories', 'keeper', path=SIDE), [])
        removal = dict(TURN, graph={'events': {'letter': None}})
        node = self.submit(saved, removal)['node']
        studio = self.call(MAIN + '/studio', token='admin')
        self.assertNotIn('letter', studio['snapshot']['graph']['events'])
        scene = self.query('scene', '--as', 'keeper')
        self.assertEqual(studio['perceptions']['keeper'], scene)
        self.assertEqual(self.call(SAVE + f'/nodes/{node}', token='admin')['perceptions']['keeper'], scene)
        records = self.query('graph', 'memories', 'keeper')
        self.assertEqual(scene['cognition']['memories'], records)
        self.assertEqual([m['summary'] for m in records], ['KEEPER_ONLY'])
        export = SAVE + f'/nodes/{node}/characters/keeper/export/options'
        options = self.call(export, {}, 'admin')
        self.assertIn('KEEPER_ONLY', options['actors']['keeper']['memories'].values())
        self.assertNotIn('TRAVELER_ONLY', str(options))
        self.assertNotIn('NARRATOR_ONLY', str(options))
        cli('new', '来客线', '--story', 'herbalist')
        cli('visit', '测试档', 'keeper', '--as', 'guest', '--mode', 'travel', '--memories',
            '--version', cli('context').split()[1])
        guest = json.loads(cli('show', '--json'))['snapshot']['visitors']['guest']
        self.assertIn('KEEPER_ONLY', guest['memories'])
        self.assertNotIn('NARRATOR_ONLY', str(guest))

    def test_network_grants_do_not_share_private_scopes(self):
        bridge.create_new_save('测试档', 'tide')
        event = {'participants': ['city'], 'witnesses': ['harbor'], 'summary': 'WORLD_ONLY',
                 'perspectives': {'city': 'CITY_ONLY', 'harbor': 'STATION_ONLY'}}
        self.submit(self.call(MAIN + '/context'), dict(TURN, graph={'events': {'signal': event}}))
        city = self.query('scene')
        self.assertEqual(set(city['sources']), {'harbor', 'terminal'})
        self.assertIn('CITY_ONLY', str(city['cognition']))
        self.assertNotIn('STATION_ONLY', str(city))
        self.assertNotIn('STATION_ONLY', self.call(MAIN + '/context')['text'])
        self.assertNotIn('cognition', str(city['sources']))
        station = self.query('scene', '--as', 'harbor')
        self.assertNotIn('CITY_ONLY', str(station))
        self.assertEqual(station['cognition']['memories'], self.query('graph', 'memories', 'harbor'))
        self.assertEqual(self.query('graph', 'memories', 'terminal'), [])

    def test_pilbara_personal_recall_after_world_event_removal(self):
        cli('new', '测试档', '--story', 'pilbara', '--control', 'mick', '--seed', '42')
        event = {'summary': 'WORLD_TRUTH', 'participants': ['mick'], 'witnesses': ['investigator'],
                 'perspectives': {'mick': '米克只看到白色背影', 'investigator': '调查员以为是反光'}}
        ctx = self.call(MAIN + '/context')
        draft = dict(TURN, graph={'events': {'glimpse': event}})
        first = self.submit(ctx, draft)
        self.assertEqual(self.query('scene', '--as', 'mick')['scene'], 'helipad')
        self.assertEqual(self.query('scene', '--as', 'investigator')['scene'], 'helipad')
        self.assertIn('米克只看到白色背影', cli('context'))
        self.assertNotIn('调查员以为是反光', cli('context'))
        self.assertNotIn('WORLD_TRUTH', cli('context'))
        second = self.submit(first, dict(TURN, graph={'events': {'glimpse': None}}))
        bad = dict(TURN, graph={'recall': {'vance': 'glimpse'}})
        self.call(MAIN + '/query', dict(command='graph', args=['preview', '--brief'], draft=bad), expected=400)
        self.call(MAIN + '/studio/preview', dict(version=second['version'], draft=bad), 'admin', 400)
        self.call(MAIN + '/turns', dict(version=second['version'], request_id='reject', turn=bad), expected=400)
        self.assertEqual(self.call(MAIN + '/context')['version'], second['version'])
        recall = dict(TURN, graph={'recall': {'mick': 'glimpse'}})
        preview = self.query('graph', 'preview', draft=recall)
        self.assertEqual(preview['version'], second['version'])
        self.assertEqual(self.submit(second, recall)['rendered'], preview['rendered'])
        self.assertEqual(self.query('graph', 'memories', 'vance'), [])

    def test_scene_forecast_uses_projected_time_without_refreshing_memory(self):
        bridge.create_new_save('测试档', 'herbalist')
        first = self.submit(self.call(MAIN + '/context'), letter())
        minutes = 3 * 365 * 1440
        later = self.query('scene', '--as', 'keeper', '--after', str(minutes))
        self.assertEqual(later['cognition']['memories'], [])
        self.assertIn('KEEPER_ONLY', str(self.query('scene', '--as', 'keeper')))
        self.assertEqual(self.call(MAIN + '/context')['version'], first['version'])
        self.submit(first, dict(TURN, minutes=minutes))
        self.assertEqual(self.query('scene', '--as', 'keeper')['cognition'], later['cognition'])
        self.assertEqual(self.query('graph', 'memories', 'keeper'), [])
        self.assertNotIn('KEEPER_ONLY', str(self.call(MAIN + '/studio', token='admin')['perceptions']))

    def test_scene_forecast_does_not_disclose_offstage_interrupt(self):
        bridge.create_new_save('测试档', 'herbalist')
        task = dict(task_id='private_task', due_time=4, requires_player_decision=True, reason='OFFSTAGE_ONLY',
                    event={'event_id': 'private_event', 'event_type': 'notice'})
        setup = dict(letter(), simulation={'schedule': [task]})
        self.submit(self.call(MAIN + '/context'), setup)
        forecast = self.query('scene', '--as', 'keeper', '--after', str(3 * 365 * 1440))
        self.assertEqual(forecast['simulation']['actual_end_time'], 4)
        self.assertIn('KEEPER_ONLY', str(forecast['cognition']))
        for secret in ('OFFSTAGE_ONLY', 'private_task', 'private_event', 'TRAVELER_ONLY'):
            self.assertNotIn(secret, str(forecast))
        draft = dict(TURN, minutes=60)
        preview = self.query('graph', 'preview', draft=draft)
        self.assertEqual(preview['simulation']['reason'], 'OFFSTAGE_ONLY')
        receipt = self.submit(self.call(MAIN + '/context'), draft)
        self.assertEqual(preview['rendered'], receipt['rendered'])

    def test_chime_explicit_facet_cannot_read_native_memory(self):
        cli('new', '测试档', '--story', 'chime')
        note = {'summary': 'NATIVE_ONLY', 'participants': ['traveler']}
        native = self.submit(self.call(MAIN + '/context'), dict(TURN, graph={'events': {'note': note}}))
        self.assertIn('NATIVE_ONLY', cli('scene', '--as', 'traveler'))

        def switch(ctx, facet, kind):
            action = dict(id='switch', type='chime.' + kind, roles={'actor': 'node:' + facet})
            draft = dict(input=kind, narration='PRIVATE', advance={'event_only': True}, actions=[action])
            preview = self.query('graph', 'preview', draft=draft)
            result = self.submit(ctx, draft)
            self.assertEqual(preview['rendered'], result['rendered'])
            self.assertEqual(preview['evolution'], result['evolution'])
            return result

        asleep = switch(native, 'body', 'Sleep')
        scene = self.query('scene', '--as', 'traveler')
        self.assertEqual(scene['scene'], 'node:station')
        self.assertNotIn('cognition', scene)
        self.assertEqual(scene, json.loads(cli('scene', '--as', 'traveler')))
        self.assertEqual(scene, self.call(MAIN + '/studio', token='admin')['perceptions']['traveler'])
        self.assertNotIn('NATIVE_ONLY', self.call(MAIN + '/context')['text'])
        self.assertEqual(self.query('graph', 'memories', 'traveler'), [])
        self.assertIn('NATIVE_ONLY', cli('graph', '--node', str(native['node']), 'memories', 'traveler'))
        switch(asleep, 'sleeper', 'Wake')
        self.assertIn('NATIVE_ONLY', cli('context'))

    @unittest.skipUnless(CLIENT.is_file(), 'build Go client first')
    def test_go_client_forwards_context_and_private_scene(self):
        bridge.create_new_save('测试档', 'herbalist')

        def go(*args, draft=None):
            return json.loads(subprocess.check_output([CLIENT, '--url', self.url, '--save', '测试档', '--branch',
                                                       'main', '--json', *args], input=json.dumps(draft), encoding='utf-8',
                                                      env=self.client_env()))

        ctx = go('context')
        self.assertEqual(ctx['text'], self.call(MAIN + '/context')['text'])
        preview = json.loads(go('graph', 'preview', draft=letter())['text'])
        self.assertEqual(preview['version'], ctx['version'])
        self.assertEqual(go('commit', ctx['version'], draft=letter())['rendered'], preview['rendered'])
        for args in (('scene', '--as', 'keeper'), ('graph', 'memories', 'keeper')):
            self.assertEqual(json.loads(go(*args)['text']), self.query(*args))
