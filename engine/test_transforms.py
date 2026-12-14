"""Executable droplet example; all fixtures are in memory, with no saved-world dependency."""

from copy import deepcopy
import json
import unittest

import composition
import transforms
from action_contract import Outcome, Rewrites
from transform_ledger import MAX, _up_to
from type_modules import builtin_definitions, install_graph
from type_system.registry import Package, TypeRegistry
from type_system.sdk import Module
from worldgraph import Edge, GraphData, WorldGraph


def stock(kind, owner, amount, batch='node:lot_a'):
    return Edge(type='care.' + kind, source=owner, target=batch, properties={'amount': amount}).model_dump()


def example():
    module = Module('care', '1.0.0')
    unit = module.define('DropEquivalent', 'core.Integer', min=1, operations=[])
    amount = module.property('amount', unit, '存量')
    strain = module.property('strain', 'std.Percentage', '疲劳')
    module.component('Meter', level=strain)
    eye = module.node('Eye', role='part', strain=strain)
    module.archetype('Person', slots={'left_eye': {'label': '左眼', 'accepts': [eye]}})
    sink = module.node('Sink')
    batch = module.node('Batch')
    for name, source in [('BottleStock', 'core.Item'), ('EyeStock', eye), ('Loss', sink)]:
        module.edge(name, source, batch, properties={'amount': amount})
    module.edge('Link', eye, batch, properties={'level': strain}, unique=False)
    definitions = TypeRegistry(builtin_definitions(stdlib=['inventory'])).install([Package.model_validate(module.compile())])
    graph = GraphData(nodes={
        'eye_a': {'type': eye, 'properties': {'strain': 30}}, 'lost': {'type': sink},
        'lot_a': {'type': batch}, 'lot_b': {'type': batch},
    }, edges={
        'mount': {'type': 'composition.HasPart', 'source': 'character:anna', 'target': 'node:eye_a',
                  'properties': {'slot': 'left_eye'}},
        'initial': stock('BottleStock', 'item:bottle', 100000),
    }).model_dump()
    book = {'quantity': unit, 'relations': ['care.BottleStock', 'care.EyeStock', 'care.Loss'],
            'accounts': {'item:bottle': {}, 'node:eye_a': {'capacity': 2500}, 'node:lost': {}}}
    apply = {
        'roles': {'actor': 'core.Character', 'bottle': 'core.Item', 'eye': eye, 'batch': batch},
        'params': {'drops': 'std.Positive'},
        'require': [
            {'edge': {'type': 'core.Carries', 'source': 'actor', 'target': 'bottle'}},
            {'edge': {'type': 'composition.HasPart', 'source': 'actor', 'target': 'eye', 'bind': 'mount'}},
            {'edge': {'type': 'care.BottleStock', 'source': 'bottle', 'target': 'batch', 'bind': 'stock'}},
        ],
        'effects': [{'transfer': {'ledger': 'care.Drops', 'from': 'bottle', 'to': 'eye', 'asset': 'batch',
                                  'ticks': {'mul': [{'param': 'drops'}, 1000]}, 'policy': 'exact'}}],
        'record': {'type': 'care.DropsApplied', 'capture': ['mount.slot']},
    }
    drain = {
        'roles': {'eye': eye, 'lost': sink, 'batch': batch},
        'effects': [{'transfer': {'relation': 'care.EyeStock', 'property': 'amount', 'from': 'eye',
                                  'to': 'lost', 'asset': 'batch', 'ticks': 500}}],
        'record': {'type': 'care.Drained'},
    }
    rewrites = Rewrites(ledgers={'care.Drops': book}, transforms={'care.ApplyDrops': apply, 'care.Drain': drain},
                        scheduled=['care.Drain']).model_dump()
    state = dict(definitions=definitions, graph=graph, components={}, timers={}, rewrites=rewrites,
                 characters={'anna': {'inventory': ['bottle'], 'archetype': 'care.Person'}},
                 items={'bottle': {'location': None}}, scenes={}, relationships={}, passages={})
    install_graph(state)
    return state


