"""Domain actions on in-memory components, without a story, clock or save."""

from copy import deepcopy
import unittest

import domain_actions
import rewriting
from domains.rulebook import LIMIT
import stdlib
import transforms
import type_modules


ACTOR = 'character:hub'
JOB = 'node:job'
LOT = 'inventory.Lot'
BOARD = 'production.JobBoard'
INSPECTION = 'production.Inspection'
MEMBER = 'organization.Membership'
STAFF = 'organization.Staffing'
XP = 'progression.Advancement'
PRACTICE = 'progression.Practice'


def fields(components):
    return {(owner, f'{name}.{alias}'): value for owner, attached in components.items()
            for name, values in attached.items() for alias, value in values.items()}


class DomainActions(unittest.TestCase):
    def setup_state(self, modules, components, items=('raw', 'dye', 'a', 'b'), nodes=None):
        self.modules = stdlib.select(modules)
        self.state = {
            'definitions': type_modules.builtin_definitions(stdlib=modules), 'components': {},
            'characters': {'hub': {}, 'guild': {}}, 'relationships': {'hub->guild': {}}, 'scenes': {},
            'items': {name: {'location': None} for name in items},
            'graph': {'node_types': {}, 'edge_types': {},
                      'nodes': {'job': {'type': 'graph.Job'}, **(nodes or {})},
                      'edges': {'link': {'source': ACTOR, 'target': 'character:guild', 'enabled': True}}},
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

    def workshop(self, inspection=True):
        job = {BOARD: {'phase': 'queued', 'completion': 0},
               'production.Specification': {'batch_size': 5, 'cycle': 40}}
        if inspection:
            job[INSPECTION] = {'verdict': 'pending'}
        self.setup_state(('production', 'inventory'), {
            JOB: job, 'item:raw': {LOT: {'quantity': 6}}, 'item:dye': {LOT: {'quantity': 2}},
        })
        self.start = {'actor': ACTOR, 'job': JOB, 'raw': 'item:raw', 'dye': 'item:dye'}
        self.finish = {'job': JOB, 'a': 'item:a', 'b': 'item:b'}

    def test_production_consumes_once_and_outputs_exact_batch(self):
        self.workshop()
        inputs = {'raw': 4, 'dye': 2}
        outputs = {'a': 3, 'b': 2}
        effects = self.act('production.Start', self.start, inputs=inputs)
        self.assertEqual(self.attached['item:raw'][LOT]['quantity'], 2)
        self.assertNotIn('item:dye', self.attached)
        self.assertIn({'owner': 'item:dye', 'field': LOT + '.quantity', 'before': 2, 'after': None}, effects)
        self.reject('production.Start', {'job': JOB, 'raw': 'item:raw'}, inputs={'raw': 1})
        self.reject('production.Finish', self.finish, outputs=outputs)
        self.act('production.Advance', {'job': JOB}, points=40)
        self.reject('production.Advance', {'job': JOB}, points=61)
        self.reject('production.Inspect', {'job': JOB}, verdict='pass')
        self.act('production.Advance', {'job': JOB}, points=60)
        self.reject('production.Finish', self.finish, outputs=outputs)
        self.act('production.Inspect', {'job': JOB}, verdict='pass')
        self.act('production.Finish', self.finish, outputs=outputs)
        self.assertEqual(self.attached[JOB][BOARD], {'phase': 'finished', 'completion': 100})
        for name, quantity in outputs.items():
            self.assertEqual(self.attached['item:' + name][LOT]['quantity'], quantity)
        self.reject('production.Finish', {'job': JOB, 'out': 'item:dye'}, outputs={'out': 5})

    def test_bad_inputs_and_outputs_leave_no_partial_writes(self):
        self.workshop(inspection=False)
        for inputs in ({}, [], {'raw': 2}, {'raw': 7, 'dye': 1}, {'raw': 1, 'dye': True},
                       {'raw': 1, 'job': 1}, {'raw': 1, 'dye': 2, 'extra': 1}):
            with self.subTest(inputs=inputs):
                self.reject('production.Start', self.start, inputs=inputs)
        inputs = {'raw': 1, 'dye': 1}
        self.reject('production.Start', {**self.start, 'raw': 'item:dye'}, inputs=inputs)
        self.act('production.Start', self.start, inputs=inputs)
        self.act('production.Advance', {'job': JOB}, points=100)
        for a, b in ((1, 1), (3, 3), (True, 4), (5, 0), (-1, 6)):
            self.reject('production.Finish', self.finish, outputs={'a': a, 'b': b})
        outputs = {'a': 4, 'b': 1}
        for b in ('item:a', 'item:dye', 'item:missing', 'world', JOB):
            self.reject('production.Finish', {**self.finish, 'b': b}, outputs=outputs)
        self.act('production.Finish', self.finish, outputs=outputs)

    def test_rework_and_reject_do_not_duplicate_materials(self):
        self.workshop()
        self.act('production.Start', self.start, inputs={'raw': 2, 'dye': 1})
        self.act('production.Advance', {'job': JOB}, points=100)
        self.reject('production.Inspect', {'job': JOB}, verdict='pending')
        self.act('production.Inspect', {'job': JOB}, verdict='rework')
        self.assertEqual(self.attached[JOB][BOARD], {'phase': 'running', 'completion': 0})
        self.act('production.Advance', {'job': JOB}, points=100)
        self.assertEqual(self.attached[JOB][INSPECTION]['verdict'], 'pending')
        self.act('production.Inspect', {'job': JOB}, verdict='reject')
        self.assertEqual(self.attached[JOB][BOARD]['phase'], 'cancelled')
        self.assertEqual(self.attached['item:raw'][LOT]['quantity'], 4)
        self.reject('production.Finish', self.finish, outputs={'a': 4, 'b': 1})

    def test_lot_round_trip_preserves_other_components(self):
        self.setup_state(('inventory',), {'item:a': {LOT: {'quantity': 5}},
                                         'item:b': {'inventory.Seal': {'seal': 'broken'}}})
        initial = deepcopy(self.attached)
        for amount in range(1, 5):
            self.act('inventory.SplitLot', {'source': 'item:a', 'target': 'item:b'}, quantity=amount)
            self.assertEqual(self.attached['item:a'][LOT]['quantity'], 5 - amount)
            self.assertEqual(self.attached['item:b'][LOT]['quantity'], amount)
            self.act('inventory.MergeLot', {'actor': ACTOR, 'source': 'item:b', 'target': 'item:a'})
            self.assertEqual(self.attached, initial)

    def test_invalid_lots_are_atomic(self):
        self.setup_state(('inventory',), {'item:a': {LOT: {'quantity': 5}}, 'item:raw': {LOT: {'quantity': LIMIT}}})
        roles = {'source': 'item:a', 'target': 'item:b'}
        for value in (0, -1, True, 1.0, '1', 5, 6, None, {}):
            self.reject('inventory.SplitLot', roles, quantity=value)
        for target in ('item:a', 'item:raw', 'world', 'item:absent'):
            self.reject('inventory.SplitLot', {**roles, 'target': target}, quantity=1)
        for target in ('item:a', 'item:b', 'item:raw'):
            self.reject('inventory.MergeLot', {**roles, 'target': target})
        self.reject('inventory.SplitLot', {**roles, 'actor': 'character:missing'}, quantity=1)
        self.reject('inventory.SplitLot', roles, quantity=1, location={})
        self.reject('inventory.Delete', roles)

    def guild(self, status='candidate', count=4):
        self.org = 'character:guild'
        self.link = 'relationship:hub->guild'
        self.roles = {'actor': ACTOR, 'membership': self.link, 'organization': self.org}
        self.setup_state(('organization', 'social'), {
            self.org: {STAFF: {'headcount': count}}, self.link: {MEMBER: {'status': status, 'tenure': 9}},
            'edge:link': {MEMBER: {'status': 'former', 'tenure': 1}},
        })

    def test_membership_checks_endpoints_and_counts_once(self):
        self.guild()
        edge = {**self.roles, 'membership': 'edge:link'}
        self.reject('organization.Join', {**self.roles, 'actor': self.org})
        self.reject('organization.Join', {**edge, 'organization': JOB})
        self.act('organization.Join', self.roles)
        self.assertEqual(self.attached[self.org][STAFF]['headcount'], 5)
        self.reject('organization.Join', self.roles)
        self.reject('organization.Join', edge)
        self.act('organization.Leave', self.roles)
        self.assertEqual(self.attached[self.link][MEMBER], {'status': 'former', 'tenure': 9})
        self.assertEqual(self.attached[self.org][STAFF]['headcount'], 4)
        self.reject('organization.Leave', self.roles)
        self.act('organization.Join', edge)
        self.assertEqual(self.attached['edge:link'][MEMBER], {'status': 'active', 'tenure': 1})
        self.act('organization.Leave', edge)
        self.state['graph']['edges']['link']['enabled'] = False
        self.reject('organization.Join', edge)

    def test_no_negative_headcount_or_implicit_resumption(self):
        self.guild(status='active', count=0)
        self.reject('organization.Leave', self.roles)
        self.guild(status='suspended')
        self.reject('organization.Join', self.roles)
        self.reject('organization.Leave', self.roles)

    def test_learning_with_optional_level_rule(self):
        self.setup_state(('progression',), {ACTOR: {XP: {'level': 1, 'xp': 90},
                                                    PRACTICE: {'discipline': '编码', 'mastery': 70}}})
        roles = {'actor': ACTOR}
        self.reject('progression.LevelUp', roles, xp_per_level=100)
        self.act('progression.Learn', roles, xp=10)
        self.assertEqual(self.attached[ACTOR][XP], {'level': 1, 'xp': 100})
        self.act('progression.LevelUp', roles, xp_per_level=100)
        self.reject('progression.LevelUp', roles, xp_per_level=100)
        self.act('progression.Learn', roles, xp=250, xp_per_level=100, discipline='编码', mastery=30)
        self.assertEqual(self.attached[ACTOR][XP], {'level': 4, 'xp': 350})
        self.assertEqual(self.attached[ACTOR][PRACTICE]['mastery'], 100)
        self.assertEqual(self.state['characters']['hub'], {})

    def test_intimacy_consent_and_aftercare_mount_and_update(self):
        self.setup_state(('intimacy',), {})
        roles = {'actor': ACTOR}
        self.reject('intimacy.SetConsent', roles, state='willing')
        self.act('intimacy.SetConsent', roles, state='willing', scope='测试范围', note='备注')
        self.act('intimacy.SetConsent', roles, state='paused')
        self.assertEqual(self.attached[ACTOR]['intimacy.Consent'],
                         {'state': 'paused', 'scope': '测试范围', 'note': '备注'})
        self.reject('intimacy.SetConsent', roles, state='unknown')
        self.reject('intimacy.SetAftercare', roles, level='light')
        self.act('intimacy.SetAftercare', roles, level='light', state='pending', notes='休息')
        self.act('intimacy.SetAftercare', roles, state='complete')
        self.assertEqual(self.attached[ACTOR]['intimacy.Aftercare'],
                         {'level': 'light', 'state': 'complete', 'notes': '休息'})

    def test_sexuality_actions_validate_limits_and_roll_back(self):
        nodes = {'part': {'type': 'body.Part', 'properties': {'receptive': True}}}
        self.setup_state(('sexuality', 'body'), {
            ACTOR: {
                'sexuality.Arousal': {'arousal': 20, 'pleasure': 10, 'overstimulation': 0},
                'sexuality.Climax': {'phase': 'aroused', 'orgasms': 0},
                'sexuality.Recovery': {'fatigue': 10, 'soreness': 5, 'cooldown': 30},
            },
            'node:part': {
                'sexuality.Dilation': {'current': 5, 'trained': 10, 'elasticity': 50, 'strain': 0},
            },
        }, items=('raw', 'dye', 'a', 'b', 'toy'), nodes=nodes)
        subject = {'subject': ACTOR}
        part = {'subject': 'node:part'}
        self.act('sexuality.Stimulate', subject, arousal=15, pleasure=10)
        self.assertEqual(self.attached[ACTOR]['sexuality.Arousal'],
                         {'arousal': 35, 'pleasure': 20, 'overstimulation': 0})
        self.reject('sexuality.Stimulate', subject, arousal=70)
        self.reject('sexuality.Stimulate', subject, arousal=0)
        self.reject('sexuality.Stimulate', subject, arousal=True)
        self.act('sexuality.RecordClimax', subject)
        self.assertEqual(self.attached[ACTOR]['sexuality.Climax'], {'phase': 'climax', 'orgasms': 1})
        self.reject('sexuality.RecordClimax', subject)
        self.act('sexuality.Recover', subject, minutes=10)
        self.assertEqual(self.attached[ACTOR]['sexuality.Recovery'],
                         {'fatigue': 0, 'soreness': 0, 'cooldown': 20})
        self.act('sexuality.Stretch', part, diameter=8)
        self.reject('sexuality.Stretch', part, diameter=11)
        self.reject('sexuality.Stretch', part, diameter=8)
        self.reject('sexuality.Insert', {'subject': 'node:part', 'object': 'item:missing'}, depth=20, girth=8)
        self.reject('sexuality.Insert', {'subject': ACTOR, 'object': 'item:toy'}, depth=20, girth=8)
        self.act('sexuality.Insert', {'subject': 'node:part', 'object': 'item:toy'}, depth=20, girth=8)
        self.assertEqual(self.attached['node:part']['sexuality.Insertion'],
                         {'object': 'item:toy', 'depth': 20, 'girth': 8, 'state': 'inserted'})
        self.reject('sexuality.Insert', {'subject': 'node:part', 'object': 'item:toy'}, depth=20, girth=8)
        self.act('sexuality.Withdraw', part)
        self.assertEqual(self.attached['node:part'], {'sexuality.Dilation':
                         {'current': 8, 'trained': 10, 'elasticity': 50, 'strain': 0}})
        self.reject('sexuality.Withdraw', part)
        self.setup_state(('sexuality', 'body'), {'node:part': {
            'sexuality.Dilation': {'current': 5, 'trained': 5, 'elasticity': 50, 'strain': 0}}},
            items=('raw', 'dye', 'a', 'b', 'toy'), nodes=nodes)
        self.reject('sexuality.Insert', {'subject': 'node:part', 'object': 'item:toy'}, depth=20, girth=8)

    def test_device_actions_lock_adjust_clean_and_wear(self):
        self.setup_state(('devices',), {
            'item:device': {
                'devices.Chastity': {'state': 'unlocked', 'key_item': 'key', 'keyholder': 'hub'},
                'devices.DeviceControl': {'power': 'battery', 'intensity': 10, 'max_intensity': 50,
                                           'mode': 'manual', 'state': 'stored'},
                'devices.DeviceHygiene': {'state': 'used', 'uses_since_clean': 3, 'note': '待清洁'},
            },
            'item:restraint': {'devices.Restraint': {'kind': 'rope', 'state': 'stored', 'material': 'rope'}},
            'item:toy': {'devices.Insertable': {'kind': 'dildo', 'material': 'silicone', 'girth': 30,
                                                 'length': 150, 'vibration': 'none', 'status': 'stored'}},
        }, items=('key', 'device', 'restraint', 'toy'))
        device = {'actor': ACTOR, 'device': 'item:device'}
        self.act('devices.LockChastity', device)
        self.assertEqual(self.attached['item:device']['devices.Chastity']['state'], 'locked')
        self.reject('devices.LockChastity', device)
        self.act('devices.UnlockChastity', device)
        self.reject('devices.UnlockChastity', device)
        self.reject('devices.LockChastity', {'actor': 'character:guild', 'device': 'item:device'})
        self.act('devices.SetDeviceIntensity', {'device': 'item:device'}, intensity=40)
        self.assertEqual(self.attached['item:device']['devices.DeviceControl']['intensity'], 40)
        self.reject('devices.SetDeviceIntensity', {'device': 'item:device'}, intensity=51)
        self.reject('devices.SetDeviceIntensity', {'device': 'item:device'}, intensity=40)
        self.act('devices.CleanDevice', {'device': 'item:device'})
        self.assertEqual(self.attached['item:device']['devices.DeviceHygiene'],
                         {'state': 'clean', 'uses_since_clean': 0, 'note': '待清洁'})
        self.reject('devices.CleanDevice', {'device': 'item:device'})
        restraint = {'device': 'item:restraint'}
        self.act('devices.ApplyRestraint', restraint)
        self.reject('devices.ApplyRestraint', restraint)
        self.act('devices.RemoveRestraint', restraint)
        self.reject('devices.RemoveRestraint', restraint)
        toy = {'device': 'item:toy'}
        self.act('devices.ApplyInsertable', toy)
        self.reject('devices.ApplyInsertable', toy)
        self.act('devices.RemoveInsertable', toy)
        self.reject('devices.RemoveInsertable', toy)
        self.setup_state(('devices', 'sexuality'), {
            'item:weight': {'devices.Weight': {'kind': 'scrotal', 'mass': 250, 'status': 'stored'}},
            ACTOR: {'sexuality.Scrotum': {'length': 100, 'tension': 10, 'strain': 5, 'load': 100}},
        }, items=('weight',))
        weighted = {'device': 'item:weight', 'target': ACTOR}
        self.act('devices.AttachWeight', weighted)
        self.assertEqual(self.attached[ACTOR]['sexuality.Scrotum']['load'], 350)
        self.assertEqual(self.attached['item:weight']['devices.Weight']['status'], 'applied')
        self.reject('devices.AttachWeight', weighted)
        self.act('devices.RemoveWeight', weighted)
        self.assertEqual(self.attached[ACTOR]['sexuality.Scrotum']['load'], 100)
        self.reject('devices.RemoveWeight', weighted)

    def test_fluids_exposure_and_play_actions(self):
        self.setup_state(('fluids',), {
            ACTOR: {'fluids.FluidDeposit': {'substance': 'semen', 'volume': 10, 'condition': 'fresh'}},
            'character:guild': {'fluids.FluidDeposit': {'substance': 'semen', 'volume': 2,
                                                         'condition': 'fresh'}},
        })
        roles = {'source': ACTOR, 'target': 'character:guild'}
        self.act('fluids.TransferDeposit', roles, amount=4)
        self.assertEqual(self.attached[ACTOR]['fluids.FluidDeposit']['volume'], 6)
        self.assertEqual(self.attached['character:guild']['fluids.FluidDeposit']['volume'], 6)
        self.reject('fluids.TransferDeposit', roles, amount=7)
        self.reject('fluids.TransferDeposit', {'source': ACTOR, 'target': ACTOR}, amount=1)
        self.act('fluids.CleanDeposit', {'owner': 'character:guild'})
        self.assertEqual(self.attached['character:guild']['fluids.FluidDeposit'],
                         {'substance': 'semen', 'volume': 0, 'condition': 'cleaned'})
        self.reject('fluids.CleanDeposit', {'owner': 'character:guild'})
        self.setup_state(('fluids',), {
            ACTOR: {'fluids.FluidDeposit': {'substance': 'semen', 'volume': 5, 'condition': 'fresh'}},
        })
        self.act('fluids.ConsumeDeposit', {'owner': ACTOR}, amount=2)
        self.assertEqual(self.attached[ACTOR]['fluids.FluidDeposit']['volume'], 3)
        self.reject('fluids.ConsumeDeposit', {'owner': ACTOR}, amount=4)
        self.act('fluids.ConsumeDeposit', {'owner': ACTOR}, amount=3)
        self.assertEqual(self.attached[ACTOR]['fluids.FluidDeposit'],
                         {'substance': 'semen', 'volume': 0, 'condition': 'absorbed'})

        self.setup_state(('exposure',), {
            ACTOR: {'exposure.Coverage': {'slot': 'genitals', 'state': 'worn', 'wetness': 10}},
        })
        owner = {'owner': ACTOR}
        self.act('exposure.DisplaceCoverage', owner)
        self.reject('exposure.DisplaceCoverage', owner)
        self.act('exposure.RestoreCoverage', owner)
        self.reject('exposure.RestoreCoverage', owner)
        self.act('exposure.WetCoverage', owner, increase=20)
        self.assertEqual(self.attached[ACTOR]['exposure.Coverage']['wetness'], 30)
        self.reject('exposure.WetCoverage', owner, increase=71)
        visible = {'bulge': 'slight', 'outline': 'none', 'wet_patch': 'none', 'visible_device': 'none'}
        self.act('exposure.SetVisibleState', owner, **visible)
        self.act('exposure.SetVisibleState', owner, outline='obvious')
        self.assertEqual(self.attached[ACTOR]['exposure.VisibleState']['outline'], 'obvious')
        self.reject('exposure.SetVisibleState', owner, outline='invalid')

        self.setup_state(('play',), {ACTOR: {
            'play.EdgePlay': {'kind': 'breath_control', 'state': 'declared', 'scope': '测试',
                              'safe_limit': '低强度', 'stop_signal': '停', 'check_in': '每5分钟',
                              'recovery_plan': '安抚', 'notes': '已确认'},
        }})
        subject = {'subject': ACTOR}
        self.act('play.StartEdgePlay', subject)
        self.assertEqual(self.attached[ACTOR]['play.EdgePlay']['state'], 'active')
        self.reject('play.StartEdgePlay', subject)
        self.act('play.EndEdgePlay', subject)
        self.assertEqual(self.attached[ACTOR]['play.EdgePlay']['state'], 'ended')
        self.reject('play.EndEdgePlay', subject)
        self.setup_state(('play',), {ACTOR: {
            'play.Suspension': {'configuration': 'horizontal', 'points': 4, 'load': 50000,
                                'tension': 30, 'duration': 10, 'state': 'active',
                                'release_plan': '缓慢降下', 'safe_signal': '停'},
        }})
        self.act('play.SetSuspensionTension', subject, tension=40)
        self.assertEqual(self.attached[ACTOR]['play.Suspension']['tension'], 40)
        self.reject('play.SetSuspensionTension', subject, tension=40)
        self.reject('play.SetSuspensionTension', subject, tension=101)

    def test_invalid_practice_cannot_grant_xp_or_levels(self):
        self.setup_state(('progression',), {ACTOR: {XP: {'level': 1, 'xp': 99},
                                                    PRACTICE: {'discipline': '编码', 'mastery': 95}}})
        for params in ({'discipline': '编码', 'mastery': 6}, {'discipline': '解码', 'mastery': 1},
                       {'discipline': '编码'}, {'mastery': 1}, {'xp_per_level': False}, {'level': 10}):
            self.reject('progression.Learn', {'actor': ACTOR}, **{'xp': 10, 'xp_per_level': 100, **params})
        self.reject('progression.Learn', {'actor': 'character:guild'}, xp=10)
        self.reject('progression.Learn', {'actor': ACTOR}, xp=LIMIT)
        self.setup_state((), {})
        self.reject('progression.Learn', {'actor': ACTOR}, xp=10)

    def test_standard_declarative_transforms_and_actions_dispatch(self):
        self.setup_state(('sexuality', 'intimacy'), {
            ACTOR: {
                'sexuality.Arousal': {'arousal': 20, 'pleasure': 10, 'overstimulation': 0},
                'intimacy.Consent': {'state': 'negotiating', 'scope': '测试', 'note': '备注'},
            },
        })
        self.state['rewrites'] = stdlib.rewrites(self.modules)
        transforms.validate(self.state)
        result = transforms.execute(self.state, {
            'id': 'arouse', 'type': 'sexuality.Arouse',
            'roles': {'subject': ACTOR}, 'params': {'amount': 10},
        })
        self.assertEqual(result['type'], 'sexuality.Aroused')
        self.assertEqual(self.attached[ACTOR]['sexuality.Arousal'],
                         {'arousal': 30, 'pleasure': 20, 'overstimulation': 0})
        transforms.execute(self.state, {
            'id': 'consent', 'type': 'intimacy.SetConsentState',
            'roles': {'actor': ACTOR}, 'params': {'state': 'willing'},
        })
        self.assertEqual(self.attached[ACTOR]['intimacy.Consent']['state'], 'willing')
        dispatched = rewriting._dispatch(self.state, {
            'id': 'stimulate', 'type': 'sexuality.Stimulate',
            'roles': {'subject': ACTOR}, 'params': {'arousal': 5},
        })
        self.assertEqual(dispatched['effects'][0]['after'], 35)
        self.assertEqual(self.attached[ACTOR]['sexuality.Arousal']['arousal'], 35)
