"""Exercise native settlement on private snapshots, independently of the task envelope."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from native_db import temporary
import scenes
from simulation import SimulationPipeline
import state
import timeline
from type_system.registry import Package, TypeRegistry
from type_system.sdk import Module


def fixture():
    root = state.initial('春节')
    module = Module('reality', '1.0.0')
    kind = module.property('kind', 'core.Text', '品类')
    module.component('Device', kind=kind)
    module.component('Reservoir', water_ml=module.property('water', 'std.Count', '水量'),
                     capacity_ml=module.property('capacity', 'std.Count', '容量'))
    module.component('Material', kind=kind, portions=module.property('count', 'std.Count', '份数'))
    TypeRegistry(root['definitions']).install([Package.model_validate(module.compile())])
    root['resources']['building'] = {
        'enabled': True, 'policies': {'bedroom': 'forbidden', 'living_room': 'listed'},
        'catalog': {'living_room': ['umbrella']}, 'groups': {}, 'used': [],
        'templates': {'maker': {'kind': 'device', 'name': '机器'}, 'umbrella': {'kind': 'ordinary', 'name': '伞'}},
        'recipes': {'mix': {'water_ml': 200, 'portions': 1, 'ingredient': '粉', 'product': '饮品'}},
        'sources': {'bedroom.machine': {'template': 'maker', 'name': '小机器', 'water_ml': 400, 'capacity_ml': 600}}}
    root['scenes']['bedroom']['details']['machine'] = '一台小机器'
    root['items']['powder'] = {'name': '粉', 'location': {'scene': 'bedroom', 'relation': 'at'}}
    root['components']['item:powder'] = {'reality.Material': {'kind': '粉', 'portions': 2}}
    return state.normalize(root)


def action(kind, who='tursom', **params):
    return {'type': kind, 'roles': {'actor': 'character:' + who}, 'params': params}


def item_action(kind, item='maker', **params):
    op = action(kind, **params)
    op['roles']['item'] = 'item:' + item
    return op


def process(product='cup', who='tursom'):
    op = action('building.Process', who, recipe='mix', product=product)
    op['roles'].update(device='item:maker', ingredient='item:powder')
    return op


PROMOTE = action('building.Materialize', item='maker', detail='machine')
PICK = item_action('inventory.PickUp')
MOVE = action('spatial.Move', route=['living_room'])
DROP = item_action('inventory.Drop')
DRAIN = {'type': 'building.Drain', 'roles': {'actor': 'character:tursom', 'device': 'item:maker'}}


def play(root, *ops, **fields):
    return state.advance(root, {'input': '尝试', 'narration': '结果。', 'minutes': 0,
                                'actions': [dict(op, id=f'a{i}') for i, op in enumerate(ops)], **fields})


def balances(data):
    parts = data['components']
    return parts['item:maker']['reality.Reservoir']['water_ml'], parts['item:powder']['reality.Material']['portions']


class BuildingActions(unittest.TestCase):
    def setUp(self):
        self.root = fixture()

    def reject(self, root, *actions, **fields):
        before = deepcopy(root)
        with self.subTest(actions=actions, fields=fields), self.assertRaises(ValueError):
            play(root, *actions, **fields)
        self.assertEqual(before, root)

    def test_create_process_pick_drain_and_retry(self):
        draft = (PROMOTE, process(), item_action('inventory.PickUp', 'cup'))
        before = deepcopy(self.root)
        brewed = play(self.root, *draft)
        self.assertEqual(self.root, before)
        self.assertEqual(play(self.root, *draft), brewed)
        self.assertEqual(balances(brewed), (200, 1))
        self.assertNotIn('machine', brewed['scenes']['bedroom']['details'])
        self.assertFalse(brewed['resources']['building']['sources'])
        self.assertEqual(scenes.owners(brewed)['cup'], 'tursom')
        created, processed, pickup = brewed['turn']['outcomes']
        self.assertEqual(created['effects'][-1]['components']['reality.Reservoir']['water_ml'], 400)
        self.assertEqual(created['generations']['item'], processed['generations']['device'])
        self.assertEqual(processed['roles']['product'], 'item:cup')
        self.assertEqual(processed['generations']['product'], pickup['generations']['item'])
        self.assertEqual(processed['captured']['water_ml'], 200)
        self.assertEqual(processed['captured']['portions'], 1)
        drained = play(brewed, DRAIN, process('second'))
        self.assertEqual(balances(drained), (0, 1))
        drain, retry = drained['turn']['outcomes']
        self.assertEqual(drain['captured']['discarded_ml'], 200)
        self.assertEqual(retry['captured']['reason'], 'insufficient_water')
        self.assertFalse(retry['effects'])
        self.assertNotIn('second', drained['items'])
        self.assertNotIn('item:second', drained['generations'])
        self.reject(drained, process('second'), item_action('inventory.PickUp', 'second'))

    def test_order_reincarnation_carry_and_late_rollback(self):
        self.root['generations']['item:maker'] = 2  # tombstone, not an existing item
        for ops in [(PICK, PROMOTE), (process(), PROMOTE), (PROMOTE, PROMOTE),
                    (PROMOTE, dict(PICK, expected_generations={'item': 2})),
                    (PROMOTE, PICK, action('spatial.Move', route=['kitchen'])),
                    (PROMOTE, process(), action('spatial.Move', route=['kitchen']))]:
            self.reject(self.root, *ops)
        moved = play(self.root, PROMOTE, dict(PICK, expected_generations={'item': 3}), MOVE, DROP)
        self.assertEqual(scenes.item_rooms(moved)['maker'], 'living_room')
        self.assertEqual(moved['generations']['item:maker'], 3)
        self.assertEqual(balances(moved), (400, 2))
        self.reject(moved, process())
        self.reject(moved, dict(DRAIN, roles={'actor': 'character:anna', 'device': 'item:maker'}))

    def test_contention_and_blocked_allocation(self):
        self.root['components']['item:powder']['reality.Material']['portions'] = 1
        for first, second in [('anna', 'tursom'), ('tursom', 'anna')]:
            after = play(self.root, PROMOTE, process('first', first), process('second', second))
            success, blocked = after['turn']['outcomes'][1:]
            self.assertEqual(success['roles']['actor'], 'character:' + first)
            self.assertEqual(blocked['captured']['status'], 'blocked')
            self.assertEqual(blocked['captured']['reason'], 'insufficient_ingredient')
            self.assertNotIn('product', blocked['roles'])
            self.assertEqual(balances(after), (200, 0))
            self.assertEqual(after['items'].keys() - self.root['items'].keys(), {'first', 'maker'})
        self.root['components']['item:powder']['reality.Material']['portions'] = 0
        after = play(self.root, PROMOTE, process())
        self.assertEqual(balances(after), (400, 0))
        self.assertNotIn('cup', after['items'])
        self.reject(self.root, PROMOTE, process(), process())

    def test_interrupted_endpoint_skips_allocations_and_dependencies(self):
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, self.root)

        def interrupt(window):
            window.end = 0
            window.reason = '中断'

        draft = {'input': '使用', 'narration': '结果', 'minutes': 5,
                 'actions': [dict(PROMOTE, id='promote'), dict(process(), id='make'), dict(process(), id='again')]}
        with patch('simulation._Window.run', interrupt):
            report = SimulationPipeline().execute_turn('main', None, db, turn=draft, dry_run=True)
        self.assertEqual(report['status'], 'interrupted')
        actual = state.advance(self.root, report['preview'])
        self.assertEqual(actual['turn']['outcomes'], [])
        for field in ('items', 'components', 'generations'):
            self.assertEqual(actual[field], self.root[field])
        self.assertEqual(actual['resources']['building'], self.root['resources']['building'])
        self.assertIn('machine', actual['scenes']['bedroom']['details'])

    def test_invalid_inputs_and_access(self):
        for bad in [action('building.Materialize', item='item:maker', detail='machine'),
                    action('building.Materialize', item='powder', detail='machine'),
                    action('building.Materialize', item='maker', detail='machine', water_ml=999),
                    action('building.Materialize', item='maker', detail='machine', template='maker'),
                    action('building.Materialize', item='maker', detail='unknown'),
                    dict(PROMOTE, roles={'actor': 'character:anna', 'item': 'item:powder'})]:
            self.reject(self.root, bad)
        for bad in [dict(process(), roles=DRAIN['roles']), process('maker'), process('item:cup'),
                    dict(process(), params={'recipe': 'unknown', 'product': 'cup'}),
                    dict(DRAIN, params={'water_ml': 1})]:
            self.reject(self.root, PROMOTE, bad)
        self.reject(self.root, MOVE, PROMOTE)
        self.reject(self.root, PROMOTE, PICK, process(who='anna'))
        self.reject(self.root, PROMOTE, item_action('inventory.PickUp', 'powder'), process(who='anna'))
        self.root['components']['item:powder']['reality.Material']['kind'] = '别的'
        self.reject(self.root, PROMOTE, process())
        for amount in (-1, True, 601, 3.5):
            self.root['resources']['building']['sources']['bedroom.machine']['water_ml'] = amount
            self.reject(self.root, PROMOTE)

    def test_no_manual_creation_overrides_or_ledger_bypass(self):
        self.reject(self.root, changes={'items': {'cup': {'name': '饮品'}}})
        self.reject(self.root, changes={'scenes': {'bedroom': {'details': {'machine': None}}}})
        self.reject(self.root, PROMOTE, changes={'items': {'maker': {'temperature': 20}}})
        self.reject(self.root, PROMOTE, changes={'characters': {'anna': {'inventory': ['polar_bear_doll', 'maker']}}})
        self.reject(self.root, PROMOTE, process(), changes={'items': {'cup': {'name': '饮品'}}})
        made = play(self.root, PROMOTE, changes={'scenes': {'bedroom': {'details': {'light': '光'}}}})
        self.assertEqual(made['scenes']['bedroom']['details'], {'light': '光'})
        for owner, edits in [('item:maker', {'reality.Reservoir': {'water_ml': 400}}),
                             ('item:maker', {'reality.Device': None}),
                             ('item:powder', {'reality.Material': {'portions': {'increase': 1}}}),
                             ('item:polar_bear_doll', {'reality.Material': {'kind': '粉', 'portions': 1}})]:
            self.reject(made, components={owner: edits})
        self.reject(made, changes={'items': {'maker': {'lifecycle': {'policy': 'temporary', 'minutes': 1}}}})
        self.reject(made, changes={'characters': {'tursom': {'inventory': ['maker']}}})
        made['rewrites']['transforms']['test.Fill'] = {
            'roles': {'target': 'core.Item'}, 'record': {'type': 'test.Filled'},
            'effects': [{'write': {'owner': 'target', 'component': 'reality.Reservoir', 'field': 'water_ml',
                                   'op': 'set', 'value': 500}}]}
        self.reject(made, {'type': 'test.Fill', 'roles': {'target': 'item:maker'}})

    def test_listed_and_commonsense(self):
        create = action('building.Materialize', template='umbrella', item='parasol')
        self.reject(self.root, create)
        self.reject(self.root, MOVE, action('building.Materialize', template='maker', item='machine'))
        used = play(self.root, MOVE, create, item_action('inventory.PickUp', 'parasol'),
                    action('spatial.Move', route=['bedroom']))
        self.assertEqual(used['resources']['building']['used'], ['living_room.umbrella'])
        self.reject(used, MOVE, action('building.Materialize', template='umbrella', item='another'))
        self.root['resources']['building']['policies']['bedroom'] = 'commonsense'
        self.assertEqual(play(self.root, create)['items']['parasol']['name'], '伞')
        self.reject(self.root, action('building.Materialize', template='unknown', item='x'))
        self.reject(self.root, action('building.Materialize', template='maker', item='x'))
        del self.root['resources']['building']
        self.reject(self.root, PROMOTE)
        self.assertIn('x', play(self.root, changes={'items': {'x': {'name': '伞'}}})['items'])

    def test_indirect_ownership_and_automatic_stock_guards(self):
        self.root['items']['bag'] = {'name': '包', 'location': {'relation': 'at', 'scene': 'bedroom'}}
        root = state.normalize(self.root)
        packed = item_action('inventory.Drop', location={'target': 'bag', 'relation': 'inside'})
        self.reject(root, PROMOTE, PICK, packed, changes={'characters': {'anna': {
            'inventory': ['polar_bear_doll', 'bag']}}})
        moved = play(root, PROMOTE, PICK, packed, item_action('inventory.PickUp', 'bag'), MOVE)
        self.assertEqual(scenes.item_rooms(moved)['maker'], 'living_room')
        self.assertEqual(balances(moved), (400, 2))
        root['items']['powder']['lifecycle'] = {'policy': 'temporary', 'minutes': 1}
        self.reject(state.normalize(root), minutes=1)

    def test_ordinary_lifetime(self):
        config = self.root['resources']['building']
        config['policies']['bedroom'] = 'commonsense'
        config['templates']['ordinary'] = {'kind': 'ordinary', 'name': '普通物品'}
        make = action('building.Materialize', item='mat', template='ordinary', name='隔热垫', lifecycle={
            'policy': 'idle', 'turns': 1, 'action': 'demote',
            'detail': {'scene': 'bedroom', 'key': 'mat', 'text': '一块隔热垫'}})
        start = play(self.root, make)
        self.assertEqual(start['items']['mat']['name'], '隔热垫')
        end = play(start)
        self.assertNotIn('mat', end['items'])
        self.assertEqual(end['scenes']['bedroom']['details']['mat'], '一块隔热垫')
        make['params']['lifecycle']['detail']['scene'] = 'living_room'
        self.reject(self.root, make)

    def test_group_revision_and_plain_detail(self):
        self.root['resources']['building']['groups']['bedroom.set'] = {
            'name': '勺', 'text': '一组勺', 'count': 3, 'revision': 7}
        self.root['scenes']['bedroom']['details'].update(set='一组勺（剩余3件）', mat='杯垫')
        take = action('building.Materialize', item='spoon', detail='set', revision=7)
        after = play(self.root, take, action('building.Materialize', item='pad', detail='mat'),
                     item_action('inventory.PickUp', 'pad'))
        self.assertEqual(after['items']['spoon']['name'], '勺')
        self.assertEqual(after['items']['pad']['name'], '杯垫')
        self.assertEqual(after['resources']['building']['groups']['bedroom.set']['count'], 2)
        self.reject(after, action('building.Materialize', item='again', detail='set', revision=7))
        self.reject(after, action('building.Materialize', item='again', detail='set'))