APPLY = {'id': 'apply_01', 'type': 'care.ApplyDrops', 'params': {'drops': 2},
         'roles': {'actor': 'character:anna', 'bottle': 'item:bottle', 'eye': 'node:eye_a', 'batch': 'node:lot_a'}}
DRAIN = {'id': 'loss_01', 'type': 'care.Drain', 'params': {},
         'roles': {'eye': 'node:eye_a', 'lost': 'node:lost', 'batch': 'node:lot_a'}}


class BalanceTest(unittest.TestCase):
    def test_partial_is_largest_legal_transfer(self):
        for low in range(1, 6):
            cells = [0, *range(low, 7)]
            for left in cells:
                for right in cells:
                    for requested in range(1, 9):
                        for room in range(8):
                            legal = [n for n in range(min(requested, room) + 1)
                                     if left - n in cells and right + n in cells]
                            actual = _up_to(left, right, requested, room, {'min': low, 'max': 6})
                            self.assertEqual(actual, max(legal), (low, left, right, requested, room))

    def test_transfer(self):
        move = transforms.transfer_balance
        self.assertEqual(move(80, 15, 20, capacity=35), (60, 35))
        self.assertEqual(move(None, 0, MAX), (None, MAX))
        self.assertEqual(move(MAX, None, MAX), (0, None))
        for args in [(None, None, 1), (1, 1, 2), (1, MAX, 1), (MAX + 1, 0, 1), (1, -1, 1),
                     (0.0, 0, 1), (True, 0, 1), (1, False, 1), (1, 0, True), (1, 0, 0), (1, 0, -1), (1, 0, 1.0)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                move(*args)
        for cap in [True, 1.0, 0, -1, MAX + 1]:
            with self.subTest(capacity=cap), self.assertRaises(ValueError):
                move(1, 0, 1, capacity=cap)


class TransformTest(unittest.TestCase):
    def setUp(self):
        self.state = example()
        self.graph = self.state['graph']
        self.library = self.state['rewrites']
        self.book = self.library['ledgers']['care.Drops']
        self.plan = self.library['transforms']['care.ApplyDrops']
        self.move = self.plan['effects'][0]['transfer']

    def reject(self, action=APPLY):
        before = deepcopy(self.state)
        with self.assertRaises(ValueError):
            transforms.execute(self.state, action)
        self.assertEqual(before, self.state)

    def test_eye(self):
        before = deepcopy(self.state)
        transforms.validate(self.state)
        composition.validate(self.state)
        self.assertEqual(self.state, before)
        result = transforms.execute(self.state, APPLY)
        self.assertEqual(result['type'], 'care.DropsApplied')
        self.assertEqual(result['captured'], {'mount.slot': 'left_eye'})
        self.assertEqual(result['effects'][0]['after'], {'from': 98000, 'to': 2000})
        receipt = Outcome(at=1170, id=APPLY['id'], roles=APPLY['roles'], params=APPLY['params'], **result)
        self.assertEqual(receipt.effects[0]['quantity'], 'care.DropEquivalent')
        self.assertEqual(transforms.execute(before, APPLY), result)
        self.assertEqual(self.state, before)
        transforms.execute(self.state, DRAIN)
        transforms.validate(self.state)
        GraphData.model_validate(self.graph)
        WorldGraph._from_validated(self.state)
        amounts = {e['source']: e['properties']['amount'] for e in self.graph['edges'].values()
                   if 'amount' in e['properties']}
        self.assertEqual(amounts, {'item:bottle': 98000, 'node:eye_a': 1500, 'node:lost': 500})
        self.assertEqual(self.graph['nodes']['eye_a']['properties']['strain'], 30)
        self.assertEqual(result['effects'][0]['ticks'], 2000)
        self.graph['edges']['mount']['properties']['slot'] = 'right_eye'
        self.assertEqual(result['captured']['mount.slot'], 'left_eye')

    def test_zero_is_absence_only_for_open_accounts(self):
        self.reject(DRAIN)
        del self.book['accounts']['node:eye_a']
        transforms.validate(self.state)
        self.reject()
        self.book['accounts']['node:eye_a'] = {}
        self.graph['edges']['initial']['properties']['amount'] = 2000
        transforms.execute(self.state, APPLY)
        self.assertNotIn('initial', self.graph['edges'])
        self.reject()
        del self.book['accounts']['node:eye_a']
        with self.assertRaises(ValueError):
            transforms.validate(self.state)

    def test_parameters_and_roles(self):
        for bad in [True, 2.0, -1, 0, '2', MAX, {'mul': [1, 2]}]:
            with self.subTest(drops=bad):
                self.reject({**APPLY, 'params': {'drops': bad}})
        for patch in [{'params': {}}, {'params': {'drops': 1, 'extra': 1}}, {'roles': {}}, {'effects': []},
                      {'type': 'care.DropsApplied'}, {'roles': {**APPLY['roles'], 'other': 'node:lost'}},
                      {'roles': {**APPLY['roles'], 'eye': 'node:lot_a'}}, {'roles': {**APPLY['roles'], 'batch': 'node:lot_b'}}]:
            with self.subTest(patch=patch):
                self.reject({**APPLY, **patch})

    def test_preconditions_must_be_enabled_and_unique(self):
        self.state['characters']['anna']['inventory'].clear()
        self.reject()
        self.state['characters']['anna']['inventory'].append('bottle')
        mount = self.graph['edges']['mount']
        mount['enabled'] = False
        self.reject()
        mount['enabled'] = True
        self.graph['edges']['duplicate'] = deepcopy(mount)
        self.reject()

    def test_capacity_counts_other_batches_and_shortfall_rolls_back(self):
        self.plan['effects'].insert(0, {'write': {'owner': 'eye', 'field': 'strain', 'op': 'decrease', 'value': 5}})
        self.graph['edges']['other'] = stock('EyeStock', 'node:eye_a', 501, 'node:lot_b')
        self.reject()
        self.graph['edges']['other']['properties']['amount'] = 500
        self.graph['edges']['initial']['properties']['amount'] = 1999
        self.reject()
        self.graph['edges']['initial']['properties']['amount'] = 2000
        transforms.execute(self.state, APPLY)
        self.assertEqual(self.graph['nodes']['eye_a']['properties']['strain'], 25)

    def test_writes_bind_slots_and_read_one_prestate(self):
        for key, level in [('a', 9), ('b', 10)]:
            self.graph['edges'][key] = Edge(type='care.Link', source='node:eye_a', target='node:lot_a',
                                            properties={'level': level}).model_dump()
        link = {'type': 'care.Link', 'source': 'eye', 'target': 'batch', 'bind': 'link'}
        self.plan['require'].append({'edge': link})
        self.plan['record']['capture'].append('link.level')
        self.plan['effects'] += [
            {'write': {'owner': 'link', 'field': 'level', 'op': 'increase', 'value': {'param': 'drops'}}},
            {'write': {'owner': 'bottle', 'component': 'care.Meter', 'field': 'level', 'op': 'set', 'value': 3}},
        ]
        self.reject()
        link['properties'] = {'level': 10}
        self.reject()
        self.state['components']['item:bottle'] = {'care.Meter': {'level': 8}}
        result = transforms.execute(self.state, APPLY)
        self.assertEqual(result['captured']['link.level'], 10)
        self.assertEqual(self.graph['edges']['b']['properties']['level'], 12)
        self.assertEqual(result['effects'][-1]['field'], 'care.Meter.level')
        self.assertEqual(self.state['components']['item:bottle']['care.Meter']['level'], 3)

    def test_alias_conflicts_and_self_transfer(self):
        self.plan['roles']['alias'] = 'core.Item'
        action = {**APPLY, 'roles': {**APPLY['roles'], 'alias': 'item:bottle'}}
        self.move['to'] = 'alias'
        self.reject(action)
        self.move['to'] = 'eye'
        self.plan['effects'].append({'transfer': {**self.move, 'from': 'alias'}})
        self.reject(action)
        self.state['components']['item:bottle'] = {'care.Meter': {'level': 8}}
        self.plan['effects'] = [{'write': {'owner': role, 'component': 'care.Meter', 'field': 'level',
                                           'op': 'set', 'value': 5}} for role in ('bottle', 'alias')]
        self.reject(action)

    def test_shared_capacity_is_checked_on_merged_writes(self):
        self.graph['edges']['other'] = stock('BottleStock', 'item:bottle', 501, 'node:lot_b')
        self.plan['roles']['second'] = 'care.Batch'
        self.plan['effects'].append({'transfer': {**self.move, 'asset': 'second', 'ticks': 501}})
        action = {**APPLY, 'roles': {**APPLY['roles'], 'second': 'node:lot_b'}}
        self.reject(action)
        self.plan['effects'][1]['transfer']['ticks'] = 500
        transforms.execute(self.state, action)
        self.assertEqual(self.graph['edges']['other']['properties']['amount'], 1)
        self.assertEqual(self.graph['edges']['initial']['properties']['amount'], 98000)

    def test_up_to_source_and_zero_policy(self):
        move = self.library['transforms']['care.Drain']['effects'][0]['transfer']
        move.update(policy='up_to')
        self.reject(DRAIN)
        move.update(on_zero='record')
        edges = self.graph['edges']
        before = deepcopy(self.state)
        effect, = transforms.execute(self.state, DRAIN)['effects']
        self.assertEqual(effect['before'], effect['after'])
        self.assertEqual((effect['requested_ticks'], effect['ticks'], effect['partial'], effect['on_zero']),
                         (500, 0, True, 'record'))
        self.assertIs(self.graph['edges'], edges)
        self.assertEqual(self.state, before)
        edges['residue'] = stock('EyeStock', 'node:eye_a', 17)
        effect, = transforms.execute(self.state, DRAIN)['effects']
        self.assertEqual(effect['after'], {'from': 0, 'to': 17})
        self.assertNotIn('residue', self.graph['edges'])
        del self.book['accounts']['node:eye_a']
        self.reject(DRAIN)

    def test_partial_shared_capacity_and_exact_priority(self):
        self.graph['edges']['other'] = stock('BottleStock', 'item:bottle', 1000, 'node:lot_b')
        self.plan['roles']['second'] = 'care.Batch'
        self.move['policy'] = 'up_to'
        second = {**self.move, 'asset': 'second', 'ticks': 900}
        self.plan['effects'].append({'transfer': second})
        action = {**APPLY, 'roles': {**APPLY['roles'], 'second': 'node:lot_b'}}
        result = transforms.execute(deepcopy(self.state), action)['effects']
        self.assertEqual([(r['ticks'], r['partial']) for r in result], [(2000, False), (500, True)])
        second['policy'] = 'exact'
        first, last = transforms.execute(self.state, action)['effects']
        self.assertEqual((first['ticks'], last['ticks']), (1600, 900))
        self.assertNotIn('partial', last)
        self.assertEqual(self.graph['edges']['other']['properties']['amount'], 100)
        self.assertEqual(self.graph['edges']['initial']['properties']['amount'], 98400)

    def test_partial_does_not_bypass_conflicts_or_permissions(self):
        self.book['accounts']['node:eye_a']['capacity'] = 0
        self.move.update(policy='up_to', on_zero='record')
        self.plan['effects'].append(deepcopy(self.plan['effects'][0]))
        self.reject()
        self.plan['effects'][-1] = {'write': {'owner': 'stock', 'field': 'amount', 'op': 'set', 'value': 5}}
        self.reject()
        self.plan['effects'].pop()
        self.state['characters']['anna']['inventory'].clear()
        self.reject()

    def test_partial_only_uses_capacity_released_so_far(self):
        self.graph['edges']['other'] = stock('EyeStock', 'node:eye_a', 2500, 'node:lot_b')
        self.plan['roles'].update(second='care.Batch', lost='care.Sink')
        self.move.update(policy='up_to', on_zero='record')
        self.plan['effects'].append({'transfer': {**self.move, 'from': 'eye', 'to': 'lost',
                                                   'asset': 'second', 'ticks': 400}})
        action = {**APPLY, 'roles': {**APPLY['roles'], 'second': 'node:lot_b', 'lost': 'node:lost'}}
        result = transforms.execute(deepcopy(self.state), action)['effects']
        self.assertEqual([r['ticks'] for r in result], [0, 400])
        self.plan['effects'].reverse()
        result = transforms.execute(self.state, action)['effects']
        self.assertEqual([r['ticks'] for r in result], [400, 400])

    def test_partial_type_limits_and_rollback(self):
        self.state['definitions']['types']['care.DropEquivalent'].update(min=5, max=20)
        self.graph['edges']['initial']['properties']['amount'] = 15
        self.move['ticks'] = 13
        self.reject()  # exact would leave 2
        self.move['policy'] = 'up_to'
        effect, = transforms.execute(self.state, APPLY)['effects']
        self.assertEqual(effect['after'], {'from': 5, 'to': 10})
        effect, = transforms.execute(self.state, APPLY)['effects']
        self.assertEqual(effect['after'], {'from': 0, 'to': 15})
        self.graph['edges']['more'] = stock('BottleStock', 'item:bottle', 20)
        effect, = transforms.execute(self.state, APPLY)['effects']
        self.assertEqual(effect['after'], {'from': 15, 'to': 20})
        self.plan['effects'].insert(0, {'write': {'owner': 'eye', 'field': 'strain', 'op': 'set', 'value': 5}})
        self.reject()

    def test_partial_implicit_account_limit_counts_other_batches(self):
        self.book['accounts']['node:eye_a'] = {}
        self.graph['edges']['other'] = stock('EyeStock', 'node:eye_a', MAX - 3, 'node:lot_b')
        self.move.update(policy='up_to')
        effect, = transforms.execute(self.state, APPLY)['effects']
        self.assertEqual(effect['after'], {'from': 99997, 'to': 3})
        self.reject()

    def test_never_replace_unrelated_edge(self):
        preview = deepcopy(self.state)
        transforms.execute(preview, APPLY)
        key, = preview['graph']['edges'].keys() - self.graph['edges'].keys()
        self.graph['edges'][key] = Edge(type='care.Link', source='node:eye_a', target='node:lot_a',
                                       properties={'level': 8}).model_dump()
        self.reject()

    def test_readonly_and_bounds(self):
        self.plan['effects'].append({'write': {'owner': 'eye', 'field': 'strain', 'op': 'decrease', 'value': 31}})
        self.reject()
        self.plan['effects'][-1]['write'].update(op='set', value=2)
        self.graph['node_types']['care.Eye']['fields']['strain']['type'] = 'care.DropEquivalent'
        with self.assertRaises(ValueError):
            transforms.validate(self.state)
        self.reject()

    def test_resources_do_not_share_receipt_values(self):
        self.state['definitions']['properties']['care.strain']['type'] = 'std.Resource'
        level = {'current': 10, 'capacity': 20}
        self.state['components']['item:bottle'] = {'care.Meter': {'level': level}}
        self.plan['effects'].append({'write': {'owner': 'bottle', 'component': 'care.Meter', 'field': 'level',
                                               'op': 'decrease', 'value': 1}})
        result = transforms.execute(self.state, APPLY)
        self.state['components']['item:bottle']['care.Meter']['level']['current'] = 0
        self.assertEqual(result['effects'][-1]['after']['current'], 9)

    def test_ledger_links_and_coverage(self):
        for patch in [{'quantity': 'core.Integer'}, {'quantity': 'core.Text'}, {'accounts': {}},
                      {'accounts': {'node:lost': {'capacity': True}}}, {'accounts': {'node:missing': {}}},
                      {'relations': ['care.BottleStock'] * 2}, {'relations': ['core.Carries']}, {'property': 'total'}]:
            data = deepcopy(self.state)
            data['rewrites']['ledgers']['care.Drops'].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                transforms.validate(data)
        for patch in [{'unique': False}, {'target': 'care.Eye'}, {'source': 'core.Item'}]:
            data = deepcopy(self.state)
            data['graph']['edge_types']['care.Loss'].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                transforms.validate(data)
        self.library['ledgers']['care.Duplicate'] = deepcopy(self.book)
        with self.assertRaises(ValueError):
            transforms.validate(self.state)

    def test_invalid_library(self):
        for patch in [{'ticks': True}, {'ticks': 0}, {'ticks': 1.0}, {'ticks': {'mul': [2, MAX]}},
                      {'ticks': {'param': 'missing'}}, {'policy': 'unknown'}, {'ledger': 'care.Unknown'},
                      {'on_zero': 'record'}, {'policy': 'up_to', 'on_zero': 'invent'},
                      {'asset': 'bottle'}, {'property': 'slot'}, {'to': 'missing'}, {'from': 'eye'}]:
            data = deepcopy(self.state)
            data['rewrites']['transforms']['care.ApplyDrops']['effects'][0]['transfer'].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                transforms.validate(data)
        forbidden = [{'effects': [{'write': {'owner': k, 'field': f, 'op': 'set', 'value': 1}}]}
                     for k, f in [('stock', 'amount'), ('mount', 'slot'), ('eye', 'cash')]]
        for patch in [{'roles': {'eye': 'unknown.Value'}}, {'script': 'pass'}, {'params': {'drops': 'core.Text'}},
                      *forbidden]:
            data = deepcopy(self.state)
            data['rewrites']['transforms']['care.ApplyDrops'].update(patch)
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                transforms.validate(data)

    def test_invalid_balances_and_direct_writers(self):
        for value in [True, -1, 0, 0.5, MAX + 1]:
            self.graph['edges']['initial']['properties']['amount'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                transforms.validate(self.state)
        self.graph['edges']['initial']['properties']['amount'] = MAX
        for extra in [stock('BottleStock', 'item:bottle', 1), stock('EyeStock', 'node:eye_a', 1),
                      stock('Loss', 'node:lost', 1, 'node:missing'), stock('Loss', 'node:eye_a', 2)]:
            self.graph['edges']['extra'] = extra
            with self.subTest(edge=extra), self.assertRaises(ValueError):
                transforms.validate(self.state)
        del self.graph['edges']['extra']
        for patch in [{'enabled': False}, {'lifecycle': {'policy': 'idle', 'minutes': 5}}]:
            data = deepcopy(self.state)
            data['graph']['edges']['initial'].update(patch)
            with self.assertRaises(ValueError):
                transforms.validate(data)
        self.state['timers']['drain'] = {'action': DRAIN, 'due': 4}
        transforms.validate(self.state)
        self.state['timers']['bad'] = {'owner': 'edge:initial', 'field': 'amount'}
        with self.assertRaises(ValueError):
            transforms.validate(self.state)

    def test_protected_detached_canonical_and_complete(self):
        original = transforms.protected(self.state)
        json.dumps(original)
        self.graph['nodes']['eye_a']['properties']['strain'] += 1
        self.assertEqual(original, transforms.protected(self.state))
        self.graph['edges']['initial']['properties']['amount'] -= 1
        self.assertNotEqual(original, transforms.protected(self.state))
        for change in [lambda s: s['graph']['edges'].pop('initial'),
                       lambda s: s['graph']['edges']['initial'].update(target='node:lot_b'),
                       lambda s: s['graph']['edges'].update(extra=stock('Loss', 'node:lost', 1)),
                       lambda s: s['graph']['edge_types']['care.Loss'].update(unique=False),
                       lambda s: s['rewrites']['ledgers']['care.Drops']['accounts'].pop('node:lost'),
                       lambda s: s['items'].clear()]:
            data = deepcopy(self.state)
            frozen = transforms.protected(data)
            change(data)
            self.assertNotEqual(frozen, transforms.protected(data))
