"""Real HTTP with disposable slots and a separate, minimal local workspace."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from story_server.accounts import Accounts
from story_server.test_http import IsolatedHTTP, MAIN, SAVE, SIDE
from story_server import save_export
import engine_bridge as bridge
import resource_catalog
import resource_library as library
import stdlib
from user_scope import UserStorage, bind


NEW = '/api/v1/saves/new'
CAST = '/api/v1/stories/daycare/casting'
SOURCE = {'name': '测试档', 'story_id': 'daycare', 'seed': 42, 'casting': {
    'replace': {'teacher': {'card': 'shared.anna'}},
    'initial': {'characters': {'teacher': {
        'profile': {'supplement': 'SECRET', 'background': {'history': ['PRIVATE']},
                    'portrayal': {'notes': 'HIDDEN'}, 'identity': {'aliases': ['ALIAS']}},
        'body': {'height': '171.2', 'weight': '52.34'},
    }}},
}}


def endpoint(node=0, who='teacher'):
    return SAVE + f'/nodes/{node}/characters/{who}/export'


def approval(plan):
    return {'preview_id': plan['preview_id'], 'manifest_sha256': plan['manifest_sha256'], 'confirm': True}


class PrivateFeaturesHTTP(IsolatedHTTP):
    features = frozenset({'export', 'maintenance'})

    def fresh_user(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, STORY_DATA_DIR=root, STORY_MODE='multi', STORY_OPEN_SIGNUP='1',
                                     STORY_SAVE_BACKEND='sqlite'))
        os.environ.pop('STORY_ADMIN_TOKEN', None)
        Accounts.initialize(password='test password only')
        self.accounts = self.enterContext(Accounts.open())
        self.tokens = {name: self.accounts.register(name, 'test password only')['token'] for name in ('alice', 'bob')}
        self.users = {k: UserStorage(self.accounts, self.accounts.authenticate(v), self.features)
                      for k, v in self.tokens.items()}
        with bind(self.users['alice']):
            bridge.create_new_save('测试档', 'daycare', casting=SOURCE['casting'])
            bridge.create_new_save('origin', 'old-town')
        # Byte-identical nodes/UUIDs make ownership the only distinguishing input.
        shutil.copyfile(self.users['alice'].saves / '测试档.sqlite', self.users['bob'].saves / '测试档.sqlite')

    def test_export_tokens_plans_replays_and_private_revisions_are_scoped(self):
        path = endpoint()
        token = self.call(path + '/options', {}, 'alice')['source_token']
        self.call(path + '/preview', {'source_token': token}, 'bob', 409)
        with patch.object(save_export, 'MAX_PLANS', 1):
            a = self.call(path + '/preview', {'source_token': token}, 'alice')
            b = self.call(path + '/preview', {}, 'bob')
        ticket = approval(a)
        self.call(path + '/apply', ticket, 'bob', 409)
        self.call(path + '/target', {'preview_id': a['preview_id'], 'manifest_sha256': a['manifest_sha256'],
                                     'story_id': 'daycare'}, 'bob', 409)
        self.call(path + '/apply', ticket, 'alice', replayed=False)
        self.call(path + '/apply', ticket, 'bob', 409)
        self.call(path + '/apply', approval(b), 'bob', replayed=False)
        for user, plan in [('alice', a), ('bob', b)]:
            root = self.users[user].private
            self.assertEqual(list(root.iterdir()), [root / plan['package']])
            self.assertEqual((root / plan['package'] / 'package.yaml').read_text(), plan['manifest'])

    def test_maintenance_sources_and_archive_are_scoped(self):
        self.assertEqual(self.call(SAVE + '/maintenance', token='alice')['sources'], ['origin'])
        self.assertEqual(self.call(SAVE + '/maintenance', token='bob')['sources'], [])
        url = '/api/v1/saves/origin/maintenance/source'
        self.call(url, token='bob', expected=404)
        origin = self.call(url, token='alice')
        body = {'confirm': True, 'version': self.call(MAIN + '/context', token='bob')['version']}
        invite = {**body, 'alias': 'guest', 'who': 'anna',
                  **{k: v for k, v in origin.items() if k.startswith('source')}}
        self.call(MAIN + '/maintenance/visit', invite, 'bob', 404)
        self.call(MAIN + '/maintenance/archive', body, 'bob')
        self.assertTrue(self.call(SAVE + '/maintenance', token='bob')['archived'])
        self.assertFalse(self.call(SAVE + '/maintenance', token='alice')['archived'])


class ExportHTTP(IsolatedHTTP):
    features = frozenset({'export'})

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.content = root / 'content'
        self.builtin = resource_catalog.ROOT
        for key in ('daycare', 'narrative', 'shared'):
            shutil.copytree(resource_catalog.ROOT / key, self.content / key)
        self.enterContext(patch.object(resource_catalog, 'ROOT', self.content))
        self.enterContext(patch.object(library, 'CONTENT', self.content))
        self.enterContext(patch.object(bridge, '_resource_stamps', {}))
        for fn in (bridge.setting.library, bridge.setting.story, bridge.setting.world):
            self.addCleanup(fn.cache_clear)
        super().setUp()
        self.players = self.storage.private
        self.call(NEW, SOURCE, 'admin')

    def preview(self, node=0, **selection):
        return self.call(endpoint(node) + '/preview', selection, 'admin')

    def apply(self, plan, **kwargs):
        return self.call(endpoint(plan['node']) + '/apply', approval(plan), 'admin', **kwargs)

    def change(self, height):
        turn = {'input': 'PRIVATE INPUT', 'narration': 'PRIVATE TURN', 'minutes': 1,
                'changes': {'characters': {'teacher': {'body': {'height': height}}}}}
        version = self.call(MAIN + '/context')['version']
        return self.call(MAIN + '/turns', {'version': version, 'request_id': height, 'turn': turn})['node']

    def test_default_is_private_preview_and_atomic_idempotent_publish(self):
        before = {p.name: p.read_bytes() for p in self.slots.iterdir() if p.is_file()}
        plan = self.preview()
        self.assertFalse(list(self.players.iterdir()))
        self.assertEqual((plan['kind'], plan['generation']), ('template', 1))
        raw = plan['manifest']
        parsed = resource_catalog.parse_manifest(raw)
        self.assertEqual(set(parsed), {'format', 'id', 'package_id', 'name', 'version', 'requires',
                                       'dependency_ids', 'resources'})
        self.assertEqual(parsed['requires'], {'narrative': '1.0.0'})
        self.assertEqual(resource_catalog.player_id(parsed['package_id']), plan['package'])
        card, = parsed['resources']
        self.assertEqual(set(card), {'id', 'type', 'resource_id', 'resource_version', 'data'})
        self.assertEqual(card['type'], 'narrative.Character')
        self.assertEqual(card['data'], {'identity': {'name': '安娜'}})
        for text in ('SECRET', 'PRIVATE', 'ALIAS', 'HIDDEN', '测试档', 'shared.anna', 'sqlite', '171.2'):
            self.assertNotIn(text, json.dumps(plan, ensure_ascii=False))
        self.assertEqual(sha256(raw.encode()).hexdigest(), plan['manifest_sha256'])
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(self.apply, [plan, plan])
        self.assertEqual(a, b)
        self.assertEqual(a, self.apply(plan, replayed=True))
        path = self.players / plan['package'] / 'package.yaml'
        self.assertEqual(list(self.players.glob('*/*')), [path])
        self.assertEqual(path.read_bytes(), raw.encode())
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.slots.iterdir() if p.is_file()})
        other = self.preview()
        self.assertNotEqual(self.apply(other)['package'], a['package'])
        self.assertEqual(path.read_bytes(), raw.encode())
        self.assertIn(a['card'], self.call(CAST, token='admin')['cards'])

    def test_explicit_history_and_real_casting_without_original_card(self):
        historical = self.change('172.5')
        self.change('180')
        shutil.rmtree(self.content / 'shared')
        plan = self.preview(historical, display_name='北风', fields=['age_years', 'languages', 'hair'],
                            snapshot=['height', 'weight'])
        self.assertEqual(plan['kind'], 'snapshot')
        self.assertNotIn('PRIVATE', json.dumps(plan))
        self.change('185')  # This is a pinned node, not a request to follow the head.
        key = self.apply(plan, replayed=False)['card']
        self.assertIn(key, self.call(CAST, token='admin')['cards'])
        casting = {'replace': {'teacher': {'card': key}}}
        self.call(CAST + '/preview', {'casting': casting, 'seed': 7}, 'admin')
        saved = self.call(NEW, {'name': '新档', 'story_id': 'daycare', 'casting': casting, 'seed': 7}, 'admin')
        actor = saved['head_detail']['snapshot']['characters']['teacher']
        self.assertEqual(actor['profile']['id'], key)
        self.assertEqual(actor['profile']['identity']['name'], '北风')
        self.assertTrue(actor['profile']['identity']['age_approximate'])
        self.assertEqual((actor['body']['height'], actor['body']['weight']), ('172.5', '52.34'))
        partial = self.preview(snapshot=['height'])
        resource, = resource_catalog.parse_manifest(partial['manifest'])['resources']
        self.assertEqual(resource['data']['appearance'], {'height_cm': '171.2'})

    def test_auth_and_exact_approval(self):
        plan = self.preview()
        body = approval(plan)
        for suffix, data in [('preview', {}), ('apply', body)]:
            self.call(endpoint() + '/' + suffix, data, token=None, expected=401)
            self.call(endpoint() + '/' + suffix, data, expected=403)
        for selection in ({'fields': ['intimacy']}, {'snapshot': ['memories']}, {'path': '../test'},
                          {'snapshot': ['stamina']}, {'fields': ['supplement']}):
            self.call(endpoint() + '/preview', selection, 'admin', 422)
        self.call(endpoint(999) + '/preview', {}, 'admin', 400)
        self.call(endpoint(who='unknown') + '/preview', {}, 'admin', 404)
        self.call(endpoint(who='mother') + '/preview', {'snapshot': ['weight']}, 'admin', 400)
        self.call(endpoint(who='mother') + '/apply', body, 'admin', 409)
        self.call(endpoint(1) + '/apply', body, 'admin', 409)
        path = endpoint() + '/apply'
        self.call(path, dict(body, confirm=False), 'admin', 400)
        self.call(path, dict(body, confirm=1), 'admin', 422)
        self.call(path, dict(body, fields=['eyes']), 'admin', 422)
        self.call(path, dict(body, preview_id='0' * 64), 'admin', 409)
        self.call(path, dict(body, manifest_sha256='0' * 64), 'admin', 409)
        with patch.object(save_export, 'TTL', 0):
            expired = self.preview()
        self.apply(expired, expected=409)
        self.assertFalse(list(self.players.iterdir()))

    def test_manage_and_quota_failure_leave_plan_retryable(self):
        plan = self.call(endpoint() + '/preview', {}, 'manage')
        with patch.dict(os.environ, STORY_DISK_USER_BYTES='0'):
            self.call(endpoint() + '/apply', approval(plan), 'manage', 507)
        self.assertFalse(list(self.players.iterdir()))
        result = self.call(endpoint() + '/apply', approval(plan), 'manage', replayed=False)
        self.assertEqual(self.apply(plan, replayed=True), result)

    def test_revocation_after_verification_prevents_publication(self):
        plan = self.preview()
        verify = save_export._verified

        def revoke(*args):
            candidate = verify(*args)
            self.accounts.logout(self.principal)
            return candidate

        with patch.object(save_export, '_verified', revoke):
            self.apply(plan, expected=401)
        self.assertFalse(list(self.players.iterdir()))

    def test_changed_workspace_or_recreated_slot_requires_new_preview(self):
        plan = self.preview()
        with (self.content / 'narrative/package.yaml').open('a') as file:
            file.write('\n# edited\n')
        self.apply(plan, expected=409)
        plan = self.preview()
        self.call(SAVE, token='admin', method='DELETE')
        self.apply(plan, expected=409)
        self.call(NEW, SOURCE, 'admin')
        self.apply(plan, expected=409)
        self.assertFalse(list(self.players.iterdir()))

    def test_existing_target_directory_never_overwritten(self):
        plan = self.preview()
        target = self.players / plan['package']
        target.mkdir(parents=True)
        self.apply(plan, expected=409)
        self.assertEqual(list(target.iterdir()), [])

    def rich_source(self):
        self.call(SAVE, token='admin', method='DELETE')
        path = self.content / 'daycare/package.yaml'
        manifest = resource_catalog.parse_manifest(path.read_text())
        world = next(r['data'] for r in manifest['resources'] if r['type'] == 'narrative.World')
        world['stdlib'] = [*stdlib.DEFAULT, 'progression']
        world['archetypes']['world.Person']['capabilities'].append('equipment.Wearable')
        path.write_text(bridge._dump_yaml(manifest))
        self.call(NEW, SOURCE, 'admin')
        turn = {'input': 'RAW_INPUT', 'narration': 'RAW_LOG', 'minutes': 3,
                'changes': {'characters': {'teacher': {
                    'skills': ['alchemy', 'NOT_SELECTED'], 'knowledge': ['local knowledge', 'PRIVATE_KNOWLEDGE'],
                    'outfit': {'coat': 'blue'}, 'body': {'health': 75},
                    'extensions': {'effect': {'type': 'core.Integer', 'label': '效果', 'value': 5,
                                               'remaining_minutes': 9, 'audience': 'self', 'note': 'SECRET_NOTE'},
                                   'hidden': {'type': 'core.Integer', 'label': 'HIDDEN', 'value': 50}}}},
                            'relationships': {'teacher->child': {'trust': 12, 'promises': ['PRIVATE_PROMISE']}},
                            'items': {'vial': {'name': '玻璃瓶', 'location': {'target': 'label', 'relation': 'inside'}}},
                            'memory': {'recent': 'BACKGROUND_ONLY'}},
                'components': {'character:teacher': {'progression.Advancement': {'level': 2, 'xp': 110},
                                                       'progression.Practice': {'discipline': 'alchemy', 'mastery': 80}},
                               'character:child': {'progression.Practice': {'discipline': 'alchemy', 'mastery': 21}},
                               'item:label': {'equipment.Condition': {'durability': {'current': 9, 'capacity': 10}}}},
                'graph': {'events': {'theft': {'summary': 'OBJECTIVE_ONLY', 'participants': ['child'],
                                                'witnesses': ['teacher'], 'perspectives': {
                                                    'teacher': 'door open', 'child': 'OTHER_VIEW'}},
                                     'other': {'summary': 'OFF_STAGE', 'participants': ['mother']}}}}
        self.assertEqual(self.turn(turn)['node'], 1)

    def turn(self, turn):
        version = self.call(MAIN + '/context')['version']
        return self.call(MAIN + '/turns', {'version': version, 'request_id': version, 'turn': turn})

    def test_pov_growth_real_isolated_opening(self):
        self.rich_source()
        path = endpoint(1) + '/options'
        self.call(path, {}, expected=403)
        info = self.call(path, {}, 'admin')
        actor = info['actors']['teacher']
        self.assertEqual(set(actor['memories'].values()), {'door open', 'local knowledge', 'PRIVATE_KNOWLEDGE'})
        for secret in ('OBJECTIVE_ONLY', 'RAW_', 'OTHER_VIEW', 'OFF_STAGE', 'BACKGROUND_ONLY', 'SECRET', 'HIDDEN'):
            self.assertNotIn(secret, json.dumps(info))
        event = next(k for k, v in actor['memories'].items() if v == 'door open')
        plan = self.preview(1, source_token=info['source_token'], display_name='北风', standalone=True,
                            memories={event: '柜门开了', 'k0': None}, skills=['s0'], extensions=['effect'],
                            components=['progression.Advancement', 'progression.Practice'], outfit=['coat'],
                            characters={'child': {'components': ['progression.Practice']}},
                            items={'label': ['equipment.Condition'], 'vial': [], 'letter': []},
                            relationships=['teacher->child'], scenes={'entry': [], 'club': ['facilities']},
                            passages=['arch'], position=True, body=['health'])
        self.assertEqual(plan['conversions'][0]['before'], 'door open')
        for secret in ('theft', 'door open', 'RAW_', 'OBJECTIVE_ONLY', 'OTHER_VIEW', 'NOT_SELECTED', 'OFF_STAGE',
                       'PRIVATE', 'SECRET', 'HIDDEN', 'BACKGROUND_ONLY', 'shared.anna', '测试档', 'teacher', 'daycare'):
            self.assertNotIn(secret, plan['manifest'])
        self.apply(plan)
        self.call(SAVE, token='admin', method='DELETE')
        # Keep only narrative in the public root; the export stays private.
        root = Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(self.content / 'narrative', root / 'content/narrative')
        self.enterContext(patch.object(resource_catalog, 'ROOT', root / 'content'))
        self.enterContext(patch.object(library, 'CONTENT', root / 'content'))
        for fn in (bridge.setting.library, bridge.setting.story, bridge.setting.world):
            fn.cache_clear()
        detail = self.call(NEW, {'name': '测试档', 'story_id': plan['story_id']}, 'admin')['head_detail']
        snap = detail['snapshot']
        self.assertEqual((snap['step'], snap['world']['elapsed_minutes']), (0, 0))
        person = snap['characters']['c1']
        self.assertEqual(person['skills'], ['alchemy'])
        self.assertEqual(person['knowledge'], ['local knowledge'])
        self.assertEqual(person['body']['health'], 75)
        self.assertEqual(person['outfit']['coat'], 'blue')
        self.assertEqual(person['hands']['right'], 'start_i1')
        self.assertEqual(person['inventory'], ['start_i1'])
        self.assertEqual(snap['items']['start_i2']['location']['target'], 'start_i1')
        self.assertEqual(snap['items']['start_i3']['location']['scene'], 'start_r2')
        self.assertEqual(snap['components']['item:start_i1']['equipment.Condition']['durability']['current'], 9)
        self.assertEqual(snap['relationships']['c1->c2']['trust'], 12)
        self.assertNotIn('c2->c1', snap['relationships'])
        for who, expected in [('c1', ['柜门开了']), ('c2', [])]:
            args = {'command': 'graph', 'args': ['memories', who]}
            records = json.loads(self.call(MAIN + '/query', args)['text'])
            self.assertEqual([record['summary'] for record in records], expected)
        self.turn({'input': '练习', 'narration': '练习', 'minutes': 4, 'routes': {'c1': ['start_r2']},
                   'actions': [{'id': 'practice', 'type': 'progression.Learn', 'roles': {'actor': 'character:c1'},
                                'params': {'xp': 10, 'discipline': 'alchemy', 'mastery': 5}}]})
        after = self.call(SAVE + '/nodes/1', token='admin')['snapshot']
        self.assertEqual(after['characters']['c1']['extensions']['effect']['remaining_minutes'], 5)
        self.assertEqual(after['characters']['c1']['spatial']['scene'], 'start_r2')
        self.assertEqual([after['components']['character:' + key]['progression.Practice']['mastery']
                          for key in ('c1', 'c2')], [85, 21])

    def test_closed_edges_explicit_slots_and_two_mounts(self):
        choice = dict(items={'label': []}, scenes={'entry': [], 'club': []}, position=True,
                      passages=['arch', 'front'], relationships=['teacher->child'])
        for bad in [choice, {'items': {'letter': []}}, {'scenes': {'club': []}, 'items': {'letter': []}},
                    {'items': {'bag': []}}, {'memories': {'e0': None}}, {'extensions': ['hidden']},
                    {'components': ['inventory.Lot']}, {'standalone': True, **choice, 'external': ['scene:lane', 'character:child']}]:
            self.call(endpoint() + '/preview', bad, 'admin', 400)
        self.call(endpoint() + '/preview', {'source_token': '0' * 64}, 'admin', 409)
        plan = self.preview(**choice, external=['scene:lane', 'character:child'])
        self.assertNotIn('child', plan['manifest'])
        self.assertNotIn('lane', plan['manifest'])
        trial = {k: plan[k] for k in ('preview_id', 'manifest_sha256')}
        trial.update(story_id='daycare', bindings={'x1': 'shop', 'x2': 'mother'}, seed=70)
        self.call(endpoint() + '/target', trial, expected=403)
        self.call(endpoint() + '/target', dict(trial, bindings={}), 'admin', 400)
        tested = self.call(endpoint() + '/target', trial, 'admin')
        self.assertEqual(tested['openings']['guest']['bindings'], trial['bindings'])
        self.assertEqual(tested['seed'], 70)
        self.assertFalse(list(self.players.iterdir()))
        self.apply(plan)
        options = self.call(CAST, token='admin')['openings'][plan['opening']]
        mount = {'resource': plan['opening'], 'revision': options['revision']}
        for bindings in ({}, {'x1': 'lane', 'x2': 'missing'}, {'x1': 'teacher', 'x2': 'child'}):
            casting = {'openings': {'one': dict(mount, bindings=bindings)}}
            self.call(CAST + '/preview', {'casting': casting}, 'admin', 400)
            self.call(NEW, {'casting': casting, 'name': '拒绝', 'story_id': 'daycare'}, 'admin', 400)
        mount['bindings'] = {'x1': 'shop', 'x2': 'mother'}
        casting = {'openings': {'one': mount, 'two': mount}}
        preview = self.call(CAST + '/preview', {'casting': casting}, 'admin')
        self.assertEqual(preview['openings']['one']['bindings'], mount['bindings'])
        self.assertNotIn(plan['package'], preview['packages'])
        saved = self.call(NEW, {'name': '群像', 'story_id': 'daycare', 'casting': casting, 'seed': preview['seed']}, 'admin')
        snap = saved['head_detail']['snapshot']
        self.assertEqual(snap['controlled_id'], 'child')
        for prefix in ('one', 'two'):
            who = prefix + '_c1'
            self.assertEqual(snap['characters'][who]['inventory'], [prefix + '_i1'])
            self.assertIn(who + '->mother', snap['relationships'])
            self.assertNotIn(who + '->child', snap['relationships'])
            self.assertEqual(snap['passages'][prefix + '_p2']['a'], 'shop')
            self.assertEqual(snap['generations']['character:' + who], 1)

    def test_frozen_skill_provider_is_explicit_and_checked_again_at_mount(self):
        namespace, name = 'alchemy', 'alchemy.Brewing'
        definitions = {'types': {'alchemy.Skill': {'base': 'std.Percentage'}},
                       'properties': {'alchemy.mastery': {'type': 'alchemy.Skill', 'label': '熟练度', 'audience': 'self'}},
                       'components': {name: {'properties': {'mastery': 'alchemy.mastery'}}}}
        provider = {'id': 'alchemy.Types', 'type': 'core.TypePackage', 'resource_id': str(uuid4()),
                    'resource_version': '1.1.0', 'data': {'ir': 'story.types/1', 'id': namespace,
                                                        'version': '1.0.0', 'requires': {}, 'definitions': definitions}}
        package = {'format': resource_catalog.FORMAT, 'id': namespace, 'version': '1.0.0',
                   'package_id': str(uuid4()), 'resources': [provider]}
        path = self.content / namespace / 'package.yaml'
        path.parent.mkdir()
        path.write_text(bridge._dump_yaml(package))
        self.call(SAVE, token='admin', method='DELETE')
        self.call(NEW, {**SOURCE, 'casting': {**SOURCE['casting'], 'packages': [namespace]}}, 'admin')
        self.turn({'input': '学习', 'narration': '练习', 'minutes': 1, 'components': {
            'character:teacher': {name: {'mastery': 80}}, 'character:child': {name: {'mastery': 17}}}})
        choice = {'components': [name], 'characters': {'child': {'components': [name]}}}
        plan = self.preview(1, **choice)
        self.assertIn(provider['resource_id'], plan['manifest'])
        self.assertNotIn('story.types/1', plan['manifest'])
        self.apply(plan)
        mount = {'openings': {'party': {'resource': plan['opening']}}}
        self.call(CAST + '/preview', {'casting': mount}, 'admin', 400)
        mount['packages'] = [namespace]
        result = self.call(CAST + '/preview', {'casting': mount}, 'admin')
        self.assertEqual(result['openings']['party']['growth'], {
            'party_c1': {name: {'mastery': 80}}, 'party_c2': {name: {'mastery': 17}}})
        definitions['types']['alchemy.Skill']['max'] = 50
        path.write_text(bridge._dump_yaml(package))
        self.call(endpoint(1) + '/preview', choice, 'admin', 400)
        self.call(CAST + '/preview', {'casting': mount}, 'admin', 400)
        self.call(NEW, {'name': '不能截断', 'story_id': 'daycare', 'casting': mount}, 'admin', 400)

    def test_no_event_or_relationship_fallback_after_generation_reuse(self):
        self.rich_source()
        _, snap, recall = save_export._read(('测试档', 1, 'teacher'))
        snap['generations']['character:teacher'] += 1
        info = save_export.graph.inspect(snap, recall, 'teacher', [])
        self.assertEqual(info['relationships'], {})
        self.assertNotIn('door open', info['actors']['teacher']['memories'].values())

    def test_two_branches_do_not_mix_memories_or_inventory(self):
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        nodes = []
        for url, text in ((MAIN, 'main-only'), (SIDE, 'side-only')):
            turn = {'input': 'private', 'narration': 'private', 'minutes': 1,
                    'graph': {'events': {'same': {'participants': ['teacher'], 'summary': 'hidden',
                                                   'perspectives': {'teacher': text}}}},
                    'changes': {'items': {'parcel': {'name': text + ' item',
                                                     'location': {'target': 'label', 'relation': 'inside'}}}}}
            nodes.append(self.call(url + '/turns', {'version': self.call(url + '/context')['version'],
                                                    'request_id': text, 'turn': turn})['node'])
        self.assertNotEqual(*nodes)
        before = self.call(SIDE + '/context')['version']
        plan = self.preview(nodes[0], memories={'e0': None}, items={'label': [], 'parcel': []})
        self.assertIn('main-only item', plan['manifest'])
        self.assertNotIn('side-only', plan['manifest'])
        self.assertNotIn('hidden', plan['manifest'])
        self.apply(plan)
        self.assertEqual(self.call(SIDE + '/context')['version'], before)
        self.assertEqual(self.call(SAVE, token='admin')['active_branch'], 'side')

    def test_city_standalone_does_not_gain_body_location_or_grants(self):
        for key in ('coast', 'tide'):
            shutil.copytree(self.builtin / key, self.content / key)
        self.call(SAVE, token='admin', method='DELETE')
        self.call(NEW, {'name': '测试档', 'story_id': 'tide'}, 'admin')
        url = endpoint(who='city')
        plan = self.call(url + '/preview', {'standalone': True}, 'admin')
        self.call(url + '/apply', approval(plan), 'admin')
        saved = self.call(NEW, {'name': '城市', 'story_id': plan['story_id']}, 'admin')
        actor = saved['head_detail']['snapshot']['characters']['c1']
        self.assertTrue(actor.keys().isdisjoint({'body', 'spatial', 'inventory', 'observation_sources'}))
