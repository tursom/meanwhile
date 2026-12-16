import json
import shutil
import subprocess
import sys
import unittest
import yaml
from pathlib import Path

import user_scope
from test_cli_fixtures import offline_environment
from test_package_fixtures import resource


class StoryTest(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(offline_environment())
        self.root = root / 'repo'
        self.root.mkdir()
        # Release the account lock before the child opens the same deployment.
        with user_scope.offline() as storage:
            self.slots = storage.saves
        source = Path(__file__).resolve().parent
        engine = self.root / 'engine'
        engine.mkdir()
        for path in source.glob('*.py'):
            shutil.copy(path, engine)
        for package in ('type_system', 'core', 'stdlib', 'compiler', 'domains', 'runtime'):
            shutil.copytree(source / package, engine / package, ignore=shutil.ignore_patterns('__pycache__'))
        for folder, modules in (
            ('admin', ('engine_bridge', 'resource_library')),
            ('story_server', ('__init__', 'accounts', 'account_store', 'account_secrets')),
        ):
            target = self.root / folder
            target.mkdir()
            for module in modules:
                shutil.copy(source.parent / folder / f'{module}.py', target)
        shutil.copytree(source.parent / 'content', self.root / 'content')
        self.cli('new', '原档')
        self.assertTrue((self.slots / '原档.sqlite').is_file())

    def package_path(self, name):
        return self.root / 'content' / name / 'package.yaml'

    def detach_content(self):
        # The offline loader accepts an empty workspace, not dangling dependencies.
        (self.root / 'content').rename(self.root.parent / 'detached-content')

    def package(self, name):
        return yaml.safe_load(self.package_path(name).read_bytes())

    def write_package(self, package):
        self.package_path(package['id']).write_text(
            yaml.safe_dump(package, allow_unicode=True, sort_keys=False), encoding='utf-8')

    @staticmethod
    def resource(package, key):
        entry, = (r for r in package['resources'] if r['id'] == key)
        return entry['data']

    def cli(self, *args, fail=False, turn=None):
        result = subprocess.run([sys.executable, '-E', 'engine/story.py', *args], cwd=self.root,
                                input=json.dumps(turn), capture_output=True, encoding='utf-8')
        self.assertEqual(result.returncode, int(fail), result.stderr)
        return result.stderr if fail else result.stdout

    def snapshot(self, *args):
        return json.loads(self.cli('show', '--json', *args))['snapshot']

    def token(self):
        return json.loads(self.cli('show', '--json'))['version']

    def test_player_creation_and_freeze(self):
        form = json.loads(self.cli('form'))
        self.assertEqual(form['player'], 'shared.tursom')
        self.assertCountEqual(form['templates'], ['shared.anna', 'shared.tursom'])
        self.assertEqual(form['types']['height'], 'Height')
        self.assertNotIn('cash', json.loads(self.cli('form', '--start', '春节'))['types'])
        answers = {'name': '小林', 'age': 21, 'height': '175.5', 'weight': '65', 'major': '音乐',
                   'traits': ['谨慎'], 'russian': 'intermediate', 'cash': 25000,
                   'other': '有绝对音感', '_extensions': {
                       'absolute_pitch': {'type': 'core.Boolean', 'label': '绝对音感', 'value': True}}}
        self.cli('new', '小林线', '--answers', '-', turn=answers)
        snapshot = self.snapshot()
        card = snapshot['characters']['tursom']['profile']
        self.assertEqual(card['by_origin'], {})
        self.assertEqual(card['identity']['name'], '小林')
        self.assertEqual(card['languages']['ru'], 'intermediate')
        self.assertEqual(card['personality']['traits'], ['谨慎'])
        player = snapshot['characters']['tursom']
        self.assertEqual(player['body']['height'], '175.5')
        self.assertEqual(player['cash'], 25000)
        self.assertTrue(player['extensions']['absolute_pitch']['value'])
        self.assertIn('小林是从中国', self.cli('context'))
        self.assertIn('**你**　`25,000 卢布`', self.cli('show'))
        self.assertEqual(self.snapshot('原档')['characters']['tursom']['profile']['identity']['name'], 'tursom')
        self.commit(self.token(), changes={'characters': {'tursom': {'profile': card}}}, fail=True)
        self.detach_content()
        self.cli('fork', '分线')
        self.commit(self.token())
        self.cli('copy', '带卡副本')
        self.cli('undo')
        self.assertEqual(self.snapshot(), snapshot)
        self.assertEqual(json.loads(self.cli('player', '带卡副本')), card)
        self.assertIn('小林', self.cli('context'))

    def test_control_branch_and_viewpoint(self):
        self.commit(self.token(), routes={'anna': ['cafe']})
        before = self.snapshot()
        self.cli('fork', '安娜视角')
        token = self.token()
        for who in ('tursom', 'unknown'):
            self.cli('control', who, '--version', token, fail=True)
        self.commit(token, fail=True, changes={'controlled_id': 'anna'})
        self.cli('control', 'anna', '--version', token)
        self.cli('control', 'tursom', '--version', token, fail=True)
        after = self.snapshot()
        self.assertEqual(after['controlled_id'], 'anna')
        self.assertEqual(after['world'], {**before['world'], 'location': '街角甜品咖啡馆'})
        for field in ('characters', 'items', 'memory', 'relationships'):
            self.assertEqual(after[field], before[field])
        self.assertEqual(after['turn']['minutes'], 0)
        self.assertEqual(json.loads(self.cli('scene'))['scene'], 'cafe')
        self.assertEqual(json.loads(self.cli('player')), after['characters']['anna']['profile'])
        self.assertIn('* anna', self.cli('cast'))
        self.assertIn('12,000 卢布', self.cli('panel'))
        self.cli('context', '--regenerate', fail=True)
        self.cli('checkout', 'main')
        self.assertEqual(self.snapshot(), before)
        self.cli('checkout', '安娜视角')
        self.assertEqual(self.snapshot(), after)
        self.cli('undo')
        self.assertEqual(self.snapshot(), before)

    def test_control_at_start(self):
        self.cli('new', '失败', '--control', 'unknown', fail=True)
        self.cli('new', '换人', '--control', 'anna', '--answers', '-', turn={'name': '林青'})
        data = self.snapshot()
        self.assertEqual(data['step'], 0)
        self.assertEqual(data['controlled_id'], 'anna')
        self.assertNotIn('爱恋值', self.cli('panel'))
        context = self.cli('context')
        self.assertIn('林青是从中国', context)
        self.assertIn('玩家实例：anna', context)
        self.assertEqual(context.count('"controller":"player"'), 1)
        self.cli('switch', '原档')
        self.cli('visit', '换人', 'anna', '--as', 'guest', '--version', self.token(), fail=True)
        self.cli('visit', '换人', 'tursom', '--as', 'guest', '--version', self.token())
        self.assertEqual(self.snapshot()['characters']['guest']['profile']['identity']['name'], '林青')

    def test_invalid_creation_does_not_select_or_publish(self):
        original = self.token()
        for data in [{'age': True}, {'age': 0}, {'russian': 'fake'}, {'cash': -10},
                     {'name': ' '}, {'height': 170}, {'unknown': 'a'}, {'_generated': {'name': 'x'}},
                     {'other': 'x', '_extensions': {'cash': {'type': 'core.Integer', 'label': 'x', 'value': 3}}}]:
            with self.subTest(data=data):
                self.cli('new', '失败', '--answers', '-', turn=data, fail=True)
        self.cli('new', '失败', '--start', '春节', '--answers', '-', turn={'cash': 1}, fail=True)
        self.assertIn('未装配的人物资源', self.cli('new', '失败', '--player', 'anna', fail=True))
        self.assertFalse((self.slots / '失败.sqlite').exists())
        self.assertEqual(self.token(), original)

    def test_fantasy_creation(self):
        form = json.loads(self.cli('form', '--story', 'herbalist'))
        self.assertNotIn('major', form['types'])
        self.assertNotIn('travel_note', form['types'])
        self.assertIn('travel_note', form['generated'])
        self.cli('new', '奇旅', '--story', 'herbalist', '--answers', '-', turn={
            'lineage': '人类', 'skills': ['采药'], 'gear': ['地图', '手杖'],
            '_generated': {'travel_note': '斗篷沾着泥点'}})
        state = self.snapshot()
        player = state['characters']['traveler']
        self.assertEqual(player['profile']['identity']['occupation'], '旅人')
        self.assertEqual(player['cash'], 12)
        self.assertEqual(player['skills'], ['采药'])
        self.assertEqual(player['extensions']['travel_note']['value'], '斗篷沾着泥点')
        self.assertEqual([state['items'][k]['name'] for k in player['inventory']], ['地图', '手杖'])
        self.assertNotIn('斗篷沾着泥点', self.cli('panel'))

    def test_creation_policy_and_alternate_template(self):
        story = self.package('saint_petersburg')
        story['resources'].append(resource('saint_petersburg.Alternate', 'narrative.Character',
                                           {'identity': {'name': '明'}}, extends='shared.tursom'))
        rules = self.resource(story, 'saint_petersburg.Story')
        rules['creation'].update({
            'major': {'field': 'identity.major', 'label': '专业', 'type': 'Text', 'mode': 'required'},
            'gift': {'field': 'state.skills', 'label': '技能', 'type': 'List', 'mode': 'derived',
                     'source': 'major', 'mapping': {'音乐': ['视唱练耳']}},
            'luck': {'field': 'state.extensions.luck', 'label': '运气', 'type': 'Integer',
                     'mode': 'random', 'min': 1, 'max': 100},
            'secret': {'field': 'state.extensions.secret', 'label': '隐藏属性', 'type': 'Text',
                       'mode': 'hidden', 'default': '隐藏内容'},
        })
        self.write_package(story)
        form = self.cli('form')
        self.assertIn('saint_petersburg.Alternate', json.loads(form)['templates'])
        self.assertNotIn('隐藏内容', form)
        self.assertIn('缺少必填项', self.cli('new', '缺少必填', fail=True))
        for name in ('变体一', '变体二'):
            self.cli('new', name, '--player', 'saint_petersburg.Alternate', '--seed', '3',
                     '--answers', '-', turn={'major': '音乐'})
        self.assertEqual(self.snapshot('变体一'), self.snapshot('变体二'))
        player = self.snapshot()['characters']['tursom']
        self.assertEqual(player['profile']['id'], 'saint_petersburg.Alternate')
        self.assertEqual(player['profile']['identity']['name'], '明')
        self.assertEqual(player['profile']['identity']['origin'], '中国')
        self.assertEqual(player['skills'], ['视唱练耳'])
        self.assertTrue(1 <= player['extensions']['luck']['value'] <= 100)
        self.assertEqual(player['extensions']['secret']['audience'], 'hidden')
        self.assertNotIn('隐藏内容', self.cli('show'))

    def test_simulation_menu_and_breakpoint(self):
        launch = {'event_id': 'launch', 'event_type': 'menu_update', 'location_id': 'scene:cafe',
                  'facts': {'menu': {'草莓拿铁': 350}}}
        setup = {'input': '等待', 'narration': '等了一会儿。', 'minutes': 0,
                 'simulation': {'schedule': [{'task_id': 'a', 'due_time': 10, 'event': launch},
                    {'task_id': 'b', 'due_time': 15, 'requires_player_decision': True, 'reason': '电话响起。',
                     'event': {'event_id': 'call', 'event_type': 'phone'}}]}}
        self.cli('commit', self.token(), turn=setup)
        token = self.token()
        skip = {'input': '等一个月', 'narration': '一个月过去了。', 'minutes': 43200}
        result = json.loads(self.cli('graph', 'preview', turn=skip))
        self.assertEqual(result['simulation']['actual_end_time'], 15)
        brief = json.loads(self.cli('graph', 'preview', '--brief', turn=skip))
        self.assertEqual(brief['simulation']['actual_end_time'], 15)
        self.assertEqual(brief['simulation']['reason'], '电话响起。')
        self.assertEqual(brief['simulation']['status'], 'interrupted')
        self.assertEqual(json.loads(self.cli('scene', '--after', '43200'))['preview_minutes'], 15)
        self.assertIsNone(json.loads(self.cli('graph', 'simulation', '--event', 'launch')))
        output = self.cli('commit', token, turn=skip)
        self.assertIn('interrupted 15 电话响起。', output)
        self.assertEqual(self.snapshot()['scenes']['cafe']['menu']['草莓拿铁'], 350)
        facts = json.loads(self.cli('graph', 'simulation', '--target', 'scene:cafe'))
        self.assertEqual(facts['constraints'][0]['valid_from'], 10)
        self.cli('undo')
        self.assertFalse(json.loads(self.cli('graph', 'simulation', '--target', 'scene:cafe'))['constraints'])

    def test_pinned_rules_without_sdk(self):
        (self.root / 'engine/story_sdk.py').unlink()
        story = self.package('saint_petersburg')
        demo = self.package('demo')
        story['requires']['demo'] = demo['version']
        story['dependency_ids']['demo'] = demo['package_id']
        config = self.resource(story, 'saint_petersburg.Story')
        config['starts']['初遇']['characters']['anna']['posture'] = 'lying'
        self.write_package(story)
        manifest = json.loads(self.cli('rulesets', 'demo.rest'))
        self.cli('new', '休息', '--story', 'old-town', '--start', '初遇')
        self.detach_content()
        self.assertIn(manifest[0]['sha256'], self.cli('context'))
        token = self.token()
        draft = {'input': '稍等', 'narration': '片刻后。', 'minutes': 3}
        preview = json.loads(self.cli('graph', 'preview', turn=draft))
        self.assertEqual(preview['rule_effects'][0]['after'], 66)
        brief = json.loads(self.cli('graph', 'preview', '--brief', turn=draft))
        self.assertEqual(brief['rule_effects'], preview['rule_effects'])
        self.assertNotIn('graph', brief)
        self.assertEqual(self.token(), token)
        self.cli('commit', token, turn=draft)
        self.assertEqual(self.snapshot()['characters']['anna']['body']['stamina']['current'], 66)
        self.cli('undo')
        self.assertEqual(self.snapshot()['characters']['anna']['body']['stamina']['current'], 60)

    def test_gc_preview_is_read_only(self):
        draft = {'input': '坐下', 'narration': '桌上有茶。', 'minutes': 0, 'changes': {'items': {
            'tea': {'name': '茶', 'lifecycle': {'policy': 'temporary', 'turns': 1}},
            'ice': {'name': '冰', 'lifecycle': {'policy': 'temporary', 'minutes': 3}}}}}
        self.cli('commit', self.token(), turn=draft)
        token = self.token()
        future = json.loads(self.cli('scene', '--after', '3'))
        self.assertIn('tea', future['items'])
        self.assertNotIn('ice', future['items'])
        report = json.loads(self.cli('graph', 'gc', '--dry-run', '--after', '3'))
        self.assertEqual(set(report['gc']['removed']), {'item:tea', 'item:ice'})
        self.assertEqual(report['stats']['tracked'], 0)
        step = {'input': '等', 'narration': '等了一会。', 'minutes': 3}
        self.assertEqual(report['gc'], json.loads(self.cli('graph', 'preview', turn=step))['gc'])
        self.assertEqual(token, self.token())
        self.cli('commit', token, turn=step)
        self.assertNotIn('tea', self.snapshot()['items'])
        self.cli('undo')
        self.assertIn('tea', self.snapshot()['items'])

    def test_types_read_only(self):
        self.cli('tag', '起点')
        before = self.cli('context')
        catalog = json.loads(self.cli('types', 'list'))
        self.assertTrue(catalog['digest'])
        self.assertEqual(list(catalog['entries']), sorted(catalog['entries']))
        key = 'std.Percentage'
        detail = json.loads(self.cli('types', '--slot', '原档', '--step', '0', 'describe', key))
        self.assertEqual(detail['id'], key)
        self.assertEqual(detail['digest'], catalog['digest'])
        self.assertEqual(catalog['entries'][key], {'kind': 'type', 'capabilities': detail['capabilities']})
        self.assertIsInstance(detail['definition'], dict)
        for selector, query in [(('--node', '0'), 'dependencies'), (('--tag', '起点'), 'usages')]:
            result = json.loads(self.cli('types', *selector, query, key))
            self.assertEqual(result, {'id': key, 'digest': catalog['digest'], query: detail[query]})
        self.cli('types', 'describe', 'std.Nonexistent', fail=True)
        self.assertEqual(self.cli('context'), before)

    def test_types_context_and_history(self):
        before = self.cli('context')
        expected = self.snapshot()['components']
        self.assertIn('physiology.Bladder', expected['character:anna'])
        cursor = before.split('cursor=')[1].split()[0]
        definitions = {
            'properties': {'local.percent': {'type': 'std.Percentage', 'label': '只在反射中出现'}},
            'components': {'local.Meter': {'properties': {'level': 'local.percent'}}},
        }
        graph = {'edge_types': {'graph.Link': {'source': 'core.Character', 'target': 'core.Character'}},
                 'edges': {'link': {'type': 'graph.Link', 'source': 'character:anna', 'target': 'character:tursom'}}}
        values = {'character:anna': {'local.Meter': {'level': 42}}, 'edge:link': {'local.Meter': {'level': 5}}}
        self.commit(self.token(), definitions=definitions, components=values, graph=graph)
        full = self.cli('context')
        turn = self.cli('context', '--since', cursor, '--mode', 'turn')
        delta = self.cli('context', '--since', cursor)
        for text in (before, full, turn, delta):
            self.assertNotIn('"definitions"', text)
            self.assertNotIn('"edge_types"', text)
            self.assertNotIn('只在反射中出现', text)
        self.assertIn('types list', full)
        self.assertIn('【上下文】turn', turn.splitlines()[1])
        self.assertIn('【上下文】delta', delta.splitlines()[1])
        for owner, components in values.items():
            expected.setdefault(owner, {}).update(components)
        self.assertEqual(json.loads(delta.splitlines()[-1])['changed']['state']['components'], expected)
        self.assertNotIn('local.Meter', json.loads(self.cli('types', '--step', '0', 'list'))['entries'])
        self.assertEqual(json.loads(self.cli('types', 'dependencies', 'local.Meter'))['dependencies'], ['local.percent'])
        self.assertIn('local.percent', json.loads(self.cli('types', 'usages', 'std.Percentage'))['usages'])
        self.assertEqual(self.snapshot()['components'], expected)

    def test_graph_parts_and_outcomes_at_tag(self):
        self.assertEqual(json.loads(self.cli('graph', 'parts', 'character:anna')), [])
        self.cli('graph', 'parts', 'character:missing', fail=True)
        self.commit(self.token(), definitions={'nodes': {
            'local.Clock': {'slots': {'dial': {'label': '表盘', 'accepts': ['local.Dial']}}},
            'local.Dial': {'role': 'part'},
        }}, graph={'nodes': {'clock': {'type': 'local.Clock'}}})
        self.commit(self.token(), actions=[{'id': 'mount', 'type': 'composition.Attach',
                                          'roles': {'parent': 'node:clock', 'part': 'node:dial'},
                                          'params': {'slot': 'dial', 'type': 'local.Dial'}}])
        self.cli('tag', '挂接')
        self.commit(self.token(), actions=[{'id': 'remove', 'type': 'composition.Delete',
                                          'roles': {'part': 'node:dial'}, 'params': {}}])
        self.assertEqual(json.loads(self.cli('graph', 'parts', 'node:clock')), [])
        part, = json.loads(self.cli('graph', '--tag', '挂接', 'parts', 'node:clock'))
        self.assertEqual((part['path'], part['ref'], part['type']), (['dial'], 'node:dial', 'local.Dial'))
        records = json.loads(self.cli('graph', 'outcomes', '--ref', 'node:dial'))
        self.assertEqual([r['id'] for r in records], ['remove', 'mount'])
        self.assertEqual(json.loads(self.cli('graph', '--tag', '挂接', 'outcomes')), records[1:])

    def test_graph_preview_and_branch(self):
        self.cli('fork', '图规则')
        token = self.token()
        rule = {'kind': 'signal', 'message': '钟声', 'source': 'scene:entrance', 'reach': 2,
                'target': 'core.Scene', 'projection': 'sound'}
        draft = {'input': '倾听', 'narration': '一声钟响。', 'minutes': 1, 'graph': {'rules': {'bell': rule}}}
        preview = json.loads(self.cli('graph', 'preview', turn=draft))
        self.assertEqual(preview['outcomes'], [])
        self.assertEqual(self.token(), token)
        self.commit(token, graph={'rules': {'bell': {**rule, 'source': 'scene:missing'}}}, fail=True)
        self.cli('commit', token, turn=draft)
        self.assertEqual(json.loads(self.cli('graph', '--step', '1', 'outcomes', '--ref', 'character:anna')), [])
        self.assertEqual(json.loads(self.cli('graph', 'effects')), preview['effects'])
        self.assertEqual(json.loads(self.cli('graph', '--node', '0', 'effects')), [])
        self.assertEqual(json.loads(self.cli('scene'))['signals'][0]['message'], '钟声')
        self.cli('checkout', 'main')
        self.assertEqual(json.loads(self.cli('graph', 'effects')), [])
        self.cli('checkout', '图规则')
        self.cli('copy', '冷图')
        self.cli('archive', '冷图')
        self.assertEqual(json.loads(self.cli('graph', '--slot', '冷图', 'effects')), preview['effects'])
        self.assertTrue((self.slots / '冷图.sqlite.zst').exists())
        self.cli('undo')
        self.assertEqual(json.loads(self.cli('graph', 'effects')), [])

    def test_starter_graph(self):
        story = self.package('saint_petersburg')
        config = self.resource(story, 'saint_petersburg.Story')
        config['starts']['初遇']['graph'] = {'projections': {'bonds': {'edges': ['core.Feelings'], 'direction': 'both'}}}
        self.write_package(story)
        self.cli('new', '预设图')
        args = ('graph', 'path', 'character:tursom', 'character:anna', '--projection', 'bonds')
        self.assertEqual(json.loads(self.cli(*args))['cost'], 1)
        self.cli('switch', '原档')
        self.cli(*args, fail=True)

    def test_event_context_scoped(self):
        event = {'summary': '收到了信封', 'participants': ['tursom'], 'witnesses': ['anna'],
                 'perspectives': {'anna': '误认为是账单'}}
        self.commit(self.token(), graph={'events': {'letter': event}})
        context = self.cli('context')
        self.assertEqual(context.count('收到了信封'), 1)
        self.assertNotIn('误认为是账单', context)
        memory = json.loads(self.cli('graph', 'memories', 'anna'))[0]
        self.assertEqual(memory['summary'], '误认为是账单')
        self.assertEqual(memory['role'], 'core.Witnessed')
        self.assertIn('core.Participated', context)
        self.cli('control', 'anna', '--version', self.token())
        self.assertIn('误认为是账单', self.cli('context'))

    def test_dynamic_scene_history(self):
        self.cli('fork', '新店')
        before = self.token()
        self.commit(before, fail=True, routes={'tursom': ['restaurant']})
        self.assertEqual(self.token(), before)
        self.commit(before, routes={'tursom': ['restaurant']}, changes={
            'scenes': {'restaurant': {'name': '巷口小馆', 'parent': 'old_town',
                                      'locals': {'owner': {'name': '小周', 'role': '店主'}},
                                      'menu': {'牛肉面': 450},
                                      'facilities': {'table': '窗边桌'},
                                      'extensions': {'special': {'type': 'core.Text', 'label': '今日特餐',
                                                                 'value': '牛肉面', 'audience': 'observable'}}}},
            'passages': {'new_door': {'a': 'street', 'b': 'restaurant', 'door': 'open'}}},
            schedule=[{'scene': 'restaurant', 'kind': 'lighting', 'after': 60, 'value': '灯光变暗'}])
        token = self.token()
        self.assertIn('灯光变暗', self.cli('scene', '--after', '60'))
        self.assertNotIn('灯光变暗', self.cli('scene'))
        self.assertEqual(self.token(), token)
        self.assertIn('牛肉面', self.cli('scene'))
        self.assertNotIn('牛肉面', self.cli('scene', '--as', 'anna'))
        self.assertNotIn('牛肉面', self.cli('panel', '--step', '0'))
        self.assertNotIn('安娜', self.cli('show'))
        self.commit(self.token(), routes={'tursom': ['street']})
        self.assertNotIn('牛肉面', self.cli('panel'))
        self.commit(self.token(), routes={'tursom': ['restaurant']})
        restaurant = json.loads(self.cli('scene'))
        self.assertEqual(restaurant['menu']['牛肉面'], 450)
        self.assertEqual(restaurant['locals']['owner']['name'], '小周')
        self.cli('undo')
        self.assertEqual(json.loads(self.cli('scene'))['scene'], 'street')
        self.cli('checkout', 'main')
        self.assertNotIn('restaurant', self.cli('map'))

    def test_worlds_and_cameo(self):
        self.assertIn('herbalist', self.cli('stories'))
        self.cli('new', '药铺', '--story', 'herbalist')
        context = self.cli('context')
        self.assertIn('雾松谷', context)
        self.assertIn('林间药铺店主', context)
        self.assertIn('characters.keeper.intimacy', context)
        self.assertNotIn('老公寓房东', context)
        self.assertNotIn('圣彼得堡', context)
        self.assertIn('12 金币', self.cli('panel'))
        self.assertNotIn('卢布', context)
        self.commit(self.token(), payments=[{'from':'traveler','to':'keeper','amount':2,'reason':'茶'}])
        self.assertEqual(self.snapshot()['characters']['keeper']['cash'], 42)
        self.cli('visit', '原档', 'anna', '--as', 'guest', '--version', self.token())
        state = self.snapshot()
        self.assertEqual(state['characters']['guest']['inventory'], [])
        self.assertEqual(state['characters']['guest']['spatial']['scene'], 'porch')
        self.assertEqual(state['visitors']['guest']['memories'], [])
        self.assertIsNone(state['characters']['guest']['body']['satiety'])
        self.assertNotIn('guest->traveler', state['relationships'])
        self.assertIn('老公寓房东', self.cli('cast'))
        self.assertNotIn('Are you hurt?', self.cli('context'))
        self.cli('context', '--regenerate', fail=True)
        self.cli('control', 'guest', '--version', self.token())
        self.cli('depart', 'guest', '--version', self.token(), fail=True)
        self.assertEqual(json.loads(self.cli('player')), state['characters']['guest']['profile'])
        self.cli('undo')
        self.cli('depart', 'guest', '--version', self.token())
        self.assertNotIn('guest', self.snapshot()['characters'])
        self.cli('undo')
        self.assertEqual(state, self.snapshot())
        self.cli('switch', '原档')
        self.assertNotIn('雾松谷', self.cli('context'))

    def test_travel_and_isolation(self):
        self.cli('new', '旧线', '--start', '春节')
        self.commit(self.token(), changes={'memory': {'recent': '只在新节点出现'}})
        before = (self.slots / '旧线.sqlite').read_bytes()
        self.cli('new', '异界', '--story', 'herbalist')
        base = self.snapshot()
        self.cli('fork', '来访线')
        token = self.token()
        for extra in [('--as','keeper'), ('--as','guest','--node','100'), ('--as','guest','--memories'),
                      ('--as','guest','--mode','travel','--item','missing')]:
            self.cli('visit','旧线','anna',*extra,'--version',token,fail=True)
        self.assertEqual(self.snapshot(), base)
        self.cli('visit', '旧线', 'anna', '--as', 'guest', '--mode', 'travel', '--node', '0',
                 '--memories', '--relationship', '--item', 'polar_bear_doll', '--version', token)
        state = self.snapshot()
        self.assertEqual(state['world'], base['world'])
        self.assertEqual(state['characters']['keeper'], base['characters']['keeper'])
        self.assertEqual(state['relationships']['keeper->traveler']['affection'], 0)
        self.assertEqual(state['relationships']['guest->traveler']['affection'], 100)
        self.assertEqual(state['characters']['guest']['cash'], 0)
        self.assertEqual(state['characters']['guest']['inventory'], ['guest__polar_bear_doll'])
        self.assertEqual(state['characters']['guest']['body']['stamina']['current'], 86)
        self.assertIn('体力怪物', self.cli('context'))
        self.assertNotIn('只在新节点出现', self.cli('context'))
        self.assertNotIn('公寓与租约', self.cli('context'))
        self.assertEqual((self.slots / '旧线.sqlite').read_bytes(), before)
        self.cli('copy', '带访客的副本')
        (self.slots / '旧线.sqlite').rename(self.root / '来源备份.sqlite')
        self.cli('switch', '带访客的副本')
        self.assertIn('体力怪物', self.cli('context'))
        self.assertEqual(self.snapshot(), state)
        self.cli('switch', '异界')
        self.commit(token, fail=True)
        self.commit(self.token(), changes={'characters': {'guest': {'pose':'望向柜台'}}})
        self.assertEqual(self.snapshot()['characters']['guest']['pose'], '望向柜台')
        self.cli('depart', 'guest', '--version', self.token())
        self.assertNotIn('guest__polar_bear_doll', self.snapshot()['items'])
        self.cli('checkout', 'main')
        self.assertEqual(self.snapshot(), base)
        self.assertEqual((self.root / '来源备份.sqlite').read_bytes(), before)

    def commit(self, token, fail=False, **updates):
        turn = {'input': '测试输入', 'narration': '测试事件', 'minutes': 5, **updates}
        return self.cli('commit', token, turn=turn, fail=fail)

    def test_incremental_context(self):
        # The original participant and current observer both stay in the window.
        self.cli('control', 'anna', '--version', self.token())
        full = self.cli('context')
        cursor = full.split('cursor=')[1].split()[0]
        views = [json.loads(s) for s in full.splitlines() if s.startswith('{"observers":')]
        self.assertEqual(len(views), 1)
        self.assertEqual(set(views[0]['observers']), {'anna', 'tursom'})
        same = self.cli('context', '--since', cursor)
        self.assertEqual(json.loads(same.splitlines()[-1]), {'changed': {}, 'removed': []})
        self.assertNotIn('【门口与陌生人】', same)
        self.assertIn('【送冬节】', self.cli('context', '谢肉节', '--since', cursor))
        self.assertIn('【上下文】full', self.cli('context', '--since', 'stale'))
        self.commit(self.token(), routes={'tursom': ['cafe']}, changes={'memory': {'next': '咖啡馆'}})
        delta = self.cli('context', '--since', cursor)
        self.assertIn('【上下文】delta', delta)
        changes = json.loads(delta.splitlines()[-1])
        self.assertEqual(changes['changed']['perceptions']['tursom']['scene'], 'cafe')
        self.assertIn(['perceptions', 'anna', 'people', 'tursom'], changes['removed'])
        self.assertIn(['perceptions', 'tursom', 'people', 'anna'], changes['removed'])
        self.assertEqual(changes['changed']['state']['memory']['next'], '咖啡馆')
        turn = self.cli('context', '--mode', 'turn', '--since', cursor)
        self.assertEqual(turn.count('"observers":'), 2)
        self.assertNotIn('"controller":', turn)
        retry = self.cli('context', '--regenerate', '--since', cursor)
        self.assertIn('【上下文】full', retry)
        for text in (full, same, delta, turn, retry):
            self.assertEqual(text.count('【意图理解】'), 1)
            self.assertEqual(text.count('【正文篇幅】默认中篇 500-800 字'), 1)
        self.commit(self.token())
        self.assertIn('【此前本线节选】', self.cli('context', '--since', cursor))
        self.cli('undo')
        self.assertIn('【上下文】full', self.cli('context', '--since', cursor))

    def test_departed_profile_invalidates_cursor(self):
        before = self.cli('context')
        self.assertIn('"instance_id":"anna"', before)
        self.assertIn('"character:anna"', before)
        cursor = before.split('cursor=')[1].split()[0]
        self.commit(self.token(), routes={'tursom': ['cafe']})
        current = self.cli('context', '--since', cursor)
        self.assertIn('【上下文】full', current)
        self.assertNotIn('"instance_id":"anna"', current)
        self.assertNotIn('"character:anna"', current)

    def test_origins_and_world(self):
        encounter = self.cli('context')
        self.assertIn('"affection":-2', encounter)
        self.assertNotIn('-2/100', encounter)
        self.assertIn('【门口与陌生人】', encounter)
        self.assertNotIn('broke butler', encounter)
        self.assertIn('characters.anna.intimacy', encounter)
        self.assertIn('characters.tursom.intimacy', encounter)
        self.assertNotIn('体力怪物', encounter)
        self.assertNotIn('加倍工作', encounter)
        self.assertNotIn('【送冬节】', encounter)
        self.assertIn('【送冬节】', self.cli('context', '谢肉节'))
        self.cli('new', '春节线', '--start', '春节')
        holiday = self.cli('context')
        self.assertIn('"affection":100', holiday)
        self.assertNotIn('100/100', holiday)
        self.assertIn('【中国年】', holiday)
        self.assertIn('体力怪物', holiday)
        self.assertIn('加倍工作', holiday)
        self.assertNotIn('【送冬节】', holiday)
        self.assertIn('* 春节线', self.cli('list'))
        self.assertIn('-2/100', self.cli('panel', '原档', '--as', 'anna'))
        self.assertEqual(holiday, self.cli('context'))

    def test_pinned_lore(self):
        story = self.package('saint_petersburg')
        lore = self.resource(story, 'saint_petersburg.Lore7')
        original = lore['content']
        before = self.cli('context', '谢肉节')
        self.assertIn('【送冬节】' + original, before)
        lore['content'] = '新版集市只在周末开放。'
        self.write_package(story)
        self.assertEqual(self.cli('context', '谢肉节'), before)
        self.cli('new', '新版世界书')
        current = self.cli('context', '谢肉节')
        self.assertIn('【送冬节】' + lore['content'], current)
        self.assertNotIn(original, current)

    def test_yaml_cards(self):
        cards = self.cli('card')
        self.assertIn('shared.anna 校验通过：安娜', cards)
        self.assertIn('shared.tursom 校验通过：tursom', cards)
        self.assertIn('identity', json.loads(self.cli('schema', 'card'))['properties'])
        self.assertIn('未装配的人物资源', self.cli('card', 'tursom', fail=True))
        player = json.loads(self.cli('card', 'shared.tursom'))
        self.assertEqual(player['id'], 'shared.tursom')
        self.assertIsNone(player['identity']['age_years'])
        self.assertNotIn('controller', player)
        export = json.loads(self.cli('card', 'shared.anna', '--tavern'))
        self.assertEqual(export['spec'], 'chara_card_v2')
        self.assertEqual(export['data']['mes_example'].count('<START>'), 3)
        self.assertNotIn('体力怪物', str(export))
        self.assertNotIn(export['data']['first_mes'], self.cli('context'))
        token = self.token()
        shared = self.package('shared')
        with self.package_path('shared').open('a', encoding='utf-8') as path:
            path.write('\nid: shared\n')
        self.assertIn('不能重复', self.cli('card', fail=True))
        data = self.resource(shared, 'shared.anna')
        data['identity']['age_years'] = '19'
        self.write_package(shared)
        self.assertIn('age_years', self.cli('card', fail=True))
        data['identity']['age_years'] = 19
        data['languages']['ja'] = 'none'
        self.write_package(shared)
        self.assertIn('说话规则与语言能力不符', self.cli('card', fail=True))
        data['languages']['ja'] = 'fluent'
        data['appearance']['height_cm'] = '150'
        self.write_package(shared)
        self.commit(token)
        self.assertEqual(self.snapshot()['characters']['anna']['body']['height'], '148')
        self.cli('new', '新卡')
        self.assertEqual(self.snapshot()['characters']['anna']['body']['height'], '150')

    def test_private_state_is_scoped(self):
        self.assertIsNone(self.snapshot()['characters']['anna']['intimacy'])
        self.cli('fork', '测试关系')
        token = self.cli('show').split()[1]
        for invalid in [{'willingness': True}, {'tension': 101}, {'physical_comfort': -1}]:
            self.commit(token, fail=True, changes={'characters': {'anna': {'intimacy': invalid}}})
        self.commit(token, changes={'characters': {
            'anna': {'intimacy': {'tension': 37, 'willingness': 'pause', 'extensions': {
                'organ_penis': {'type': 'core.Text', 'label': '性器', 'value': '常态，未受刺激', 'audience': 'self'},
                'organ_note': {'type': 'core.Text', 'label': '暗记', 'value': '不展示'}}}},
            'tursom': {'intimacy': {'physical_comfort': 82, 'willingness': 'willing'}}}})
        panel = self.cli('panel', '--as', 'anna')
        show = self.cli('show')
        self.assertIn('37/100', panel)
        self.assertIn('紧张度：', panel)
        self.assertNotIn('身体舒适度', panel)
        self.assertIn('意愿：暂停', panel)
        self.assertIn('性器：常态，未受刺激', panel)
        self.assertIn('身体舒适度：82/100', show)
        self.assertNotIn('82/100', panel)
        self.assertNotIn('紧张度', show)
        self.assertNotIn('暂停', show)
        self.assertNotIn('性器', show)
        for output in (panel, show):
            self.assertNotIn('暗记', output)
            self.assertNotIn('不展示', output)
        self.commit(self.cli('show').split()[1])
        people = self.snapshot()['characters']
        self.assertEqual(people['anna']['intimacy']['willingness'], 'pause')
        self.assertIsNone(people['tursom']['intimacy']['willingness'])
        self.assertEqual(people['tursom']['intimacy']['physical_comfort'], 82)
        self.cli('checkout', 'main')
        self.assertIsNone(self.snapshot()['characters']['tursom']['intimacy'])

    def test_branch_and_stale_commits(self):
        story = self.package_path('saint_petersburg')
        template = story.read_bytes()
        original = self.cli('show')
        self.cli('copy', '备份')
        self.assertEqual(original, self.cli('show'))
        self.cli('fork', '分支')
        self.commit(original.split()[1], fail=True)
        token = self.cli('show').split()[1]
        self.commit(token)
        self.assertIn('测试事件', self.cli('show'))
        self.commit(token, fail=True)
        self.cli('checkout', 'main')
        self.assertEqual(self.snapshot(), self.snapshot('备份'))
        self.commit(original.split()[1], fail=True)
        self.assertNotIn('测试事件', self.cli('show', '备份'))
        self.assertEqual(story.read_bytes(), template)

    def test_snapshot_and_historical_fork(self):
        start = self.snapshot()
        self.assertIsNone(start['characters']['anna']['mind']['stress'])
        self.commit(self.cli('show').split()[1], start_clock='23:58',
                    payments=[{'from': 'tursom', 'to': 'anna', 'amount': 6000, 'reason': '租金'}],
                    changes={'characters': {'anna': {'mind': {'stress': 20}, 'body': {'satiety': 42}}},
                             'relationships': {'anna->tursom': {'trust': 12}}})
        first = self.snapshot()
        self.assertEqual(first['step'], 1)
        self.assertEqual(first['world']['day'], 2)
        self.assertEqual(first['world']['clock'], '00:03')
        self.assertEqual(first['characters']['anna']['cash'], 18000)
        self.assertEqual(first['characters']['tursom']['cash'], 44000)
        self.assertEqual(first['characters']['anna']['body']['satiety'], 42)
        self.assertEqual(first['turn']['input'], '测试输入')
        self.commit(self.cli('show').split()[1], minutes=10, input='原分支的消费',
                    payments=[{'from': 'anna', 'to': 'external', 'amount': 200, 'reason': '测试'}])
        self.assertEqual(self.snapshot('--step', '0'), start)
        self.assertEqual(self.snapshot('--step', '1'), first)
        self.assertIn('测试输入', self.cli('history'))
        self.cli('fork', '过去', '--step', '1')
        self.assertEqual(self.snapshot(), first)
        self.cli('show', '--step', '2', fail=True)
        self.commit(self.cli('show').split()[1], minutes=20)
        self.assertEqual(self.snapshot()['world']['clock'], '00:23')
        self.assertEqual(len(list(self.slots.glob('*.sqlite'))), 1)
        marker = self.slots / 'CURRENT'
        self.assertFalse(marker.is_symlink())
        self.assertEqual(marker.read_text(encoding='utf-8').strip(), '原档')
        self.assertNotIn('原分支的消费', self.cli('history'))
        self.assertIn('cash: 17800 → 18000', self.cli('diff', '2', '3'))
        self.assertEqual(len(self.cli('tree').splitlines()), 4)
        self.cli('copy', '导出')
        self.assertEqual(self.snapshot('导出'), self.snapshot())
        self.cli('show', '导出', '--node', '2', fail=True)
        self.cli('checkout', 'main')
        self.assertEqual(self.snapshot()['world']['clock'], '00:13')
        self.assertIn('原分支的消费', self.cli('history'))
        self.cli('switch', '导出')
        self.assertNotIn('过去', self.cli('branches'))
        self.assertEqual(self.snapshot('--step', '1'), first)

    def test_tags_undo_regeneration(self):
        self.cli('undo', fail=True)
        self.commit(self.cli('show').split()[1], narration='旧版')
        original = self.snapshot()
        self.cli('tag', '第一次')
        self.cli('tag', '第一次', fail=True)
        self.cli('fork', 'main', fail=True)
        retry = self.cli('context', '--regenerate')
        self.assertNotIn('旧版', retry)
        self.assertIn('测试输入', retry)
        token = retry.split()[1]
        self.commit(token, fail=True)
        turn = {'minutes': 9, 'narration': '新版', 'input': '改变输入'}
        self.cli('commit', token, '--regenerate', '再试', turn=turn, fail=True)
        turn['input'] = '测试输入'
        self.cli('commit', token, '--regenerate', '再试', turn=turn)
        self.assertEqual(self.snapshot()['world']['elapsed_minutes'], 9)
        self.assertEqual(self.snapshot('--tag', '第一次'), original)
        self.assertIn('* 再试', self.cli('branches'))
        self.cli('undo')
        self.assertEqual(self.snapshot()['step'], 0)
        self.cli('fork', '恢复', '--node', '2')
        self.assertEqual(self.snapshot()['turn']['narration'], '新版')
        self.cli('checkout', 'main')
        self.assertEqual(self.snapshot(), original)

    def test_atomic_validation_and_calendar(self):
        self.cli('new', '春节线', '--start', '春节')
        before = self.snapshot()
        token = self.cli('show').split()[1]
        payment = {'from': 'anna', 'to': 'external', 'amount': 10000, 'reason': '测试'}
        self.commit(token, payments=[payment, payment], fail=True)
        self.commit(token, minutes=-2, fail=True)
        self.commit(token, changes={'characters': {'anna': {'cash': 1}}}, fail=True)
        self.commit(token, changes={'characters': {'anna': {'body': {'stamina': 120}}}}, fail=True)
        self.assertEqual(self.snapshot(), before)
        self.commit(token, minutes=1440)
        world = self.snapshot()['world']
        self.assertEqual((world['day'], world['weekday'], world['clock']), (99, '六', '09:35'))
        self.assertIsNone(world['occasion'])

    def test_rejects_overwrite_and_invalid_input(self):
        original = self.cli('show')
        self.cli('new', '原档', '--start', '春节', fail=True)
        self.cli('new', '../越界', fail=True)
        self.cli('switch', '不存在', fail=True)
        invalid = self.root / 'invalid-turn.json'
        invalid.write_text(json.dumps(self.resource(self.package('saint_petersburg'), 'saint_petersburg.Lore0')),
                           encoding='utf-8')
        self.assertIn('narration', self.cli('commit', original.split()[1], invalid.name, fail=True))
        self.assertEqual(original, self.cli('show'))

    def test_branch_local_extension_lifetime(self):
        self.cli('fork', '雨天')
        def change(edit, minutes, fail=False):
            self.commit(self.cli('show').split()[1], minutes=minutes, fail=fail,
                        changes={'items': {'suitcase': {'extensions': edit}}})
        change({'wetness': {'type': 'std.Bounded', 'min': 0, 'max': 100, 'value': 50, 'unit': '%',
                            'label': '湿度', 'audience': 'observable', 'importance': 'critical',
                            'remaining_minutes': 10},
                'mark': {'type': 'core.Text', 'label': '暗记', 'value': '三角形'}}, 30)
        self.assertIn('50%（剩余 10 分钟）', self.cli('panel'))
        self.assertNotIn('暗记', self.cli('panel'))
        self.assertIn('暗记', self.cli('context'))
        change({'wetness': {'increase': 60}}, 3, fail=True)
        change({'wetness': {'decrease': 10}}, 4)
        self.assertIn('湿度：40%（剩余 6 分钟）', self.cli('show'))
        self.commit(self.cli('show').split()[1], minutes=6)
        self.assertNotIn('wetness', self.snapshot()['items']['suitcase']['extensions'])
        self.cli('undo')
        self.assertIn('40%（剩余 6 分钟）', self.cli('panel'))
        self.cli('checkout', 'main')
        self.assertEqual(self.snapshot()['items']['suitcase']['extensions'], {})

    def test_typed_commit_and_rules_revision(self):
        first = self.cli('show').split()[1]
        self.commit(first, changes={'characters': {'anna': {'hands': {'left': 'tursom'}}}}, fail=True)
        self.assertEqual(len(self.cli('tree').splitlines()), 1)
        path = self.root / 'engine/stdlib/biology.py'
        with path.open('a', encoding='utf-8') as module:
            module.write('\n# No change to the catalogue.\n')
        self.assertEqual(self.token(), first)
        with path.open('a', encoding='utf-8') as module:
            module.write("\nTYPES['biology.Stamina']['unit'] = '点'\n")
        self.assertIn('存档已更新', self.commit(first, fail=True))
        self.assertIn('不能删除或改写原生定义', self.cli('show', '--json', fail=True))
        self.cli('new', '新版')
        token = self.cli('show').split()[1]
        self.commit(token, changes={'characters': {'anna': {'body': {'stamina': {'current': {'increase': 1}}}}}})
        self.assertIn('61/100点', self.cli('panel', '--as', 'anna', '--brief'))
        self.assertIn('60/100点', self.cli('panel', '--as', 'anna', '--step', '0'))
        self.assertEqual(self.snapshot()['schema_version'], 14)


if __name__ == '__main__':
    unittest.main()
