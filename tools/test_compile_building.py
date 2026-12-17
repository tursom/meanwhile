"""Run .venv/bin/python -m pytest tools/test_compile_building.py."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import meanwhile_v2
import msgpack
import pytest
import yaml

from meanwhile.apps.core import MeanwhileError, WorkspaceService
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.contracts import (ApplyRequest, AuthorityToken, CommandBatch, CommandCall, ErrorCode,
                                  QueryRequest, ResumeRequest, ScopeGrant, StoreOptions, Value)
from meanwhile.contracts.packaging import parse_manifest
from registry.backend.worker import compile_packages
from tools import compile_building as tool
from tools.compile_building import ref


def values(args):
    return {k: v if isinstance(v, Value) else Value(t=type(v).__name__, v=v) for k, v in args.items()}


class World:
    def __init__(self, runtime, perms=('read', 'write')):
        self.service = WorkspaceService(runtime)
        self.token = AuthorityToken(principal='tester', purpose='user_write', auth_epoch=1,
                                    scope_grants={'world': ScopeGrant(perms=list(perms))})

    def query(self, query, **args):
        result = self.service.query('preview', QueryRequest(token=self.token, query=query, params=values(args)))
        assert result['status'] == 'done' and result['complete']
        return unpack_value(result['data'])

    def apply(self, action, **args):
        revision = self.service.head('preview', 'main')
        command = CommandCall(action=action, scope='world', args=values(args))
        request = ApplyRequest(expected_rev=revision, token=self.token,
                               batch=CommandBatch(request_id=f'turn{revision}', commands=[command]))
        return self.service.apply('preview', request)


def node(key):
    return ref(key).model_dump()['v']


EXAMPLE = '''
preset: reality.Basic
places:
  kitchen: {name: 普通的现代家庭厨房, completion: commonsense}
  living_room: {name: 客厅, completion: listed, catalog: [lamp]}
passages:
  kitchen_living: {a: kitchen, b: living_room, door: open}
'''


class CompileBuilding(unittest.TestCase):
    def test_entryway_example_through_native_queue(self):
        source = Path(__file__).resolve().parents[1] / 'examples' / 'entryway.yaml'
        draft = tool.preview(source.read_text(encoding='utf-8'))
        self.assertEqual(draft['modeling']['overrides'], {'item:slipper_r': {'footwear': 'detailed'}})
        world = World(tool.open_preview(draft['opening']))
        player = ref('player')
        boots = world.query('std.clothing.Footwear', actor=player)
        self.assertEqual(boots, [dict(left=node('worn:left_shoe'), right=node('worn:right_shoe'))])
        change = dict(actor=player, left=ref('item:slipper_l'), right=ref('item:slipper_r'),
                      previous='at_feet', empty_confirmed=False)
        for invalid in [dict(previous_ids='boot_l'), dict(right=change['left'], left=change['right']),
                        dict(empty_confirmed=True)]:
            with self.assertRaises(MeanwhileError):
                world.apply('std.clothing.ChangePair', **(change | invalid))
            self.assertEqual(world.query('std.clothing.Footwear', actor=player), boots)
        self.assertEqual(world.apply('std.clothing.ChangePair', **change)['status'], 'committed')
        self.assertEqual(world.query('std.clothing.Footwear', actor=player),
                         [dict(left=node('item:slipper_l'), right=node('item:slipper_r'))])
        owned = world.query('std.inventory.Inventory', actor=player)
        self.assertEqual({r['item']['id']['id'] for r in owned if r['worn']},
                         {'item:slipper_l', 'item:slipper_r', 'worn:shirt'})
        for side in ['left', 'right']:
            boot = ref(f'worn:{side}_shoe')
            self.assertEqual(world.query('std.inventory.Locate', item=boot),
                             [dict(at=node('scene:hall'), relation='at', worn=False)])
            result = world.query('std.clothing.CheckFit', actor=player, item=boot, side=side)
            self.assertEqual(result[0]['fastening'], 'open')
        self.assertIn('白色宽大衬衫', [r['label'] for r in world.query('std.clothing.Outfit', actor=player)])

    def test_one_line_clothing_and_per_shoe_override(self):
        result = tool.preview(EXAMPLE + '''
modeling: {preset: daily}
clothing: 穿着一件宽大的白色衬衫
items:
  left: {name: 拖鞋, clothing: {type: wardrobe.HouseSlippers, side: left}, modeling: {domains: {footwear: detailed}}}
''')
        self.assertIn('equipment', result['modules'])
        self.assertEqual(result['modeling']['overrides'], {'item:left': {'footwear': 'detailed'}})
        story = next(row['data'] for row in result['manifest']['resources'] if row['type'] == 'narrative.Story')
        self.assertEqual(story['starts']['清晨']['characters']['player']['clothing'], '穿着一件宽大的白色衬衫')
        world = World(tool.open_preview(result['opening']))
        self.assertEqual(world.query('std.clothing.Description', actor=ref('player')),
                         [dict(description='穿着一件宽大的白色衬衫', remaining='')])
        self.assertNotIn('equipment', tool.preview(EXAMPLE)['modules'])

    def test_document_example(self):
        result = tool.preview(EXAMPLE)
        manifest, b = result['manifest'], result['building']
        self.assertEqual(b['policies'], dict(kitchen='commonsense', living_room='listed'))
        self.assertEqual(b['catalog']['living_room'], ['lamp'])
        self.assertFalse(b['sources'])
        self.assertEqual(set(manifest['requires']), {'narrative', 'building', 'reality'})
        for name, version in manifest['requires'].items():
            package = parse_manifest((tool.CONTENT / name / 'package.yaml').read_text(encoding='utf-8'))
            self.assertEqual(version, package['version'])
            self.assertEqual(manifest['dependency_ids'][name], package['package_id'])
        layout = next(r['data'] for r in manifest['resources'] if r['id'] == 'home.Map')
        self.assertEqual(layout['scenes']['kitchen'], {'name': '普通的现代家庭厨房'})
        self.assertEqual(layout['passages'], {'kitchen_living': dict(a='kitchen', b='living_room', door='open')})

    def test_no_inference_from_names(self):
        source = 'preset: reality.Basic\nplaces: {hall: {name: 直通客厅的走廊}, room: {name: 客厅有灯}}'
        result = tool.preview(source)
        layout = next(r['data'] for r in result['manifest']['resources'] if r['type'] == 'narrative.Map')
        self.assertEqual(layout['passages'], {})
        self.assertEqual(result['building']['policies'], dict(hall='forbidden', room='forbidden'))
        self.assertEqual(result['building']['catalog'], dict(hall=[], room=[]))

    def test_example_is_reproducible(self):
        folder = tool.CONTENT / 'kitchen'
        actual = tool.preview((folder / 'story.yaml').read_text(encoding='utf-8'))['manifest']
        expected = parse_manifest((folder / 'package.yaml').read_text(encoding='utf-8'))
        self.assertEqual(actual, expected)

    def test_fail_closed(self):
        for source in [EXAMPLE + 'places: {}', EXAMPLE + 'execute: true', EXAMPLE + 'start: !!str kitchen',
                       EXAMPLE.replace('客厅', '&x 客厅') + 'name: *x', EXAMPLE.replace('reality.Basic', 'reality.Types'),
                       EXAMPLE.replace('listed', 'forbidden'), EXAMPLE.replace('lamp', 'lamp, lamp'),
                       EXAMPLE.replace('lamp', 'unknown'), EXAMPLE.replace('open', 'broken'),
                       EXAMPLE.replace('b: living_room', 'b: missing'),
                       EXAMPLE + '  back: {a: living_room, b: kitchen, door: open}',
                       EXAMPLE + 'items: {thing: {name: 物品, carried: true, scene: kitchen}}']:
            with self.subTest(source=source), self.assertRaises(ValueError):
                tool.preview(source)

    def test_cli_only_writes_valid_new_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'home.yaml'
            target = Path(tmp) / 'home' / 'package.yaml'

            def run(*args):
                return subprocess.run([sys.executable, '-B', tool.__file__, source, *args],
                                      capture_output=True, text=True, cwd=tmp)

            source.write_text(EXAMPLE.replace('lamp', 'unknown'), encoding='utf-8')
            self.assertNotEqual(run('-o', target).returncode, 0)
            self.assertFalse(target.parent.exists())
            source.write_text(EXAMPLE, encoding='utf-8')
            preview = run('--preview')
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertIn('building:', preview.stdout)
            self.assertFalse(target.parent.exists())
            result = run('-o', target)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = target.read_text(encoding='utf-8')
            self.assertEqual(parse_manifest(text)['id'], 'home')
            self.assertNotEqual(run('-o', target).returncode, 0)
            self.assertEqual(text, target.read_text(encoding='utf-8'))


def test_cli_preview_replays_and_inventory_follows_passages(tmp_path):
    result = subprocess.run([sys.executable, '-B', tool.__file__, tool.CONTENT / 'kitchen/story.yaml',
                             '--preview', '--slot', 'maker'], cwd=tmp_path, check=True, text=True, capture_output=True)
    opening = yaml.safe_load(result.stdout)['opening']
    assert 'item:maker' in opening['initial_nodes']['world']
    world = World(tool.open_preview(opening))
    actor = ref('player')
    source = ref('detail:kitchen.brewer')
    via = ref('passage:kitchen_living')
    with pytest.raises(MeanwhileError) as invalid:
        world.apply('opening.Traverse', actor=actor, via=via, destination=ref('scene:outside'))
    assert invalid.value.code == ErrorCode.GUARD_REJECTED
    world.apply('opening.Traverse', actor=actor, via=via, destination=ref('scene:living_room'))
    assert world.query('std.building.InspectSource', actor=actor, source=source) == []
    assert world.query('std.building.Stock', actor=actor, item=ref('item:grounds'))[0]['portions'] == 2
    world.apply('opening.Traverse', actor=actor, via=via, destination=ref('scene:kitchen'))
    assert world.query('std.building.InspectSource', actor=actor, source=source)[0]['name'] == '咖啡机'


@pytest.mark.parametrize('door', ['closed', 'locked'])
def test_cannot_traverse_shut_passages(door):
    result = tool.preview(EXAMPLE.replace('door: open', 'door: ' + door))
    world = World(tool.open_preview(result['opening']))
    with pytest.raises(MeanwhileError) as blocked:
        world.apply('opening.Traverse', actor=ref('player'), via=ref('passage:kitchen_living'),
                    destination=ref('scene:living_room'))
    assert blocked.value.code == ErrorCode.GUARD_REJECTED


def test_catalog_is_local_whitelisted_and_single_use():
    result = tool.preview(EXAMPLE, slots=['first', 'second'])
    assert 'commonsense:kitchen.brewer' not in result['opening']['initial_nodes']['world']
    world = World(tool.open_preview(result['opening']))
    actor = ref('player')
    args = dict(actor=actor, source=ref('listed:living_room.lamp'), revision=0, name='')
    with pytest.raises(MeanwhileError) as remote:
        world.apply('std.building.Materialize', **args, item=ref('item:first'))
    assert remote.value.code == ErrorCode.GUARD_REJECTED
    world.apply('opening.Traverse', actor=actor, via=ref('passage:kitchen_living'),
                destination=ref('scene:living_room'))
    world.apply('std.building.Materialize', **args, item=ref('item:first'))
    world.apply('std.inventory.PickUp', actor=actor, item=ref('item:first'))
    assert world.query('std.inventory.Inventory', actor=actor)[0]['name'] == '台灯'
    with pytest.raises(MeanwhileError) as used:
        world.apply('std.building.Materialize', **args, item=ref('item:second'))
    assert used.value.code == ErrorCode.GUARD_REJECTED


def test_kitchen_source_barrier_and_two_real_cups():
    raw = (tool.CONTENT / 'kitchen/story.yaml').read_text(encoding='utf-8')
    result = tool.preview(raw, slots=['brewer', 'first', 'second', 'third'])
    world = World(tool.open_preview(result['opening']))
    actor, source = ref('player'), ref('detail:kitchen.brewer')
    args = dict(actor=actor, device=ref('item:brewer'), ingredient=ref('item:grounds'), recipe=ref('recipe:brew'))
    stock = dict(actor=actor, item=args['ingredient'])
    assert world.query('std.building.Stock', **stock) == [dict(kind='咖啡粉', portions=2)]
    pending = world.apply('std.building.Prepare', **args, product=ref('item:first'), source=source, revision=0)
    assert pending['status'] == 'suspended'
    task, = pending['barriers']
    assert task['reason'] == 'source_match'
    assert unpack_value(task['input_slice']) == dict(actor=node('player'), source=node('detail:kitchen.brewer'),
        item=node('item:brewer'), scene=node('scene:kitchen'), name='咖啡机', revision=0)
    assert world.query('std.building.Stock', **stock)[0]['portions'] == 2
    assert world.query('std.inventory.Locate', item=args['device']) == []
    receipt = world.service.resume('preview', ResumeRequest.model_validate(dict(
        continuation=pending['continuation'], token=world.token,
        payload=dict(kind='barrier_replies', replies={task['task_id']: dict(t='bool', v=True)}))))
    assert receipt['status'] == 'committed'
    assert world.query('std.building.InspectSource', actor=actor, source=source) == []
    with pytest.raises(MeanwhileError) as consumed:
        world.apply('std.building.Materialize', actor=actor, source=source, item=ref('item:third'), revision=0, name='')
    assert consumed.value.code == ErrorCode.GUARD_REJECTED
    for cup, remaining in [('first', 1), ('second', 0)]:
        item = ref('item:' + cup)
        if cup == 'second':
            assert world.apply('std.building.Process', **args, product=item)['status'] == 'committed'
        assert world.query('std.building.Stock', actor=actor, item=item) == [dict(kind='咖啡', portions=1)]
        assert world.query('std.building.Stock', **stock)[0]['portions'] == remaining
        assert world.query('std.building.InspectDevice', actor=actor, device=args['device']) == [
            dict(kind='brewer', water_ml=remaining * 200, capacity_ml=600)]
    blocked = world.apply('std.building.Process', **args, product=ref('item:third'))
    assert unpack_value(blocked['deliveries'][0]['payload'])['status'] == 'blocked'
    assert world.query('std.inventory.Locate', item=ref('item:third')) == []


def test_kitchen_demotion_needs_privilege_and_deadline():
    raw = (tool.CONTENT / 'kitchen/story.yaml').read_text(encoding='utf-8')
    world = World(tool.open_preview(tool.preview(raw)['opening']))
    args = dict(item=ref('item:mat'), source=ref('detail:kitchen.mat'))
    with pytest.raises(MeanwhileError) as denied:
        world.apply('std.building.Demote', **args, now=1440)
    assert denied.value.code == ErrorCode.UNAUTHORIZED
    world.token.scope_grants['world'].perms.append('system_sync')
    with pytest.raises(MeanwhileError) as early:
        world.apply('std.building.Demote', **args, now=1439)
    assert early.value.code == ErrorCode.GUARD_REJECTED
    assert world.apply('std.building.Demote', **args, now=1440)['status'] == 'committed'
    assert world.query('std.inventory.Locate', item=args['item']) == []
    assert world.query('std.building.InspectSource', actor=ref('player'), source=args['source'])[0]['count'] == 1


@pytest.mark.parametrize('extra', [
    'start: missing', 'id: reality', 'id: core', 'id: ../bad', 'version: 1.2', 'name: 2020-01-01',
    'name: !!python/object/apply:os.system [invalid]', 'name: x\nname: y', 'name: ' + 'x' * 161,
    '  loop: {a: kitchen, b: kitchen, door: closed}', 'clothing: []', 'clothing: " "',
    'clothing: [{type: wardrobe.Unknown}]', 'clothing: [{type: wardrobe.ButtonShirt, side: left}]',
    'clothing: [{type: wardrobe.ButtonShirt}, {type: wardrobe.Hoodie}]',
    'clothing: [{type: wardrobe.Sneakers, min_mm: 100}]',
    'clothing: [{type: wardrobe.Sneakers, max_mm: 100, min_mm: 101}]',
    'clothing: [{type: wardrobe.Sneakers, garment_mm: {length: 100}}]',
    'items: {x: {name: test, anchor: missing}}', 'items: {x: {name: test, scene: missing}}',
    'items: {x: {name: test, carried: 1}}', 'items: {x: {name: test, material: {kind: x, portions: -1}}}',
    'items: {x: {name: test, lifecycle: {policy: scoped, scope: kitchen}}}',
    'items: {x: {name: test, modeling: {domains: {footwear: invalid}}}}', 'modeling: {execute: true}',
])
def test_invalid_drafts(extra):
    with pytest.raises(ValueError):
        tool.preview(EXAMPLE + extra)


def test_unsafe_sources_and_dependency_tampering(tmp_path):
    raw = (tool.CONTENT / 'kitchen/story.yaml').read_text(encoding='utf-8')
    for old, new in [('400', '601'), ('capacity_ml: 600,', ''), ('template: brewer', 'template: lamp'),
                     ('template: brewer', 'template: missing'), ('details: {brewer:', 'details: {other:')]:
        with pytest.raises(ValueError):
            tool.preview(raw.replace(old, new))
    with pytest.raises(ValueError):
        tool.preview(raw, slots=['grounds'])
    with pytest.raises(ValueError):
        tool.preview(raw + '#' * (256 * 1024))
    for key in ('narrative', 'reality', 'building'):
        path = tmp_path / key / 'package.yaml'
        path.parent.mkdir()
        text = (tool.CONTENT / key / 'package.yaml').read_text(encoding='utf-8')
        path.write_text(text.replace('match_source', 'arbitrary_validator'), encoding='utf-8')
    with pytest.raises(ValueError, match='reality'):
        tool.preview(raw, root=tmp_path)


def test_draft_text_is_data_and_bootstrap_is_author_only():
    text = "x'), get(actor, Secret.body)"
    result = tool.preview(EXAMPLE + f'clothing: "{text}"')
    assert text not in str(result['opening']['blueprint'])
    world = World(tool.open_preview(result['opening']))
    assert world.query('std.clothing.Description', actor=ref('player'))[0]['description'] == text
    with pytest.raises(MeanwhileError) as denied:
        world.apply('opening.InitCarrier', entity=ref('scene:living_room'), v_scene=ref('scene:kitchen'))
    assert denied.value.code == ErrorCode.UNAUTHORIZED


def example_world(tmp_path, *names):
    packages = {}
    for name in names:
        script = tool.ROOT / 'examples' / (name + '.py')
        output = subprocess.run([sys.executable, '-B', script], cwd=tmp_path, text=True,
                                capture_output=True, check=True).stdout
        package = parse_manifest(output)
        assert [r['type'] for r in package['resources']] == ['core.Blueprint']
        packages[package['id']] = package
    assert compile_packages(packages).startswith('meanwhile_v2:')
    runtime = NativeEngine(meanwhile_v2, msgpack)
    docs = [package['resources'][0]['data'] for package in packages.values()]
    runtime.open('preview', 'memory:', StoreOptions(docs=docs, initial_nodes={'world': ['a', 'b']}))
    return World(runtime, ['read', 'write', 'author', 'system_sync'])


def test_rest_example(tmp_path):
    world = example_world(tmp_path, 'rest')
    for key, posture in [('a', 'lying'), ('b', 'standing')]:
        actor = ref(key)
        world.apply('demo.Init', actor=actor, posture=posture, stamina=60, capacity=100)
        with pytest.raises(MeanwhileError):
            world.apply('demo.Elapse', actor=actor, minutes=-1)
        world.apply('demo.Elapse', actor=actor, minutes=5)
        assert world.query('demo.Status', actor=actor) == [{'stamina': 70 if key == 'a' else 60}]
    world.apply('demo.Elapse', actor=ref('a'), minutes=20)
    assert world.query('demo.Status', actor=ref('a')) == [{'stamina': 100}]


def test_magic_examples(tmp_path):
    world = example_world(tmp_path, 'magic_types', 'magic_views')
    for invalid in [-1, 121]:
        with pytest.raises(MeanwhileError):
            world.apply('magic.InitCaster', caster=ref('a'), mana=invalid)
    world.apply('magic.InitCaster', caster=ref('a'), mana=80)
    assert world.query('magic_ui.CasterStatus', caster=ref('a')) == [
        dict(mana=80, capacity=120, filled='◆', empty='◇')]
    assert world.query('magic_ui.CasterStatus', caster=ref('b')) == []
    assert world.query('magic_ui.Incantation', text='微光') == [dict(style='italic', text='微光')]
    # Queries hide the existence of entities outside the grant.
    world.token.scope_grants.clear()
    for key in ['a', 'missing']:
        with pytest.raises(MeanwhileError) as denied:
            world.query('magic_ui.CasterStatus', caster=ref(key))
        assert denied.value.code == ErrorCode.NOT_FOUND
