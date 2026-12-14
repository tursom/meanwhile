import unittest

from properties import properties
from projection import panel
from state import advance, initial, switch_control
from test_worldgraph import charged, turn


def keys(state, **options):
    return {(row['owner'], row['key']) for row in panel(state, **options)}


class ProjectionTest(unittest.TestCase):
    def test_social_properties_are_directional_and_labelled(self):
        pair = 'anna->tursom'
        values = {'respect': 80, 'fear': 40, 'address_form': 'title', 'interaction_stance': 'guarded'}
        state = advance(initial(), {**turn(), 'changes': {'relationships': {pair: values}}})
        owner = 'relationship:' + pair
        rows = {r['key']: r['value'] for r in panel(state, observer='anna') if r['owner'] == owner}
        self.assertEqual(rows['address_form'], '头衔')
        self.assertEqual(rows['interaction_stance'], '戒备')
        self.assertIn('80/100', rows['respect'])
        self.assertIn('40/100', rows['fear'])
        self.assertFalse({(owner, key) for key in values} & keys(state, observer='tursom'))
        for patch in ({'respect': 101}, {'fear': -1}, {'address_form': 'guarded'}, {'interaction_stance': 'title'}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                advance(state, {**turn(), 'changes': {'relationships': {pair: patch}}})

    def test_endpoints_and_disabled_links(self):
        data = charged()
        data['edges']['slow']['enabled'] = False
        fields = data['edge_types']['graph.Resonance']['fields']
        fields['name']['audience'] = 'target'
        state = advance(initial(story_id='herbalist'), turn(data))
        view = keys(state)
        self.assertIn(('edge:fast', 'rate'), view)
        self.assertNotIn(('edge:slow', 'rate'), view)
        self.assertIn(('node:gem', 'energy'), view)
        self.assertNotIn(('node:gem', 'balance'), view)
        self.assertNotIn(('edge:sense', 'name'), view)
        other = switch_control(state, 'keeper')
        self.assertEqual(panel(other), panel(state, observer='keeper'))
        self.assertIn(('edge:sense', 'name'), keys(other))
        self.assertNotIn(('edge:fast', 'rate'), keys(other))
        data['edges']['fast']['enabled'] = False
        disconnected = advance(state, turn({'edges': data['edges']}))
        self.assertNotIn(('node:gem', 'energy'), keys(disconnected))
        self.assertEqual({p.key: p.value for p in properties(state, 'edge:fast')}, {'rate': 100, 'load': 98})

    def test_resource_lifecycle_and_visibility(self):
        state = initial()
        mana = {'label': '魔力', 'type': 'std.Resource', 'value': 15, 'capacity': 20, 'audience': 'self',
                'importance': 'low', 'lifecycle': {'policy': 'temporary', 'minutes': 5}}
        def edit(value, minutes=0):
            return {**turn(minutes=minutes), 'changes': {'characters': {'anna': {'extensions': {'mana': value}}}}}
        for bad in [dict(mana, value=21), dict(mana, audience='source'), dict(mana, visible=True)]:
            with self.assertRaises(ValueError):
                advance(state, edit(bad))
        state = advance(state, edit(mana))
        key = 'character:anna', 'mana'
        self.assertNotIn(key, keys(state))
        self.assertIn(key, keys(state, observer='anna'))
        self.assertNotIn(key, keys(state, observer='anna', brief=True))
        state = advance(state, edit({'importance': 'critical'}))
        state = advance(state, edit({'increase': 5}, 1))
        first = panel(state, observer='anna', brief=True)[0]
        self.assertEqual((first['key'], first['value']), ('mana', '20/20'))
        with self.assertRaises(ValueError):
            advance(state, edit({'increase': 1}))
        self.assertNotIn(key, keys(advance(state, turn(minutes=4)), observer='anna'))

    def test_reference_and_relationship_privacy(self):
        draft = {**turn(), 'changes': {'world': {'extensions': {
            'token': {'type': 'core.ItemRef', 'value': 'suitcase', 'label': '凭证', 'audience': 'public'}}},
            'relationships': {'anna->tursom': {'extensions': {
                'secret': {'type': 'core.Text', 'label': '秘密', 'value': 'x', 'audience': 'source'},
                'message': {'type': 'core.Text', 'label': '消息', 'value': 'y', 'audience': 'target'}}}}}}
        state = advance(initial(), draft)
        me, other = keys(state), keys(state, observer='anna')
        self.assertIn(('world', 'token'), me)
        self.assertNotIn(('world', 'token'), other)
        owner = 'relationship:anna->tursom'
        self.assertEqual({k for o, k in me if o == owner}, {'message'})
        self.assertIn((owner, 'secret'), other)
        self.assertNotIn((owner, 'message'), other)
        self.assertNotIn(('character:anna', 'cash'), me)
        with self.assertRaises(ValueError):
            panel(state, observer='unknown')
