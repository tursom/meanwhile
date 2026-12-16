"""Fluid accounts, secretion, excretion and toy/coupling integration."""

from copy import deepcopy
import unittest

import domain_actions
import stdlib
import type_modules


ACTOR = 'character:hub'
OTHER = 'character:guild'
PARTS = {'part', 'second', 'gland', 'cavity', 'gut', 'floor', 'producer', 'store'}
ITEMS = ('floor', 'toy', 'lock', 'key', 'other')


def fields(components):
    return {(owner, f'{name}.{alias}'): value for owner, attached in components.items()
            for name, values in attached.items() for alias, value in values.items()}


def account(current=0, capacity=0, produced=0, received=0, emitted=0, leaked=0,
            transferred_out=0, removed=0):
    return {'current': current, 'capacity': capacity, 'produced': produced,
            'received': received, 'emitted': emitted, 'leaked': leaked,
            'transferred_out': transferred_out, 'removed': removed}


class Systems(unittest.TestCase):
    def setup_state(self, modules, components, parts=PARTS, items=ITEMS, links=()):
        self.modules = stdlib.select(modules)
        nodes = {name: {'type': 'body.Part', 'properties': {'receptive': True}}
                 for name in parts}
        self.state = {
            'definitions': type_modules.builtin_definitions(stdlib=modules), 'components': {},
            'characters': {'hub': {}, 'guild': {}}, 'relationships': {}, 'scenes': {},
            'items': {name: {'location': None} for name in items},
            'graph': {'node_types': {}, 'edge_types': {}, 'nodes': nodes,
                      'edges': {f'e{i}': {'source': a, 'target': b}
                                for i, (a, b) in enumerate(links)}},
        }
        type_modules.install_graph(self.state)
        type_modules.apply_components(self.state, components, [])
        type_modules.validate(self.state)
        self.attached = self.state['components']

    def act(self, kind, roles, **params):
        action = {'id': 'test', 'type': kind, 'roles': roles, 'params': params}
        original = deepcopy(self.state)
        handlers = stdlib.actions(self.modules)
        self.assertIn(kind, handlers)
        for owner in roles.values():
            if not type_modules._exists(self.state, owner):
                raise ValueError(f'不存在：{owner}')
        edits = handlers[kind](self.state, roles, params)
        effects = domain_actions.apply_edits(self.state, edits)
        type_modules.validate(self.state)
        old, new = fields(original.pop('components')), fields(self.attached)
        expected = [{'owner': key[0], 'field': key[1], 'before': old.get(key), 'after': new.get(key)}
                    for key in old.keys() | new.keys() if old.get(key) != new.get(key)]
        self.assertCountEqual(effects, expected)
        return effects

    def reject(self, kind, roles, **params):
        original = deepcopy(self.state)
        with self.assertRaises(ValueError):
            self.act(kind, roles, **params)
        self.assertEqual(original, self.state)

    def settle(self, minutes):
        stdlib.settle_time(self.state, minutes)
        type_modules.validate(self.state)

    def test_deposit_actions_maintain_accounts(self):
        self.setup_state(('fluids',), {
            ACTOR: {'fluids.FluidDeposit': {'substance': 'semen', 'volume': 10, 'condition': 'fresh'}},
            OTHER: {'fluids.FluidDeposit': {'substance': 'semen', 'volume': 2, 'condition': 'fresh'}},
        })
        self.act('fluids.TransferDeposit', {'source': ACTOR, 'target': OTHER}, amount=4)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['current'], 6)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['transferred_out'], 4)
        self.assertEqual(self.attached[OTHER]['fluids.SemenAccount']['current'], 6)
        self.assertEqual(self.attached[OTHER]['fluids.SemenAccount']['received'], 4)
        self.act('fluids.CleanDeposit', {'owner': OTHER})
        self.assertEqual(self.attached[OTHER]['fluids.SemenAccount']['current'], 0)
        self.assertEqual(self.attached[OTHER]['fluids.SemenAccount']['removed'], 6)
        self.act('fluids.ConsumeDeposit', {'owner': ACTOR}, amount=2)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['current'], 4)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['removed'], 2)

    def test_physiology_actions_and_time_update_accounts(self):
        self.setup_state(('fluids', 'physiology'), {'character:hub': {
            'fluids.UrineAccount': account(),
            'physiology.Reservoir': {'content': 'semen', 'volume': {'current': 0, 'capacity': 30},
                                     'fill_amount': 1, 'fill_minutes': 10, 'progress_minutes': 0,
                                     'overflowing': False},
            'physiology.Bladder': {'volume': {'current': 0, 'capacity': 300}, 'urine_amount': 1,
                                   'cycle_minutes': 2, 'progress_minutes': 0, 'other_volume': 0,
                                   'other_content': '无', 'overflowing': False},
        }})
        self.settle(30)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['current'], 3)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['produced'], 3)
        self.assertEqual(self.attached[ACTOR]['fluids.UrineAccount']['current'], 15)
        self.assertEqual(self.attached[ACTOR]['fluids.UrineAccount']['produced'], 15)
        self.settle(10000)
        semen = self.attached[ACTOR]['fluids.SemenAccount']
        self.assertEqual(semen['current'], 30)
        self.assertEqual(semen['produced'], 1003)
        self.assertEqual(semen['leaked'], 973)
        self.act('physiology.DrainReservoir', {'owner': ACTOR}, amount=10)
        semen = self.attached[ACTOR]['fluids.SemenAccount']
        self.assertEqual(semen['current'], 20)
        self.assertEqual(semen['emitted'], 10)
        self.act('physiology.FillReservoir', {'owner': ACTOR}, amount=5)
        semen = self.attached[ACTOR]['fluids.SemenAccount']
        self.assertEqual(semen['current'], 25)
        self.assertEqual(semen['received'], 5)
        self.act('physiology.FillBladder', {'owner': ACTOR}, amount=100, content='semen')
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['received'], 105)
        self.assertEqual(self.attached[ACTOR]['physiology.Bladder']['other_volume'], 100)
        self.act('physiology.DrainBladder', {'owner': ACTOR}, amount=50)
        self.assertEqual(self.attached[ACTOR]['fluids.UrineAccount']['emitted'], 50)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['emitted'], 10)

    def test_secretion_continuous_burst_and_cooldown(self):
        self.setup_state(('fluids', 'sexuality', 'body'), {
            'node:gland': {
                'sexuality.Stimulation': {'intensity': 50},
                'fluids.Secretion': {
                    'substance': 'vaginal_fluid', 'baseline_rate': 10, 'response': 100,
                    'threshold': 40, 'burst': 2, 'burst_response': 100, 'max_bolus': 10,
                    'max_rate': 1000, 'cooldown_minutes': 30, 'cooldown_remaining': 0,
                    'progress': 0, 'outlet': 'node:cavity'},
            },
        })
        self.settle(10)
        self.assertEqual(self.attached['node:gland']['fluids.VaginalFluidAccount'],
                         account(produced=6, emitted=6))
        self.assertEqual(self.attached['node:cavity']['fluids.VaginalFluidAccount'],
                         account(current=6, received=6))
        self.act('sexuality.SetStimulation', {'subject': 'node:gland'}, intensity=20)
        self.reject('fluids.TriggerSecretionBurst', {'owner': 'node:gland'})
        self.act('sexuality.SetStimulation', {'subject': 'node:gland'}, intensity=50)
        self.assertEqual(self.attached['node:gland']['fluids.VaginalFluidAccount'],
                         account(produced=16, emitted=16))
        self.assertEqual(self.attached['node:cavity']['fluids.VaginalFluidAccount'],
                         account(current=16, received=16))
        self.assertEqual(self.attached['node:gland']['fluids.Secretion']['cooldown_remaining'], 30)
        self.reject('fluids.TriggerSecretionBurst', {'owner': 'node:gland'})
        self.settle(30)
        self.assertEqual(self.attached['node:gland']['fluids.Secretion']['cooldown_remaining'], 0)
        self.assertEqual(self.attached['node:cavity']['fluids.VaginalFluidAccount']['current'], 34)
        self.act('fluids.TriggerSecretionBurst', {'owner': 'node:gland'})
        self.assertEqual(self.attached['node:cavity']['fluids.VaginalFluidAccount']['current'], 44)

    def test_secretion_storage_and_capacity_leak(self):
        self.setup_state(('fluids', 'sexuality', 'body'), {
            'node:producer': {
                'sexuality.Stimulation': {'intensity': 0},
                'fluids.Secretion': {
                    'substance': 'breast_milk', 'baseline_rate': 100, 'response': 0,
                    'threshold': 100, 'burst': 0, 'burst_response': 0, 'max_bolus': 0,
                    'max_rate': 0, 'cooldown_minutes': 0, 'cooldown_remaining': 0,
                    'progress': 0, 'outlet': 'self'},
            },
        })
        self.act('fluids.SetAccountCapacity', {'owner': 'node:producer'},
                 substance='breast_milk', capacity=5)
        self.settle(10)
        self.assertEqual(self.attached['node:producer']['fluids.BreastMilkAccount'],
                         account(current=5, capacity=5, produced=10, leaked=5))
        self.reject('fluids.SetSecretion', {'owner': 'node:producer'},
                    substance='semen', baseline_rate=1)

    def test_bowel_time_defecate_leak_and_residue(self):
        self.setup_state(('excretion', 'body'), {
            'node:gut': {'excretion.Bowel': {
                'current': 0, 'capacity': 25, 'fill_amount': 10, 'cycle_minutes': 60,
                'progress_minutes': 0, 'urgency': 0, 'consistency': 'formed',
                'overflowing': False, 'produced': 0, 'expelled': 0, 'leaked': 0}},
        })
        self.settle(30)
        self.assertEqual(self.attached['node:gut']['excretion.Bowel']['progress_minutes'], 30)
        self.settle(30)
        bowel = self.attached['node:gut']['excretion.Bowel']
        self.assertEqual(bowel['current'], 10)
        self.assertEqual(bowel['urgency'], 40)
        self.settle(180)
        bowel = self.attached['node:gut']['excretion.Bowel']
        self.assertEqual(bowel['current'], 25)
        self.assertEqual(bowel['produced'], 40)
        self.assertEqual(bowel['leaked'], 15)
        self.assertTrue(bowel['overflowing'])
        self.act('excretion.Defecate', {'owner': 'node:gut', 'target': 'node:floor'}, amount=8)
        self.assertEqual(self.attached['node:gut']['excretion.Bowel']['current'], 17)
        self.assertEqual(self.attached['node:floor']['excretion.Stool']['amount'], 8)
        self.reject('excretion.Defecate', {'owner': 'node:gut', 'target': 'node:floor'}, amount=30)
        self.act('excretion.Defecate', {'owner': 'node:gut', 'target': 'node:floor'},
                 amount=30, mode='up_to')
        self.assertEqual(self.attached['node:gut']['excretion.Bowel']['current'], 0)
        self.assertEqual(self.attached['node:floor']['excretion.Stool']['amount'], 25)
        self.reject('excretion.Defecate', {'owner': 'node:gut', 'target': 'node:floor'}, amount=1)
        self.act('excretion.TransferStool', {'source': 'node:floor', 'target': 'item:floor'}, amount=5)
        self.assertEqual(self.attached['item:floor']['excretion.Stool']['amount'], 5)
        self.act('excretion.CleanResidue', {'owner': 'item:floor'})
        self.assertNotIn('item:floor', self.attached)

    def test_bowel_leak_records_waste_separately(self):
        self.setup_state(('excretion', 'body'), {
            'node:gut': {'excretion.Bowel': {
                'current': 12, 'capacity': 20, 'fill_amount': 0, 'cycle_minutes': 60,
                'progress_minutes': 0, 'urgency': 60, 'consistency': 'loose',
                'overflowing': False, 'produced': 12, 'expelled': 0, 'leaked': 0}},
        })
        self.act('excretion.LeakBowel', {'owner': 'node:gut', 'target': 'node:floor'}, amount=4)
        bowel = self.attached['node:gut']['excretion.Bowel']
        self.assertEqual(bowel['current'], 8)
        self.assertEqual(bowel['leaked'], 4)
        self.assertEqual(bowel['expelled'], 0)
        self.assertEqual(self.attached['node:floor']['excretion.Stool']['amount'], 4)

    def test_insertable_toy_double_ended_and_hygiene(self):
        parts = {'part', 'second', 'tight', 'gland', 'cavity', 'gut', 'floor', 'producer', 'store'}
        self.setup_state(('devices', 'sexuality', 'body', 'fluids'), {
            'item:toy': {
                'devices.Insertable': {'kind': 'double_dildo', 'material': 'silicone', 'girth': 30,
                                       'length': 120, 'vibration': 'none', 'status': 'stored'},
                'devices.DeviceHygiene': {'state': 'clean', 'uses_since_clean': 0, 'note': '无'},
                'fluids.SemenAccount': account(current=5, produced=5),
            },
            'node:tight': {'sexuality.Dilation': {'current': 10, 'trained': 20,
                                                   'elasticity': 50, 'strain': 0}},
        }, parts=parts)
        roles = {'actor': ACTOR, 'device': 'item:toy', 'target': 'node:part'}
        self.act('devices.InsertToy', roles, end='a', depth=50)
        self.assertEqual(self.attached['node:part']['sexuality.Insertion'],
                         {'object': 'item:toy', 'depth': 50, 'girth': 30, 'state': 'inserted'})
        self.assertEqual(self.attached['node:part']['devices.ToyAttachment'],
                         {'device': 'toy', 'end': 'a', 'mode': 'inserted'})
        self.assertEqual(self.attached['item:toy']['devices.Insertable']['status'], 'applied')
        self.assertEqual(self.attached['item:toy']['devices.DeviceHygiene']['uses_since_clean'], 1)
        self.reject('devices.InsertToy', {**roles, 'target': 'node:second'}, end='a', depth=50)
        self.reject('devices.InsertToy', {'actor': ACTOR, 'device': 'item:toy',
                                          'target': 'node:tight'}, end='b', depth=50)
        second = {**roles, 'target': 'node:second'}
        self.act('devices.InsertToy', second, end='b', depth=40)
        self.assertEqual(self.attached['item:toy']['devices.DeviceHygiene']['uses_since_clean'], 1)
        self.reject('devices.RemoveInsertable', {'device': 'item:toy'})
        self.act('devices.RemoveToy', roles)
        self.assertEqual(self.attached['item:toy']['devices.Insertable']['status'], 'applied')
        self.assertNotIn('node:part', self.attached)
        self.act('devices.RemoveToy', second)
        self.assertEqual(self.attached['item:toy']['devices.Insertable']['status'], 'removed')
        self.reject('devices.InsertToy', {**roles, 'target': ACTOR}, end='a', depth=30)
        self.act('devices.CleanDevice', {'device': 'item:toy'})
        self.assertEqual(self.attached['item:toy']['fluids.SemenAccount']['current'], 0)
        self.assertEqual(self.attached['item:toy']['fluids.SemenAccount']['removed'], 5)

    def test_coupling_lock_detach_pressure_channel_and_flow(self):
        self.setup_state(('devices', 'sexuality', 'body', 'fluids'), {
            'item:lock': {
                'devices.Coupling': {
                    'ends': 2, 'state': 'unlocked', 'span': 0, 'flexibility': 'rigid',
                    'max_extension': 0, 'through': True, 'channel_state': 'blocked',
                    'pressure': 0, 'max_pressure': 80, 'a_min_girth': 20, 'a_max_girth': 40,
                    'a_length': 30, 'b_min_girth': 20, 'b_max_girth': 40, 'b_length': 30,
                    'key_item': 'key', 'keyholder': 'hub'},
                'devices.DeviceSafety': {'safe_limit': 50, 'max_duration': 60,
                                          'stop_condition': '疼痛', 'state': 'ready'},
            },
            'node:part': {'sexuality.Penis': {'girth': 30, 'engorgement': 0,
                                               'urethral_opening': 'closed'}},
            'node:second': {'sexuality.Penis': {'girth': 30, 'engorgement': 0,
                                                 'urethral_opening': 'closed'}},
            'node:producer': {'fluids.UrineAccount': account(current=10, produced=10)},
        })
        attach = {'actor': ACTOR, 'device': 'item:lock'}
        self.reject('devices.LockCoupling', attach)
        self.act('devices.AttachCouplingEnd', {**attach, 'target': 'node:part'}, end='a')
        self.act('devices.AttachCouplingEnd', {**attach, 'target': 'node:second'}, end='b')
        self.reject('devices.LockCoupling', {'actor': OTHER, 'device': 'item:lock'})
        self.act('devices.LockCoupling', attach)
        self.assertEqual(self.attached['item:lock']['devices.Coupling']['state'], 'locked')
        self.reject('devices.DetachCouplingEnd', {**attach, 'target': 'node:part'}, end='a')
        self.reject('devices.ApplyCouplingPressure', {'device': 'item:lock'}, pressure=60)
        self.act('devices.ApplyCouplingPressure', {'device': 'item:lock'}, pressure=40)
        self.reject('devices.TransferThroughCoupling', {
            'source': 'node:producer', 'device': 'item:lock', 'target': 'node:cavity'},
            substance='urine', amount=5)
        self.act('devices.SetCouplingChannel', {'device': 'item:lock'}, channel_state='open')
        self.act('devices.TransferThroughCoupling', {
            'source': 'node:producer', 'device': 'item:lock', 'target': 'node:cavity'},
            substance='urine', amount=5)
        self.assertEqual(self.attached['node:producer']['fluids.UrineAccount']['current'], 5)
        self.assertEqual(self.attached['node:producer']['fluids.UrineAccount']['emitted'], 5)
        self.assertEqual(self.attached['node:cavity']['fluids.UrineAccount']['current'], 5)
        self.assertEqual(self.attached['item:lock']['fluids.UrineAccount']['received'], 5)
        self.assertEqual(self.attached['item:lock']['fluids.UrineAccount']['current'], 0)
        self.act('devices.UnlockCoupling', attach)
        self.act('devices.DetachCouplingEnd', {**attach, 'target': 'node:part'}, end='a')
        self.assertNotIn('devices.ToyAttachment', self.attached['node:part'])
        self.assertEqual(self.attached['node:second']['devices.ToyAttachment']['end'], 'b')

    def test_ejaculate_urinate_and_lactation_actions(self):
        self.setup_state(('fluids', 'play', 'reproduction', 'body'), {
            ACTOR: {
                'fluids.SemenAccount': account(current=10, produced=10),
                'fluids.UrineAccount': account(current=8, produced=8),
                'play.Ejaculation': {'last_volume': 0, 'requested_volume': 0, 'actual_volume': 0,
                                     'force': 'normal', 'state': 'ready'},
            },
            OTHER: {
                'reproduction.Lactation': {'state': 'producing',
                                           'milk': {'current': 20, 'capacity': 100}},
            },
        })
        self.act('fluids.Ejaculate', {'source': ACTOR, 'target': 'node:part'}, amount=6)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['current'], 4)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['emitted'], 6)
        self.assertEqual(self.attached['node:part']['fluids.SemenAccount']['current'], 6)
        self.assertEqual(self.attached[ACTOR]['play.Ejaculation']['actual_volume'], 6)
        self.assertEqual(self.attached[ACTOR]['play.Ejaculation']['state'], 'spent')
        self.act('fluids.Urinate', {'source': ACTOR, 'target': 'node:floor'}, amount=3)
        self.assertEqual(self.attached[ACTOR]['fluids.UrineAccount']['current'], 5)
        self.assertEqual(self.attached[ACTOR]['fluids.UrineAccount']['emitted'], 3)
        self.act('reproduction.DrainMilk', {'owner': OTHER}, amount=5)
        self.assertEqual(self.attached[OTHER]['reproduction.Lactation']['milk']['current'], 15)
        self.assertEqual(self.attached[OTHER]['fluids.BreastMilkAccount']['emitted'], 5)
        self.act('reproduction.FillMilk', {'owner': OTHER}, amount=10)
        self.assertEqual(self.attached[OTHER]['reproduction.Lactation']['milk']['current'], 25)
        self.assertEqual(self.attached[OTHER]['fluids.BreastMilkAccount']['received'], 10)

    def test_insertion_requires_body_parts_and_real_objects(self):
        self.setup_state(('sexuality', 'body'), {})
        self.act('sexuality.Insert', {'subject': 'node:part', 'object': 'item:toy'}, depth=20, girth=8)
        self.assertEqual(self.attached['node:part']['sexuality.Insertion'],
                         {'object': 'item:toy', 'depth': 20, 'girth': 8, 'state': 'inserted'})
        self.act('sexuality.Withdraw', {'subject': 'node:part'})
        self.act('sexuality.Insert', {'subject': 'node:part', 'object': 'node:second'}, depth=15, girth=6)
        self.assertEqual(self.attached['node:part']['sexuality.Insertion']['object'], 'node:second')
        self.act('sexuality.Withdraw', {'subject': 'node:part'})
        self.reject('sexuality.Insert', {'subject': ACTOR, 'object': 'item:toy'}, depth=10, girth=5)
        self.reject('sexuality.Insert', {'subject': 'item:toy', 'object': 'item:toy'}, depth=10, girth=5)
        self.reject('sexuality.Insert', {'subject': 'node:part', 'object': 'character:guild'}, depth=10, girth=5)
        self.reject('sexuality.Insert', {'subject': 'node:part', 'object': 'item:missing'}, depth=10, girth=5)
        self.reject('sexuality.Insert', {'subject': 'node:part', 'object': 'node:missing'}, depth=10, girth=5)
        self.reject('sexuality.Insert', {'subject': 'node:missing', 'object': 'item:toy'}, depth=10, girth=5)

    def test_insertion_accepts_receptacle_items(self):
        items = (*ITEMS, 'cup')
        self.setup_state(('sexuality', 'body', 'devices'), {
            'item:cup': {'devices.Receptacle': {'kind': 'neutral', 'material': 'silicone',
                                                'depth': 150, 'girth': 40}},
            'item:toy': {'devices.Insertable': {'kind': 'dildo', 'material': 'silicone', 'girth': 30,
                                                'length': 120, 'vibration': 'none', 'status': 'stored'}},
        }, items=items)
        self.act('sexuality.Insert', {'subject': 'item:cup', 'object': 'node:part'}, depth=100, girth=30)
        self.assertEqual(self.attached['item:cup']['sexuality.Insertion'],
                         {'object': 'node:part', 'depth': 100, 'girth': 30, 'state': 'inserted'})
        self.reject('sexuality.Insert', {'subject': 'item:cup', 'object': 'node:second'}, depth=151, girth=30)
        self.act('sexuality.Withdraw', {'subject': 'item:cup'})
        self.reject('sexuality.Insert', {'subject': 'item:toy', 'object': 'node:part'}, depth=50, girth=20)
        roles = {'actor': ACTOR, 'device': 'item:toy', 'target': 'item:cup'}
        self.act('devices.InsertToy', roles, end='a', depth=80)
        self.assertEqual(self.attached['item:cup']['sexuality.Insertion']['object'], 'item:toy')
        self.assertEqual(self.attached['item:cup']['devices.ToyAttachment']['device'], 'toy')
        self.act('devices.RemoveToy', roles)

    def test_materialize_toy_creates_item_and_can_be_used_same_turn(self):
        import state as simulation
        root = simulation.initial('春节')
        actions = [
            {'id': 'key', 'type': 'devices.MaterializeToy', 'roles': {'actor': 'character:anna'},
             'params': {'item': 'toy_key', 'name': '小钥匙'}},
            {'id': 'lock', 'type': 'devices.MaterializeToy', 'roles': {'actor': 'character:anna'},
             'params': {'item': 'flat_lock', 'name': '平板锁', 'components': {
                 'devices.Chastity': {'state': 'unlocked', 'key_item': 'toy_key', 'keyholder': 'anna'}}}},
            {'id': 'plug', 'type': 'devices.MaterializeToy', 'roles': {'actor': 'character:anna'},
             'params': {'item': 'anal_plug', 'name': '肛塞', 'components': {
                 'devices.Insertable': {'kind': 'plug', 'material': 'silicone', 'girth': 25,
                                        'length': 90, 'vibration': 'none', 'status': 'stored'},
                 'devices.DeviceHygiene': {'state': 'clean', 'uses_since_clean': 0, 'note': '新'}}}},
            {'id': 'wear', 'type': 'devices.ApplyInsertable',
             'roles': {'device': 'item:anal_plug'}, 'params': {}},
            {'id': 'lock_it', 'type': 'devices.LockChastity',
             'roles': {'actor': 'character:anna', 'device': 'item:flat_lock'}, 'params': {}},
        ]
        after = simulation.advance(root, {'input': '准备玩具', 'narration': '准备好玩具。',
                                          'minutes': 0, 'actions': actions})
        for key in ('toy_key', 'flat_lock', 'anal_plug'):
            self.assertIn(key, after['items'])
            self.assertIn(key, after['characters']['anna']['inventory'])
            self.assertIn('item:' + key, after['generations'])
        self.assertEqual(after['components']['item:flat_lock']['devices.Chastity']['state'], 'locked')
        self.assertEqual(after['components']['item:anal_plug']['devices.Insertable']['status'], 'applied')
        self.assertEqual(len(after['turn']['outcomes']), 5)
    def test_apply_eject_projection_and_item_barrier(self):
        self.setup_state(('fluids', 'exposure', 'body'), {
            ACTOR: {'fluids.SemenAccount': account(current=20, produced=20)},
            'node:part': {
                'exposure.VisibleState': {'bulge': 'none', 'outline': 'none', 'wet_patch': 'none',
                                           'visible_device': 'none'},
                'exposure.Coverage': {'slot': 'genitals', 'state': 'worn', 'wetness': 10},
            },
            'item:floor': {
                'exposure.VisibleState': {'bulge': 'none', 'outline': 'none', 'wet_patch': 'none',
                                           'visible_device': 'none'},
            },
        })
        self.act('fluids.Apply', {'source': ACTOR, 'target': 'node:part'},
                 substance='semen', amount=12, route='skin', mode='smear')
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['current'], 8)
        self.assertEqual(self.attached['node:part']['fluids.SemenAccount']['current'], 12)
        self.assertEqual(self.attached['node:part']['exposure.VisibleState']['wet_patch'], 'obvious')
        self.assertEqual(self.attached['node:part']['exposure.Coverage']['wetness'], 12)
        self.reject('fluids.Ingest', {'source': ACTOR, 'target': 'node:part'},
                    substance='semen', amount=4, route='skin', mode='drink')
        self.act('fluids.Apply', {'source': ACTOR, 'target': 'item:other'},
                 substance='semen', amount=4, route='skin', mode='pour')
        self.assertEqual(self.attached['item:other']['fluids.SemenAccount']['current'], 4)
        self.act('fluids.Eject', {'source': 'node:part', 'target': 'item:floor'},
                 substance='semen', amount=12)
        self.assertEqual(self.attached['node:part']['fluids.SemenAccount']['current'], 0)
        self.assertEqual(self.attached['node:part']['fluids.SemenAccount']['emitted'], 12)
        self.assertEqual(self.attached['item:floor']['fluids.SemenAccount']['current'], 12)
        self.assertEqual(self.attached['item:floor']['exposure.VisibleState']['wet_patch'], 'obvious')


if __name__ == '__main__':
    unittest.main()
