import unittest

from observation import ObserverContext
import stdlib
import type_modules
from type_system.registry import Package, TypeRegistry
from type_system.sdk import Module


PACKAGES = {raw['id']: raw for raw in stdlib.packages(stdlib.MODULES)}


def snapshot(*modules):
    state = {
        'definitions': type_modules.builtin_definitions(stdlib=modules), 'components': {},
        'characters': {'buyer': {}}, 'items': {'box': {}}, 'scenes': {'shop': {}}, 'relationships': {},
        'graph': {'node_types': {}, 'edge_types': {}, 'nodes': {}, 'edges': {}},
    }
    type_modules.install_graph(state)
    return state


def apply(state, changes):
    type_modules.apply_components(state, changes, [])
    type_modules.validate(state)


class TestStdlibExtras(unittest.TestCase):
    def test_packages_are_self_contained(self):
        self.assertEqual(set(PACKAGES), {'economy', 'inventory', 'equipment', 'cognition', 'perception',
                                        'environment', 'organization', 'progression', 'production', 'sexuality',
                                        'intimacy', 'body', 'devices', 'fluids', 'exposure', 'play',
                                        'reproduction', 'physiology', 'excretion'})
        # The native Local capability requires spatial, independently of the data package.
        data = type_modules.builtin_definitions(stdlib=(*PACKAGES, 'spatial'))
        for name, raw in PACKAGES.items():
            with self.subTest(name=name):
                package = Package.model_validate(raw)
                self.assertEqual(package.id, name)
                self.assertFalse(package.requires)
                block = package.definitions
                for group in ('types', 'properties', 'components'):
                    keys = getattr(block, group).keys()
                    self.assertTrue(keys)
                    self.assertTrue(keys <= data[group].keys())
                for spec in block.types.values():
                    self.assertIn(spec.base.partition('.')[0], {'core', 'std', name})
                for prop in block.properties.values():
                    self.assertIn(prop.type.partition('.')[0], {'core', 'std', name})
                for component in block.components.values():
                    self.assertTrue(set(component.properties.values()) <= block.properties.keys())

    def test_select_attach_update_and_remove(self):
        state = snapshot('progression')
        data = state['definitions']
        self.assertNotIn('production.JobBoard', data['components'])
        self.assertNotIn('economy.price', data['properties'])
        self.assertNotIn('inventory.Quantity', data['types'])
        self.assertEqual(state['components'], {})
        with self.assertRaises(ValueError):
            apply(snapshot('progression'), {'world': {'production.JobBoard': {'phase': 'queued', 'completion': 0}}})
        owner = 'character:buyer'
        key = 'progression.Advancement'
        apply(state, {owner: {key: {'level': 1, 'xp': 0}}})
        apply(state, {owner: {key: {'xp': {'increase': 100}}}})
        self.assertEqual(state['components'][owner][key], {'level': 1, 'xp': 100})
        apply(state, {owner: {key: None}})
        self.assertEqual(state['components'], {})

    def test_all_components_coexist(self):
        state = snapshot(*PACKAGES, 'spatial', 'social')
        state['characters']['guild'] = {}
        state['characters']['other'] = {}
        state['relationships']['buyer->guild'] = {}
        changes = {
            'character:buyer': {
                'economy.Bargaining': {'side': 'buy', 'limit': 40},
                'cognition.Appraisal': {'basis': 'direct', 'confidence': 90},
                'cognition.Recall': {'cue': '徽记', 'clarity': 'partial'},
                'cognition.Workload': {'load': 0},
                'perception.Reading': {'channel': 'sight', 'quality': 'clear'},
                'perception.Telemetry': {'latency': 0},
                'perception.Calibration': {'false_alarm': 3, 'miss': 5},
                'organization.Badge': {'unit': '织造部', 'title': '学徒'},
                'progression.Advancement': {'level': 1, 'xp': 0},
                'progression.Practice': {'discipline': '纺纱', 'mastery': 20},
                'progression.Milestone': {'goal': '织出第一匹布', 'stage': 'active'},
                'body.Profile': {'template': 'world.baseline', 'configuration': 'template',
                                 'summary': '测试身体配置', 'modifications': '无', 'notes': '测试'},
                'sexuality.Arousal': {'arousal': 20, 'pleasure': 10, 'overstimulation': 0},
                'sexuality.Climax': {'phase': 'calm', 'orgasms': 0},
                'sexuality.Erection': {'state': 'flaccid', 'sensitivity': 30},
                'sexuality.Vulva': {'lubrication': 'dry', 'engorgement': 0, 'sensitivity': 30},
                'sexuality.Anus': {'tightness': 'tense', 'sensitivity': 30},
                'sexuality.Chest': {'engorgement': 0, 'sensitivity': 30},
                'sexuality.ArousalSigns': {'flush': 10, 'sweat': 5, 'trembling': 0, 'vocalization': 20},
                'sexuality.Dilation': {'current': 8, 'trained': 12, 'elasticity': 50, 'strain': 0},
                'sexuality.Insertion': {'object': 'item:box', 'depth': 20, 'girth': 8, 'state': 'inserted'},
                'sexuality.Penis': {'girth': 35, 'engorgement': 40, 'urethral_opening': 'closed'},
                'sexuality.Scrotum': {'length': 55, 'tension': 20, 'strain': 5, 'load': 0},
                'sexuality.Recovery': {'fatigue': 5, 'soreness': 0, 'cooldown': 0},
                'sexuality.Clitoris': {'engorgement': 10, 'sensitivity': 40},
                'sexuality.Mouth': {'lubrication': 'wet', 'sensitivity': 40},
                'intimacy.Consent': {'state': 'willing', 'scope': '测试范围', 'note': '测试备注'},
                'intimacy.Boundaries': {'safeword': '停', 'hard_limits': '无', 'soft_limits': '轻',
                                        'aftercare_note': '安抚'},
                'intimacy.Aftercare': {'level': 'light', 'state': 'pending', 'notes': '休息'},
                'intimacy.Subspace': {'depth': 10, 'drop_risk': 5},
            },
            'character:guild': {'organization.Staffing': {'headcount': 30}},
            'character:other': {
                'fluids.FluidDeposit': {'substance': 'semen', 'volume': 3, 'condition': 'fresh'},
                'fluids.FluidReservoir': {'substance': 'semen',
                                          'stored_volume': {'current': 3, 'capacity': 10}},
                'fluids.Leakage': {'substance': 'semen', 'rate': 1},
                'exposure.VisibleState': {'bulge': 'slight', 'outline': 'none', 'wet_patch': 'none',
                                          'visible_device': 'none'},
                'reproduction.Cycle': {'phase': 'follicular', 'fertility': 20, 'contraception': 'barrier'},
                'reproduction.Pregnancy': {'state': 'not_pregnant', 'stage': 0, 'due_in': 0},
                'reproduction.Lactation': {'state': 'none', 'milk': {'current': 0, 'capacity': 100}},
                'exposure.WitnessKnowledge': {'source': 'seen', 'confidence': 80, 'about': '看到轮廓',
                                               'note': '不确定'},
                'exposure.PublicPerformance': {'role': 'performer', 'audience': 12, 'recording': 'video',
                                               'state': 'active', 'consent_note': '参与者同意'},
                'fluids.FluidQuality': {'age': 5, 'temperature': 36, 'viscosity': 'medium',
                                        'contamination': 2, 'visibility': 'faint'},
                'fluids.FluidProduction': {'substance': 'precum', 'rate': 1, 'cooldown': 10, 'trigger': '刺激'},
                'fluids.Cleanup': {'state': 'pending', 'method': '擦拭', 'notes': '稍后清洗'},
                'fluids.Enema': {'solution': '生理盐水', 'volume': 500, 'temperature': 37,
                                 'retention_minutes': 10, 'state': 'prepared'},
                'physiology.Reservoir': {'content': 'semen', 'volume': {'current': 0, 'capacity': 30},
                                         'fill_amount': 1, 'fill_minutes': 180, 'progress_minutes': 0,
                                         'overflowing': False},
                'physiology.Bladder': {'volume': {'current': 0, 'capacity': 300}, 'urine_amount': 1,
                                       'cycle_minutes': 2, 'progress_minutes': 0, 'other_volume': 0,
                                       'other_content': '无', 'overflowing': False},
                'reproduction.Postpartum': {'state': 'recovering', 'recovery': 60, 'bleeding': 'light',
                                            'care': '休息', 'recovery_days': 7},
                'reproduction.ReproductionPlan': {'goal': 'avoid', 'risk_acceptance': 'low',
                                                  'contraception': 'barrier', 'medical_care': '定期检查',
                                                  'notes': '测试计划'},
                'play.ClimaxControl': {'release_plan': 'denied', 'last_kind': 'delayed', 'edge_count': 2,
                                       'denied_count': 1, 'ruined_count': 0, 'forced_count': 0},
                'play.Ejaculation': {'last_volume': 3, 'requested_volume': 5, 'actual_volume': 3,
                                     'force': 'normal', 'state': 'spent'},
                'play.Training': {'kind': 'dilation', 'sessions': 4, 'progress': 40, 'strain': 10, 'cooldown': 30},
                'play.Sensation': {'intensity': 20, 'pain': 5, 'comfort': 60, 'location': '大腿',
                                   'state': 'tingling'},
                'play.BodyMark': {'kind': 'bruise', 'location': '臀部', 'permanence': 'temporary',
                                  'state': 'fresh', 'description': '轻痕'},
                'play.ImpactRecord': {'intensity': 30, 'count': 5, 'location': '臀部', 'pain': 20,
                                      'comfort': 50, 'mark_state': 'redness'},
                'play.ThermalRecord': {'kind': 'wax', 'temperature': 45, 'duration': 3, 'comfort': 60,
                                       'mark_state': 'none'},
                'play.ElectricalPlay': {'intensity': 10, 'safe_limit': 30, 'electrode_places': '大腿',
                                        'state': 'idle'},
                'play.EdgePlay': {'kind': 'breath_control', 'state': 'declared', 'scope': '测试范围',
                                  'safe_limit': '低强度', 'stop_signal': '停', 'check_in': '每5分钟',
                                  'recovery_plan': '安抚', 'notes': '已确认'},
                'play.SensoryDeprivation': {'sight': 'blocked', 'sound': 'reduced', 'touch': 'open',
                                            'speech': 'blocked', 'mobility': 'limited', 'state': 'active',
                                            'safe_signal': '握住左手', 'duration': 10},
                'play.Suspension': {'configuration': 'horizontal', 'points': 4, 'load': 65000,
                                    'tension': 30, 'duration': 5, 'state': 'planned',
                                    'release_plan': '缓降', 'safe_signal': '举手'},
                'play.Hypnosis': {'depth': 20, 'suggestibility': 50, 'anchor': '响指', 'exit_signal': '醒来',
                                  'state': 'negotiating', 'post_state': 'calm', 'notes': '仅测试'},
                'play.Roleplay': {'kind': 'authority', 'state': 'active', 'in_role_limits': '不涉及真实撤权',
                                  'real_withdrawal_signal': '叫真名', 'consent_note': '双方成年'},
                'excretion.Bowel': {'current': 0, 'capacity': 200, 'fill_amount': 5, 'cycle_minutes': 60,
                                    'progress_minutes': 0, 'urgency': 0, 'consistency': 'formed',
                                    'overflowing': False, 'produced': 0, 'expelled': 0, 'leaked': 0},
            },
            'relationship:buyer->guild': {
                'organization.Membership': {'status': 'active', 'tenure': 0},
                'intimacy.PowerExchange': {'dynamic': 'dom_sub', 'protocol': 'standard', 'state': 'active'},
                'intimacy.RelationshipStructure': {'structure': 'open', 'exclusivity': 'limited',
                                                    'state': 'active', 'agreement': '测试约定'},
                'intimacy.RiskAgreement': {'risk_level': 'moderate', 'scope': '测试范围',
                                            'consent': 'confirmed', 'safe_limit': '低', 'stop_signal': '停',
                                            'recovery_plan': '安抚', 'state': 'active'},
            },
            'item:box': {
                'economy.PriceTag': {'price': 50, 'pricing': 'negotiable'},
                'economy.Promotion': {'discount': 20},
                'inventory.Package': {'mass': '1.125', 'volume': '10'},
                'inventory.Container': {'load_limit': '5', 'capacity': '8.5'},
                'inventory.Lot': {'quantity': 1},
                'inventory.Seal': {'seal': 'intact'},
                'equipment.Cut': {'slot': 'back', 'layer': 'outer'},
                'equipment.Exterior': {'wear': 'pristine'},
                'equipment.Condition': {'durability': {'current': 12, 'capacity': 12}},
                'devices.Restraint': {'kind': 'rope', 'state': 'stored', 'material': 'rope'},
                'devices.Insertable': {'kind': 'dildo', 'material': 'silicone', 'girth': 30, 'length': 150,
                                       'vibration': 'none', 'status': 'stored'},
                'devices.Chastity': {'state': 'locked', 'key_item': 'box', 'keyholder': 'buyer'},
                'devices.Weight': {'kind': 'scrotal', 'mass': 250, 'status': 'stored'},
                'devices.ImpactTool': {'kind': 'paddle', 'material': 'wood', 'length': 300},
                'devices.ThermalTool': {'kind': 'wax', 'temperature': 45},
                'fluids.FluidBatch': {'substance': 'semen', 'volume': 3, 'condition': 'fresh'},
                'exposure.Coverage': {'slot': 'genitals', 'state': 'worn', 'wetness': 10},
                'devices.DeviceControl': {'power': 'battery', 'intensity': 20, 'max_intensity': 60,
                                           'mode': 'pulsed', 'state': 'active'},
                'devices.DeviceSafety': {'safe_limit': 50, 'max_duration': 15, 'stop_condition': '麻木',
                                          'state': 'ready'},
                'devices.DeviceHygiene': {'state': 'used', 'uses_since_clean': 2, 'note': '待清洁'},
                'devices.SensationTool': {'kind': 'electrical', 'material': 'rubber', 'intensity': 10,
                                           'max_intensity': 30, 'state': 'active'},
                'devices.Catheter': {'kind': 'straight', 'size': 4, 'balloon_volume': 0, 'drainage': 'open',
                                      'state': 'stored'},
                'devices.Receptacle': {'kind': 'neutral', 'material': 'silicone', 'depth': 150, 'girth': 40},
                'devices.Coupling': {'ends': 2, 'state': 'unlocked', 'span': 0, 'flexibility': 'rigid',
                                     'max_extension': 0, 'through': False, 'channel_state': 'blocked',
                                     'pressure': 0, 'max_pressure': 80, 'a_min_girth': 20,
                                     'a_max_girth': 50, 'a_length': 30, 'b_min_girth': 20,
                                     'b_max_girth': 50, 'b_length': 30, 'key_item': 'box',
                                     'keyholder': 'buyer'},
                'excretion.Stool': {'kind': 'feces', 'amount': 5, 'consistency': 'formed',
                                    'condition': 'fresh', 'notes': '测试'},
                'excretion.Residue': {'kind': 'feces', 'amount': 5, 'consistency': 'formed',
                                      'condition': 'fresh', 'notes': '测试'},
            },
            'scene:shop': {
                'environment.Wind': {'origin': 'NE', 'speed': '2.5'},
                'environment.Visibility': {'distance': 80},
                'environment.Ground': {'surface': 'wet'},
                'production.Specification': {'batch_size': 2, 'cycle': 30},
                'production.JobBoard': {'phase': 'running', 'completion': 50},
                'production.Inspection': {'verdict': 'pending'},
                'exposure.ExposureContext': {'publicness': 'semi_public', 'lighting': 'dim', 'crowd': 12,
                                              'recording': 'none', 'privacy_expectation': 'medium'},
                'play.GroupScene': {'kind': 'group', 'state': 'planned', 'audience': 2, 'recording': 'none',
                                     'consent_note': '测试同意'},
            },
        }
        changes['character:guild'].update({
            key: {field: 0 for field in PACKAGES['fluids']['definitions']['components'][key]['properties']}
            for key in PACKAGES['fluids']['definitions']['components'] if key.endswith('Account')
        })
        changes['character:guild'].update({
            'intimacy.PartUsage': {'uses': 1},
            'sexuality.Stimulation': {'intensity': 10},
            'fluids.Secretion': {'substance': 'precum', 'baseline_rate': 1, 'response': 2,
                                 'threshold': 50, 'burst': 1, 'burst_response': 1, 'max_bolus': 5,
                                 'max_rate': 20, 'cooldown_minutes': 5, 'cooldown_remaining': 0,
                                 'progress': 0, 'outlet': 'self'},
            'devices.ToyAttachment': {'device': 'box', 'end': 'a', 'mode': 'inserted'},
        })
        apply(state, changes)
        expected = {key for raw in PACKAGES.values() for key in raw['definitions']['components']}
        self.assertEqual({key for attached in state['components'].values() for key in attached}, expected)
        self.assertEqual(state['characters']['buyer'], {})
        self.assertEqual(state['characters']['other'], {})

    def test_invalid_component_values_and_owners(self):
        cases = [
            ('item:box', 'economy.PriceTag', {'price': -1, 'pricing': 'fixed'}),
            ('item:box', 'inventory.Package', {'mass': '1.1234', 'volume': '1'}),
            ('item:box', 'equipment.Condition', {'durability': {'current': 11, 'capacity': 10}}),
            ('character:buyer', 'cognition.Appraisal', {'basis': 'reported', 'confidence': 101}),
            ('character:buyer', 'perception.Telemetry', {'latency': True}),
            ('scene:shop', 'environment.Wind', {'origin': 'east', 'speed': '1.2'}),
            ('scene:shop', 'environment.Wind', {'origin': 'E', 'speed': 1.2}),
            ('character:buyer', 'organization.Membership', {'status': 'active', 'tenure': 0}),
            ('character:buyer', 'progression.Advancement', {'level': 0, 'xp': 1}),
            ('world', 'progression.Advancement', {'level': 1, 'xp': 1}),
            ('world', 'production.JobBoard', {'phase': 'running'}),
            ('character:buyer', 'sexuality.Dilation',
             {'current': -1, 'trained': 12, 'elasticity': 50, 'strain': 0}),
            ('character:buyer', 'sexuality.Insertion',
             {'object': 5, 'depth': 20, 'girth': 8, 'state': 'inserted'}),
            ('character:buyer', 'fluids.FluidBatch',
             {'substance': 'semen', 'volume': -1, 'condition': 'fresh'}),
            ('item:box', 'devices.Chastity',
             {'state': 'locked', 'key_item': 'missing', 'keyholder': 'buyer'}),
            ('relationship:buyer->guild', 'intimacy.Consent',
             {'state': 'willing', 'scope': 'x', 'note': 'y'}),
            ('character:buyer', 'play.Ejaculation',
             {'last_volume': -1, 'requested_volume': 1, 'actual_volume': 0, 'force': 'none',
              'state': 'idle'}),
            ('character:buyer', 'play.EdgePlay',
             {'kind': 'unknown', 'state': 'declared', 'scope': 'x', 'safe_limit': 'x',
              'stop_signal': 'x', 'check_in': 'x', 'recovery_plan': 'x', 'notes': 'x'}),
            ('scene:shop', 'exposure.ExposureContext',
             {'publicness': 'secret', 'lighting': 'dim', 'crowd': 1, 'recording': 'none',
              'privacy_expectation': 'medium'}),
            ('item:box', 'devices.Catheter',
             {'kind': 'straight', 'size': -1, 'balloon_volume': 0, 'drainage': 'open',
              'state': 'stored'}),
            ('item:box', 'devices.Receptacle',
             {'kind': 'neutral', 'material': 'silicone', 'depth': -1, 'girth': 40}),
            ('character:buyer', 'body.Profile',
             {'template': 'baseline', 'configuration': 'unknown', 'summary': '测试',
              'modifications': '无', 'notes': '测试'}),
        ]
        for owner, key, values in cases:
            state = snapshot(*PACKAGES, 'spatial')
            with self.subTest(key=key, values=values), self.assertRaises(ValueError):
                apply(state, {owner: {key: values}})

    def test_sexuality_private_state_and_updates(self):
        state = snapshot('sexuality', 'spatial', 'perception')
        state['scenes']['shop'] = {'name': '店铺', 'facilities': {}}
        for who in ('owner', 'witness'):
            state['characters'][who] = {'profile': {'identity': {'name': who}}, 'spatial': {'scene': 'shop'},
                                        'capabilities': ['spatial.Located', 'perception.Local']}
        owner = 'character:owner'
        apply(state, {owner: {
            'sexuality.Arousal': {'arousal': 20, 'pleasure': 10, 'overstimulation': 0},
            'sexuality.Climax': {'phase': 'calm', 'orgasms': 0},
            'sexuality.Erection': {'state': 'flaccid', 'sensitivity': 30},
            'sexuality.Vulva': {'lubrication': 'dry', 'engorgement': 0, 'sensitivity': 30},
            'sexuality.Anus': {'tightness': 'tense', 'sensitivity': 30},
            'sexuality.Chest': {'engorgement': 0, 'sensitivity': 30},
        }})
        apply(state, {owner: {
            'sexuality.Arousal': {'arousal': {'increase': 25}, 'pleasure': {'increase': 15}},
            'sexuality.Climax': {'phase': 'aroused', 'orgasms': {'increase': 1}},
            'sexuality.Erection': {'state': 'partial', 'sensitivity': {'increase': 10}},
            'sexuality.Vulva': {'lubrication': 'damp', 'engorgement': {'increase': 20}},
            'sexuality.Anus': {'tightness': 'relaxed', 'sensitivity': {'increase': 5}},
            'sexuality.Chest': {'engorgement': {'increase': 15}, 'sensitivity': {'increase': 10}},
        }})
        values = state['components'][owner]
        self.assertEqual(values['sexuality.Arousal'], {'arousal': 45, 'pleasure': 25, 'overstimulation': 0})
        self.assertEqual(values['sexuality.Climax'], {'phase': 'aroused', 'orgasms': 1})
        self.assertEqual(values['sexuality.Erection'], {'state': 'partial', 'sensitivity': 40})
        self.assertEqual(values['sexuality.Vulva'], {'lubrication': 'damp', 'engorgement': 20, 'sensitivity': 30})
        self.assertEqual(values['sexuality.Anus'], {'tightness': 'relaxed', 'sensitivity': 35})
        self.assertEqual(values['sexuality.Chest'], {'engorgement': 15, 'sensitivity': 40})

        fields = {
            'sexuality.Arousal': {'arousal', 'pleasure', 'overstimulation'},
            'sexuality.Climax': {'phase', 'orgasms'},
            'sexuality.Erection': {'state', 'sensitivity'},
            'sexuality.Vulva': {'lubrication', 'engorgement', 'sensitivity'},
            'sexuality.Anus': {'tightness', 'sensitivity'},
            'sexuality.Chest': {'engorgement', 'sensitivity'},
        }
        expected = {f'{key}.{field}' for key, names in fields.items() for field in names}
        self.assertEqual({p.key for p, _ in ObserverContext(state, 'owner').visible(owner)}, expected)
        self.assertEqual({p.key for p, _ in ObserverContext(state, 'witness').visible(owner)}, set())

        for invalid in [
            {'sexuality.Arousal': {'arousal': 10, 'pleasure': 10}},
            {'sexuality.Climax': {'phase': 'calm', 'orgasms': -1}},
            {'sexuality.Erection': {'state': 'hard', 'sensitivity': 10}},
            {'sexuality.Vulva': {'lubrication': 'wet', 'engorgement': 101, 'sensitivity': 10}},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                apply(snapshot('sexuality'), {'character:buyer': invalid})

        apply(state, {owner: {'sexuality.Erection': None}})
        self.assertNotIn('sexuality.Erection', state['components'][owner])

    def test_set_only_quotes_and_bounded_durability(self):
        state = snapshot('economy', 'equipment', 'inventory')
        apply(state, {'item:box': {
            'economy.PriceTag': {'price': 8, 'pricing': 'fixed'},
            'inventory.Package': {'mass': '0.125', 'volume': '1'},
            'equipment.Condition': {'durability': {'current': 6, 'capacity': 10}},
        }})
        apply(state, {'item:box': {'economy.PriceTag': {'price': 0},
                                   'equipment.Condition': {'durability': {'decrease': 6}}}})
        values = state['components']['item:box']
        self.assertEqual(values['economy.PriceTag']['price'], 0)
        self.assertEqual(values['equipment.Condition']['durability'], {'current': 0, 'capacity': 10})
        for patch in ({'economy.PriceTag': {'price': {'increase': 1}}},
                      {'equipment.Condition': {'durability': {'decrease': 1}}}):
            with self.assertRaises(ValueError):
                apply(state, {'item:box': patch})

    def test_observers_see_badge_not_private_assessments_or_internal_counts(self):
        state = snapshot('cognition', 'organization', 'perception', 'spatial', 'social')
        state['scenes']['shop'] = {'name': '店铺', 'facilities': {}}
        for who in ('buyer', 'clerk', 'witness'):
            state['characters'][who] = {'profile': {'identity': {'name': who}}, 'spatial': {'scene': 'shop'},
                                        'capabilities': ['spatial.Located', 'perception.Local', 'social.Relations']}
        state['relationships']['buyer->clerk'] = {}
        person, link = 'character:buyer', 'relationship:buyer->clerk'
        apply(state, {person: {
            'organization.Badge': {'unit': '工坊', 'title': '学徒'},
            'organization.Staffing': {'headcount': 8},
            'cognition.Appraisal': {'basis': 'inferred', 'confidence': 70},
            'perception.Reading': {'channel': 'sound', 'quality': 'faint'},
        }, link: {'organization.Membership': {'status': 'active', 'tenure': 0}}})

        def visible(who, owner):
            return {p.key for p, _ in ObserverContext(state, who).visible(owner)}

        badge = {'organization.Badge.unit', 'organization.Badge.title'}
        self.assertEqual(visible('clerk', person), badge)
        self.assertEqual(visible('buyer', person), badge | {
            'cognition.Appraisal.basis', 'cognition.Appraisal.confidence',
            'perception.Reading.channel', 'perception.Reading.quality'})
        for who in ('buyer', 'clerk'):
            self.assertEqual(visible(who, link), {'organization.Membership.status', 'organization.Membership.tenure'})
        self.assertFalse(visible('witness', link))

    def test_extra_domains_keep_private_state_and_visible_exposure_separate(self):
        state = snapshot('intimacy', 'fluids', 'exposure', 'reproduction', 'play', 'spatial', 'perception',
                         'social')
        state['scenes']['shop'] = {'name': '店铺', 'facilities': {}}
        for who in ('buyer', 'clerk', 'witness'):
            state['characters'][who] = {'profile': {'identity': {'name': who}},
                                        'spatial': {'scene': 'shop'},
                                        'capabilities': ['spatial.Located', 'perception.Local', 'social.Relations']}
        state['relationships']['buyer->clerk'] = {}
        person, link = 'character:buyer', 'relationship:buyer->clerk'
        apply(state, {person: {
            'intimacy.Consent': {'state': 'willing', 'scope': '测试范围', 'note': '待核对'},
            'fluids.FluidReservoir': {'substance': 'semen',
                                      'stored_volume': {'current': 3, 'capacity': 10}},
            'reproduction.Cycle': {'phase': 'follicular', 'fertility': 20, 'contraception': 'barrier'},
            'exposure.VisibleState': {'bulge': 'slight', 'outline': 'none', 'wet_patch': 'none',
                                      'visible_device': 'none'},
            'exposure.WitnessKnowledge': {'source': 'seen', 'confidence': 80, 'about': '轮廓',
                                           'note': '猜测'},
            'play.Roleplay': {'kind': 'authority', 'state': 'active', 'in_role_limits': '测试',
                              'real_withdrawal_signal': '真名', 'consent_note': '同意'},
        }, link: {'intimacy.PowerExchange': {'dynamic': 'dom_sub', 'protocol': 'standard', 'state': 'active'}}})

        def visible(who, owner):
            return {p.key for p, _ in ObserverContext(state, who).visible(owner)}

        exposure = {'exposure.VisibleState.bulge', 'exposure.VisibleState.outline',
                    'exposure.VisibleState.wet_patch', 'exposure.VisibleState.visible_device'}
        private = {'intimacy.Consent.state', 'intimacy.Consent.scope', 'intimacy.Consent.note',
                   'fluids.FluidReservoir.substance', 'fluids.FluidReservoir.stored_volume',
                   'reproduction.Cycle.phase', 'reproduction.Cycle.fertility',
                   'reproduction.Cycle.contraception',
                   'exposure.WitnessKnowledge.source', 'exposure.WitnessKnowledge.confidence',
                   'exposure.WitnessKnowledge.about', 'exposure.WitnessKnowledge.note',
                   'play.Roleplay.kind', 'play.Roleplay.state', 'play.Roleplay.in_role_limits',
                   'play.Roleplay.real_withdrawal_signal', 'play.Roleplay.consent_note'}
        self.assertEqual(visible('clerk', person), exposure)
        self.assertEqual(visible('buyer', person), exposure | private)
        exchange = {'intimacy.PowerExchange.dynamic', 'intimacy.PowerExchange.protocol',
                    'intimacy.PowerExchange.state'}
        for who in ('buyer', 'clerk'):
            self.assertEqual(visible(who, link), exchange)
        self.assertFalse(visible('witness', link))

    def test_body_model_separates_profile_parts_and_explicit_status(self):
        state = snapshot('body')
        apply(state, {'character:buyer': {'body.Profile': {
            'template': 'world.baseline', 'configuration': 'custom', 'summary': '自定义身体配置',
            'modifications': '假体', 'notes': '测试'}}})
        self.assertEqual(state['components']['character:buyer']['body.Profile']['configuration'], 'custom')

        definitions = state['definitions']
        self.assertIn('body.Part', definitions['nodes'])
        self.assertEqual(definitions['nodes']['body.Part']['role'], 'part')
        self.assertIn('body.PartStatus', definitions['nodes'])
        self.assertIn('body.Declares', definitions['edges'])
        part = definitions['nodes']['body.Part']
        for ref in ('kind', 'label', 'presence', 'penetrative', 'receptive', 'lubricating',
                    'gestational', 'erogenous', 'note'):
            self.assertIn(ref, part['properties'])
        presence = definitions['properties'][part['properties']['presence']]
        self.assertEqual(presence['type'], 'body.PartPresence')
        edge = definitions['edges']['body.Declares']
        self.assertEqual(edge['target'], 'body.PartStatus')
        self.assertIn('body.PartPresence', definitions['types'])
        probe = Module('slotprobe', '1.0.0', requires={'body': PACKAGES['body']['version']})
        probe.node('Body', slots={'mouth': {'label': '口', 'accepts': ['body.Part']}})
        installed = TypeRegistry(state['definitions']).install([Package.model_validate(probe.compile())])
        self.assertEqual(installed['nodes']['slotprobe.Body']['slots']['mouth']['accepts'], ['body.Part'])

    def test_sdk_consumer_reuses_standard_property_and_type(self):
        m = Module('workshop', '1.0.0', requires={'production': PACKAGES['production']['version']})
        progress = m.property('progress', 'production.Completion', '内部进度', audience='hidden')
        m.component('Order', phase='production.phase', progress=progress)
        package = Package.model_validate(m.compile())
        with self.assertRaises(ValueError):
            TypeRegistry(snapshot()['definitions']).install([package])
        state = snapshot('production')
        TypeRegistry(state['definitions']).install([package])
        apply(state, {'world': {'workshop.Order': {'phase': 'running', 'progress': 35}}})
