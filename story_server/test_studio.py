"""Studio HTTP contracts on disposable saves only."""

from copy import deepcopy
import json
import select
from unittest.mock import patch
from urllib.request import Request, urlopen

from .service import QUERIES, bridge, parser, story
from .studio import AuthorDraft, changes
from .test_http import IsolatedHTTP, MAIN, SAVE, SIDE, TURN


class StudioHTTP(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)

    def studio(self, path=MAIN, regenerate=False):
        return self.call(path + '/studio?regenerate=' + str(regenerate).lower(), token='admin')

    def preview(self, base, draft, path=MAIN, expected=200):
        body = dict(version=base['version'], draft=draft, regenerate='original_input' in base)
        return self.call(path + '/studio/preview', body, 'admin', expected)

    def assert_settlement(self, base, draft, preview, path=MAIN, **options):
        self.assertEqual(preview['version'], base['version'])
        predicted = deepcopy(base['snapshot'])
        for delta in preview['diff']:
            *parents, key = delta['path']
            target = predicted
            for parent in parents:
                target = target[parent]
            self.assertEqual(key in target, 'before' in delta)
            if 'before' in delta:
                self.assertEqual(target[key], delta['before'])
            if 'after' in delta:
                target[key] = delta['after']
            else:
                del target[key]
        receipt = self.call(path + '/turns', dict(version=base['version'], turn=draft, request_id='settle', **options))
        self.assertEqual(receipt['rendered'], preview['rendered'])
        self.assertEqual(receipt['outcomes'], preview['report']['outcomes'])
        saved = self.call(path.split('/branches/')[0] + '/nodes/' + str(receipt['node']), token='admin')
        self.assertEqual(predicted, saved['snapshot'])

    def test_branch_bound_schemas_and_permissions(self):
        self.call(MAIN + '/studio', token=None, expected=401)
        self.call(MAIN + '/studio', expected=403)
        self.call(MAIN + '/studio/preview', {}, expected=403)
        self.call(SIDE + '/studio', token='admin', expected=404)
        self.call(MAIN + '/studio?regenerate=true', token='admin', expected=400)
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        main = self.studio()
        self.assertNotIn('original_input', main)
        context = self.call(MAIN + '/context')
        for key in ('save', 'branch', 'node', 'step', 'version'):
            self.assertEqual(main[key], context[key])
        self.assertNotEqual(main['version'], self.studio(SIDE)['version'])
        self.assertEqual(main['queries'], list(QUERIES))
        rules = story.for_registry(main['snapshot']['definitions'])
        self.assertEqual(main['turn_schema'], rules.schema('turn'))
        self.assertEqual(main['author_schema'], AuthorDraft.model_json_schema())
        self.assertIn('actions', main['turn_schema']['properties'])
        detail = self.call(SAVE + '/nodes/0', token='admin')
        for key in ('snapshot', 'perceptions', 'panel', 'types'):
            self.assertEqual(main[key], detail[key])
        self.preview(main, TURN, SIDE, 409)
        self.preview(main, dict(TURN, minutes=-1), expected=400)
        self.call(MAIN + '/studio/preview', dict(version=main['version'], draft=TURN, regenerate='side'), 'admin', 422)
        self.call(SAVE + '/control', {'who': 'keeper'}, 'admin')
        self.call(SIDE + '/studio?regenerate=true', token='admin', expected=400)
        self.assertEqual(self.studio(), main)

    def test_regeneration_uses_parent_and_preserves_input(self):
        base = self.studio()
        original = dict(TURN, input='等' * 300)
        self.call(MAIN + '/turns', dict(version=base['version'], turn=original, request_id='first'))
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        head = self.studio()
        retry = self.studio(regenerate=True)
        self.assertEqual(retry['original_input'], original['input'])
        self.assertEqual(retry['version'], self.call(MAIN + '/context?regenerate=true')['version'])
        self.assertNotIn(retry['version'], (base['version'], head['version']))
        for key in ('node', 'step', 'snapshot', 'types', 'perceptions', 'panel'):
            self.assertEqual(retry[key], base[key])
        self.preview(retry, TURN, expected=400)
        self.preview(base, original, expected=409)
        self.preview(dict(retry, version=head['version']), original, expected=409)
        draft = dict(original, minutes=3, narration='雨又大了。')
        preview = self.preview(retry, draft)
        self.assertEqual(len(self.call(SAVE, token='admin')['branches']), 2)
        self.assert_settlement(retry, draft, preview, regenerate='rewrite')
        self.assertEqual(self.studio(), head)
        self.assertEqual(self.call(SAVE, token='admin')['active_branch'], 'side')
        self.assertIsNone(story.active_name())

    def test_read_only_preview_and_sse(self):
        base = self.studio()
        draft = dict(TURN, narration=[{'type': 'narrative.Event', 'payment': 0}],
                     payments=[{'from': 'traveler', 'to': 'keeper', 'amount': 3, 'reason': '草药'}])
        request = Request(self.url + '/api/v1/events', headers={'Authorization': 'Bearer admin'})
        with urlopen(request, timeout=4) as stream:
            self.assertIn(b'ready', stream.readline())
            stream.readline()
            preview = self.preview(base, draft)
            self.assertEqual(self.preview(base, draft), preview)
            with patch('story_server.assistant._assist', return_value={'draft': draft, 'version': base['version']}):
                body = dict(draft=draft, version=base['version'])
                self.call(MAIN + '/assist', body, expected=403)
                self.call(MAIN + '/assist', body, 'admin')
            self.assertIn('余额 9 金币', preview['rendered'])
            self.assertEqual(self.studio(), base)
            with story.database(story.slot('测试档')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM nodes').fetchone(), (1,))
                self.assertEqual(db.execute('SELECT count(*) FROM turn_receipts').fetchone(), (0,))
            self.assertFalse(select.select([stream], [], [], .1)[0])
            self.assert_settlement(base, draft, preview)
            self.assertIn(b'changed', stream.readline())
        self.preview(base, draft, expected=409)

    def test_interrupt_clips_time_and_drops_endpoint_edits(self):
        task = dict(task_id='call', due_time=4, requires_player_decision=True, reason='电话响起。',
                    event={'event_id': 'phone', 'event_type': 'phone'})
        setup = dict(TURN, minutes=0, simulation={'schedule': [task]})
        self.call(MAIN + '/turns', dict(version=self.studio()['version'], turn=setup, request_id='schedule'))
        base = self.studio()
        draft = dict(TURN, minutes=45, changes={'world': {'weather': '晴'}})
        preview = self.preview(base, draft)
        report = preview['report']['simulation']
        self.assertEqual((report['status'], report['actual_end_time'], report['target_time']), ('interrupted', 4, 45))
        self.assertIn('interrupted 4 电话响起。', preview['rendered'])
        self.assertNotIn(TURN['narration'], preview['rendered'])
        self.assertNotIn(['world', 'weather'], [row['path'] for row in preview['diff']])
        self.assert_settlement(base, draft, preview)

    def test_resource_rules_and_effects(self):
        bridge.create_new_save('harbor', 'harbor', seed=0, switch_to=False)
        path = '/api/v1/saves/harbor/branches/main'
        base = self.studio(path)
        draft = dict(TURN, minutes=60, invoke=[{'actor': 'reporter', 'action': 'life.Drink'}])
        preview = self.preview(base, draft, path)
        self.assertIn(dict(actor='reporter', field='body.hydration', before=69, after=94),
                      preview['report']['rule_effects'])
        self.assertIn(dict(path=['characters', 'reporter', 'body', 'hydration'], before=75, after=94), preview['diff'])
        self.assertTrue(preview['report']['resource_events'])
        self.assert_settlement(base, draft, preview, path)

    def test_pending_director_jobs_render_like_commit(self):
        job = dict(type='director_candidate', candidate_id='news', subgraph_root_id='scene:porch',
                   role='daily', next_eval_minute=2, reason='药铺的营业消息')
        cue = dict(event_id='cue', event_type='observation', projections_spec=[job])
        setup = dict(TURN, simulation={'events': [cue]})
        self.call(MAIN + '/turns', dict(version=self.studio()['version'], turn=setup, request_id='cue'))
        base = self.studio()
        preview = self.preview(base, TURN)
        self.assertTrue(preview['report']['simulation']['director']['requests'])
        self.assertIn('"deferred": ["news"]', preview['rendered'])
        self.assertNotIn('【导演结算】', preview['player_rendered'])
        self.assert_settlement(base, TURN, preview)

    def test_receipt_lookup_does_not_replay(self):
        url = MAIN + '/studio/receipts/settle'
        self.call(url, expected=403)
        self.assertEqual(self.call(url, token='admin'), {'found': False})
        base = self.studio()
        self.assert_settlement(base, TURN, self.preview(base, TURN))
        self.assertEqual(self.call(url, token='admin'), {'found': True, 'branch': 'main', 'node': 1})
        self.assertEqual(self.studio()['step'], 1)

    def test_catalog_tools(self):
        url = '/api/v1/catalog/inspect?command='
        self.call(url + 'card', expected=403)
        for query in ('card', 'card&who=shared.anna&tavern=true', 'schema&target=turn&story=tide',
                      'rulesets&ids=demo.rest'):
            self.assertTrue(self.call(url + query, token='admin')['data'])
        self.call(url + 'commit', token='admin', expected=422)
        self.call(url + 'rulesets', token='admin', expected=400)

    def test_cli_coverage(self):
        # New engine commands need an explicit decision about their Web surface.
        groups = {
            '资源库': 'schema rulesets resources card',
            '建档与选角': 'stories form casting preset new',
            '存档': 'list switch checkout tag fork copy undo control',
            '维护': 'archive restore visit depart',
            '工作台': 'context commit author',
            '查询': ' '.join(QUERIES),
        }
        self.assertEqual(set(parser._subparsers._group_actions[0].choices),
                         {cmd for group in groups.values() for cmd in group.split()})
        from .assistant import TURN as assistant_fields
        self.assertEqual(set(self.studio()['turn_schema']['properties']), assistant_fields)

    def test_structured_query_is_opt_in(self):
        for command, args in [('map', []), ('graph', ['outcomes']), ('graph', ['simulation', '--event', 'missing'])]:
            body = dict(command=command, args=args)
            old = self.call(MAIN + '/query', body)
            self.assertEqual(set(old), {'text'})
            result = self.call(MAIN + '/query', dict(body, structured=True))
            self.assertEqual(result, dict(text=old['text'], data=json.loads(old['text'])))
        self.assertEqual(set(self.call(MAIN + '/query', dict(command='cast', structured=True))), {'text'})
        self.call(MAIN + '/query', dict(command='studio', structured=True), expected=422)

    def test_diff_distinguishes_missing_null_and_boolean(self):
        self.assertEqual(list(changes({'a': None, 'x.y': True}, {'b': None, 'x.y': 1})), [
            {'path': ['a'], 'before': None}, {'path': ['b'], 'after': None},
            {'path': ['x.y'], 'before': True, 'after': 1}])
