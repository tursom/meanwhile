import unittest

from observation import ObserverContext
from projection import panel, turn_projection
from properties import properties
from scenes import view
from state import advance, initial, switch_control
from story import context_facts
from test_type_modules import turn
from native_db import temporary
import timeline as tree
from type_modules import builtin_definitions
import views


class ObservationTest(unittest.TestCase):
    def test_public_reference_does_not_grant_visibility(self):
        def person(name, inventory):
            return {'profile': {'identity': {'name': name}}, 'spatial': {'scene': 'hall'},
                    'capabilities': ['perception.Local', 'spatial.Located', 'inventory.Carrier'], 'inventory': inventory}

        ticket = {'type': 'core.ItemRef', 'value': 'bag', 'label': '凭据', 'audience': 'public',
                  'importance': 'critical', 'remaining_minutes': None}
        state = {'definitions': builtin_definitions(), 'components': {}, 'relationships': {},
                 'graph': {'nodes': {}, 'edges': {}}, 'items': {'bag': {'name': '书包', 'location': None}},
                 'characters': {'owner': person('持有人', ['bag']), 'other': person('旁观者', [])},
                 'scenes': {'hall': {'name': '大厅', 'facilities': {}, 'extensions': {'ticket': ticket}}}}
        owner, other = (ObserverContext(state, who) for who in ('owner', 'other'))
        self.assertEqual(list(other.visible('scene:hall')), [])
        self.assertEqual(other.scene_extensions('hall'), {})
        self.assertEqual(owner.scene_extensions('hall'), {'ticket': 'bag'})
        self.assertEqual(owner.scene_extensions('remote'), {})
        self.assertEqual([v for _, v in owner.visible('scene:hall')], ['书包'])

    def assert_scene_keys(self, state, who, expected):
        scene = view(state, who)
        owner = 'scene:' + scene['scene']
        self.assertEqual(set(scene['extensions']), expected)
        rows = [row for row in panel(state, observer=who) if row['owner'] == owner]
        self.assertEqual({r['key'] for r in rows}, expected)
        _, _, fields = turn_projection({**state, 'controlled_id': who})
        self.assertEqual({key for ref, key in fields if ref == owner}, expected)
        return {r['key']: r['value'] for r in rows}

    def test_observer_specific_scene_references_and_history(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, initial(seed=1))
        field = {'type': 'core.ItemRef', 'audience': 'observable', 'label': '行李凭证', 'importance': 'critical'}
        refs = {'ticket': dict(field, value='suitcase'), 'lost': dict(field, value='remote', audience='public'),
                'concealed': dict(field, value='note'), 'omitted': dict(field, value='box', importance='none'),
                'found': dict(field, value='box', label='发现')}
        node = tree.play(db, turn(changes={
            'scenes': {'street': {'extensions': refs}},
            'items': {'box': {'name': '木箱'}, 'note': {'name': '便笺', 'location': {'target': 'box', 'relation': 'inside'}},
                      'remote': {'name': '远方钥匙', 'location': {'scene': 'cafe', 'relation': 'at'}}}}))
        reader = tree.reader(db, node)
        state = reader.window(context=True)
        perceptions = context_facts(state, reader)[0]['perceptions']
        self.assertEqual(perceptions['anna']['extensions'], {'found': 'box'})
        self.assertEqual(perceptions['tursom']['extensions'], {'found': 'box', 'ticket': 'suitcase'})
        self.assertEqual(self.assert_scene_keys(state, 'anna', {'found'}), {'found': '木箱'})
        self.assertEqual(self.assert_scene_keys(state, 'tursom', {'found', 'ticket'})['ticket'], '行李箱')
        self.assertIn('行李凭证', views.render(state))
        self.assertNotIn('行李凭证', views.render(switch_control(state, 'anna')))
        self.assertEqual({p.key for p in properties(state, 'scene:street')}, refs.keys())
        dropped = tree.play(db, turn(changes={'characters': {'tursom': {'inventory': []}}}))
        self.assert_scene_keys(tree.window(db, dropped), 'anna', {'found', 'ticket'})
        tree.mark(db, '支线', node, branch=True)
        self.assert_scene_keys(tree.window(db, tree.play(db, turn())), 'anna', {'found'})
        self.assert_scene_keys(tree.load(db, node), 'anna', {'found'})

    def test_reference_types_and_sources_share_target_filter(self):
        definitions = {
            'types': {'local.Ticket': {'base': 'core.ItemRef'}},
            'properties': {'local.ticket': {'type': 'local.Ticket', 'label': '凭证', 'audience': 'public'},
                           'local.place': {'type': 'spatial.SceneRef', 'label': '去处', 'audience': 'observable'}},
            'components': {'local.Bag': {'properties': {'tag': 'local.ticket'}}},
            'nodes': {'local.Log': {'properties': {'object': 'local.ticket'}}},
        }
        refs = {'voucher': {'property': 'local.ticket', 'value': 'suitcase'},
                'destination': {'property': 'local.place', 'value': 'cafe'},
                'sender': {'type': 'core.CharacterRef', 'value': 'tursom', 'label': '寄件人', 'audience': 'public'}}
        state = advance(initial(), turn(definitions=definitions, changes={'scenes': {'street': {'extensions': refs}}},
            components={'world': {'local.Bag': {'tag': 'suitcase'}}},
            graph={'nodes': {'log': {'type': 'local.Log', 'properties': {'object': 'suitcase'}}}}))
        self.assert_scene_keys(state, 'anna', {'sender'})
        self.assert_scene_keys(state, 'tursom', {'voucher', 'sender'})
        for who, expected in [('anna', set()), ('tursom', {'voucher', 'local.Bag.tag', 'object'})]:
            rows = panel(state, observer=who)
            self.assertEqual({r['key'] for r in rows if r['label'] == '凭证'}, expected)
        moved = advance(state, turn(routes={'tursom': ['cafe']}))
        self.assert_scene_keys(moved, 'anna', set())

    def test_native_and_dynamic_properties_are_interchangeable(self):
        state = advance(initial(), turn(
            definitions={'properties': {'local.price': {'type': 'std.Money', 'label': '标价', 'audience': 'observable'}},
                         'components': {'local.Label': {'properties': {'description': 'core.pose', 'price': 'local.price'}}}},
            components={'character:tursom': {'local.Label': {'description': '挂在胸前', 'price': 3600}}}))
        rows = {r['key']: r for r in panel(state, observer='anna') if r['owner'] == 'character:tursom'}
        self.assertNotIn('cash', rows)
        self.assertIn('3,600', rows['local.Label.price']['value'])
        self.assertEqual(rows['local.Label.price']['style'], 'amount')
        for key in ('importance', 'label'):
            self.assertEqual(rows['local.Label.description'][key], rows['pose'][key])
        self.assertNotIn('spatial.scene', {p.key for p in properties(state, 'character:tursom')})
