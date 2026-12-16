"""Part usage counters and generic per-substance fluid accounts."""

from copy import deepcopy
import unittest

import domain_actions
from domains.rulebook import LIMIT
import stdlib
import type_modules


ACTOR = 'character:hub'
OTHER = 'character:guild'
PART = 'node:part'


def fields(components):
    return {(owner, f'{name}.{alias}'): value for owner, attached in components.items()
            for name, values in attached.items() for alias, value in values.items()}


class AccountsAndUsage(unittest.TestCase):
    def setup_state(self, modules, components, items=()):
        self.modules = stdlib.select(modules)
        self.state = {
            'definitions': type_modules.builtin_definitions(stdlib=modules), 'components': {},
            'characters': {'hub': {}, 'guild': {}}, 'relationships': {}, 'scenes': {},
            'items': {name: {'location': None} for name in items},
            'graph': {'node_types': {}, 'edge_types': {}, 'nodes': {
                'part': {'type': 'body.Part', 'properties': {}}}, 'edges': {}},
        }
        type_modules.install_graph(self.state)
        type_modules.apply_components(self.state, components, [])
        type_modules.validate(self.state)
        self.attached = self.state['components']

    def act(self, kind, roles, **params):
        action = {'id': 'test', 'type': kind, 'roles': roles, 'params': params}
        self.assertIn(kind, set(domain_actions.actions) | set(stdlib.actions(self.modules)))
        original = deepcopy(self.state)
        effects = self.execute(action)
        type_modules.validate(self.state)
        old, new = fields(original.pop('components')), fields(self.attached)
        self.assertEqual(original, {k: v for k, v in self.state.items() if k != 'components'})
        expected = [{'owner': key[0], 'field': key[1], 'before': old.get(key), 'after': new.get(key)}
                    for key in old.keys() | new.keys() if old.get(key) != new.get(key)]
        self.assertTrue(expected)
        self.assertCountEqual(effects, expected)
        return effects

    def reject(self, kind, roles, **params):
        original = deepcopy(self.state)
        with self.assertRaises(ValueError):
            self.execute({'id': 'test', 'type': kind, 'roles': roles, 'params': params})
        self.assertEqual(original, self.state)

    def execute(self, action):
        kind = action['type']
        if kind in domain_actions.actions:
            return domain_actions.execute(self.state, action)
        handlers = stdlib.actions(self.modules)
        if kind not in handlers:
            raise ValueError(f'未知领域动作：{kind}')
        for owner in action['roles'].values():
            if not type_modules._exists(self.state, owner):
                raise ValueError(f'动作主体不存在：{owner}')
        edits = handlers[kind](self.state, action['roles'], action['params'])
        return domain_actions.apply_edits(self.state, edits)

    def test_record_use_counts_per_part_and_is_monotonic(self):
        self.setup_state(('intimacy', 'body', 'fluids'), {})
        roles = {'actor': ACTOR, 'part': PART}
        self.act('intimacy.RecordUse', roles, times=2)
        self.assertEqual(self.attached[PART]['intimacy.PartUsage'], {'uses': 2})
        self.act('intimacy.RecordUse', roles)
        self.assertEqual(self.attached[PART]['intimacy.PartUsage'], {'uses': 3})
        self.reject('intimacy.RecordUse', roles, times=0)
        self.reject('intimacy.RecordUse', roles, times=True)
        self.reject('intimacy.RecordUse', {'actor': ACTOR, 'part': 'item:none'})
        self.reject('intimacy.RecordUse', {'actor': 'item:none', 'part': PART})

    def test_apply_flow_tracks_current_and_lifetime_totals(self):
        self.setup_state(('fluids',), {})
        owner = {'owner': ACTOR}
        self.act('fluids.ApplyFlow', owner, substance='semen', flow='produce', amount=5)
        account = self.attached[ACTOR]['fluids.SemenAccount']
        self.assertEqual(account, {'current': 5, 'capacity': 0, 'produced': 5, 'received': 0,
                                   'emitted': 0, 'leaked': 0, 'transferred_out': 0, 'removed': 0})
        self.act('fluids.ApplyFlow', owner, substance='semen', flow='emit', amount=3)
        self.act('fluids.ApplyFlow', owner, substance='semen', flow='remove', amount=2)
        account = self.attached[ACTOR]['fluids.SemenAccount']
        self.assertEqual(account['current'], 0)
        self.assertEqual(account['produced'], 5)
        self.assertEqual(account['emitted'], 3)
        self.assertEqual(account['removed'], 2)
        self.reject('fluids.ApplyFlow', owner, substance='semen', flow='emit', amount=1)
        self.reject('fluids.ApplyFlow', owner, substance='semen', flow='unknown', amount=1)
        self.reject('fluids.ApplyFlow', owner, substance='water', flow='produce', amount=1)
        self.reject('fluids.ApplyFlow', owner, substance='semen', flow='produce', amount=0)

    def test_capacity_overflow_is_recorded_as_leak(self):
        self.setup_state(('fluids',), {})
        owner = {'owner': ACTOR}
        self.act('fluids.SetAccountCapacity', owner, substance='urine', capacity=10)
        self.act('fluids.ApplyFlow', owner, substance='urine', flow='produce', amount=8)
        self.act('fluids.ApplyFlow', owner, substance='urine', flow='receive', amount=5)
        account = self.attached[ACTOR]['fluids.UrineAccount']
        self.assertEqual(account['current'], 10)
        self.assertEqual(account['produced'], 8)
        self.assertEqual(account['received'], 5)
        self.assertEqual(account['leaked'], 3)
        self.reject('fluids.SetAccountCapacity', owner, substance='urine', capacity=10)
        self.act('fluids.SetAccountCapacity', owner, substance='semen', capacity=4)
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['capacity'], 4)

    def test_transfer_between_accounts_is_double_entry_and_atomic(self):
        self.setup_state(('fluids',), {})
        source, target = {'owner': ACTOR}, {'owner': OTHER}
        self.act('fluids.ApplyFlow', source, substance='breast_milk', flow='produce', amount=10)
        self.act('fluids.TransferAccount', {'source': ACTOR, 'target': OTHER},
                 substance='breast_milk', amount=4)
        self.assertEqual(self.attached[ACTOR]['fluids.BreastMilkAccount']['current'], 6)
        self.assertEqual(self.attached[ACTOR]['fluids.BreastMilkAccount']['transferred_out'], 4)
        self.assertEqual(self.attached[OTHER]['fluids.BreastMilkAccount']['current'], 4)
        self.assertEqual(self.attached[OTHER]['fluids.BreastMilkAccount']['received'], 4)
        self.reject('fluids.TransferAccount', {'source': ACTOR, 'target': OTHER},
                    substance='breast_milk', amount=7)
        self.reject('fluids.TransferAccount', {'source': ACTOR, 'target': ACTOR},
                    substance='breast_milk', amount=1)
        self.act('fluids.SetAccountCapacity', target, substance='breast_milk', capacity=5)
        self.reject('fluids.TransferAccount', {'source': ACTOR, 'target': OTHER},
                    substance='breast_milk', amount=2)
        self.act('fluids.TransferAccount', {'source': ACTOR, 'target': OTHER},
                 substance='breast_milk', amount=1)
        self.assertEqual(self.attached[OTHER]['fluids.BreastMilkAccount']['current'], 5)

    def test_apply_and_ingest_require_a_real_part_and_route(self):
        self.setup_state(('fluids', 'body'), {})
        self.act('fluids.ApplyFlow', {'owner': ACTOR}, substance='semen', flow='receive', amount=5)
        apply_roles = {'source': ACTOR, 'target': PART}
        self.act('fluids.Apply', apply_roles, substance='semen', amount=2, route='skin', mode='pour')
        self.assertEqual(self.attached[ACTOR]['fluids.SemenAccount']['current'], 3)
        self.assertEqual(self.attached[PART]['fluids.SemenAccount']['current'], 2)
        self.assertEqual(self.attached[PART]['fluids.SemenAccount']['received'], 2)
        self.act('fluids.Ingest', apply_roles, substance='semen', amount=1, route='oral', mode='drink')
        self.assertEqual(self.attached[PART]['fluids.SemenAccount']['current'], 3)
        self.assertEqual(self.attached[PART]['fluids.SemenAccount']['received'], 3)
        self.reject('fluids.Ingest', apply_roles, substance='semen', amount=1, route='skin', mode='drink')
        self.reject('fluids.Apply', apply_roles, substance='semen', amount=1, route='unknown', mode='pour')
        self.reject('fluids.Apply', {'source': ACTOR, 'target': 'item:none'},
                    substance='semen', amount=1, route='skin', mode='pour')

    def test_accounts_are_hidden_from_other_observers(self):
        from observation import ObserverContext
        self.setup_state(('fluids', 'body', 'spatial'), {
            ACTOR: {'fluids.SemenAccount': {'current': 3, 'capacity': 0, 'produced': 0, 'received': 3,
                                            'emitted': 0, 'leaked': 0, 'transferred_out': 0, 'removed': 0}},
        })
        self.state['graph']['nodes'].clear()
        # Account fields are hidden: even the owner's panel does not surface exact amounts.
        self.state['characters']['hub'].update({'capabilities': [], 'profile': {'identity': {'name': 'hub'}}})
        self.assertFalse(any(p.key.startswith('fluids.SemenAccount.')
                             for p, _ in ObserverContext(self.state, 'hub').visible(ACTOR)))


if __name__ == '__main__':
    unittest.main()
