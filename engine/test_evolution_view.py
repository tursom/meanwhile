import json
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from domains import evolution, evolution_view
import projection
import scenes
import story
import views
from state import initial


def fixture():
    state = initial()
    actor = 'character:' + state['controlled_id']
    domains = {
        'active': 'sleeper',
        'clocks': {'demo.Day': {'kind': 'native', 'unit': 'min'},
                   'demo.Night': {'kind': 'independent', 'unit': 'tick'}},
        'layers': {'demo.Body': {'space': 'native', 'clock': 'demo.Day'},
                   'demo.Sleep': {'space': 'graph', 'clock': 'demo.Night', 'places': ['demo.Room'],
                                  'movement': {'edges': ['demo.Path']}, 'hearing': {'edges': ['demo.Echo']}}},
        'facets': {'body': {'actor': actor, 'layer': 'demo.Body'},
                   'sleeper': {'actor': actor, 'layer': 'demo.Sleep', 'position': 'node:start'}},
        'graph': {
            'nodes': {key: {'type': 'demo.Room', 'layer': 'demo.Sleep',
                            'properties': {'name': key, 'secret': 'PRIVATE'}}
                      for key in ('start', 'tower', 'behind', 'hidden')},
            'edges': {'a': {'source': 'node:start', 'target': 'node:tower', 'type': 'demo.Path'},
                      'b': {'source': 'node:behind', 'target': 'node:start', 'type': 'demo.Path'},
                      'c': {'source': 'node:start', 'target': 'node:hidden', 'type': 'demo.Echo'},
                      'd': {'source': 'node:start', 'target': 'node:hidden', 'type': 'demo.Path', 'enabled': False}}},
        'actions': {'demo.Move': {'facet': 'sleeper', 'move': True},
                    'demo.Wake': {'facet': 'sleeper', 'switch': 'body'},
                    'demo.Sleep': {'facet': 'body', 'switch': 'sleeper'}},
        'schedule': [{'at': 2, 'to': 'sleeper', 'emit': 'demo.Tide', 'message': 'Water rises',
                      'decision': True, 'choices': ['demo.Wake']}]}
    state['evolution'] = evolution.initialize(state, SimpleNamespace(domains={}, bindings={}),
                                             SimpleNamespace(domains=domains, bindings={}))
    return state


class EvolutionViewTest(unittest.TestCase):
    def setUp(self):
        self.state = fixture()
        self.who = self.state['controlled_id']
        self.rt = self.state['evolution']

    def test_scope_and_directions(self):
        self.assertIsNone(evolution_view.view({}, self.who))
        self.assertIsNone(evolution_view.view(self.state, 'anna'))
        self.rt['jobs'] = {'actions': {
            'demo.Roll': {'layer': 'demo.Sleep', 'clock': 'demo.Night'},
            'demo.Foreign': {'layer': 'demo.Sleep', 'clock': 'demo.Night', 'facet': 'rival'},
            'demo.Auto': {'layer': 'demo.Sleep', 'clock': 'demo.Night', 'automatic': True},
            'demo.Other': {'layer': 'demo.Body', 'clock': 'demo.Day'}}}
        self.rt['inbox'] = {'body': [{'type': 'demo.Sound', 'message': 'PRIVATE', 'at': 0}],
                            'sleeper': [{'type': 'demo.Sound', 'message': 'Bell', 'at': 0, 'source': 'PRIVATE'}]}
        for direction, destinations in [('forward', ['tower']), ('reverse', ['behind']), ('both', ['tower', 'behind'])]:
            self.rt['layers']['demo.Sleep']['movement']['direction'] = direction
            before = deepcopy(self.state)
            scene = scenes.view(self.state, self.who)
            self.assertEqual(scene['exits'], {'node:' + key: key for key in destinations})
            self.assertEqual(scene['evolution']['actions'], ['demo.Move', 'demo.Roll', 'demo.Wake'])
            self.assertEqual(scene['evolution']['clocks'], {'demo.Night': 0})
            self.assertNotIn('PRIVATE', json.dumps(scene))
            self.assertIn('Bell', views.render(self.state))
            self.assertEqual(self.state, before)

    def test_control_only_selects_me_and_cannot_borrow_other_inbox(self):
        self.rt['facets']['rival'] = dict(actor='character:anna', layer='demo.Sleep', position='node:tower')
        self.rt['inbox']['sleeper'] = [dict(type='demo.Secret', at=0, message='private')]
        evolution.control(self.rt, 'anna')
        self.assertIsNone(evolution_view.view(self.state, 'anna'))
        self.state['controlled_id'] = 'anna'
        local = evolution_view.view(self.state, 'anna')
        self.assertEqual((local['facet'], local['inbox'], local['actions']), ('rival', [], []))
        self.assertIsNone(evolution_view.view(self.state, self.who))
        evolution.control(self.rt, self.who)
        self.assertEqual(self.rt['active'], 'body')

    def test_private_labels_stale_exits_and_wrong_owner(self):
        graph = self.rt['graph']
        graph['node_types']['demo.Room'] = {'fields': {'name': {'audience': 'private'}}}
        graph['nodes']['tower']['generation'] = 2
        graph['edges']['a']['target_generation'] = 1
        local = evolution_view.view(self.state, self.who)
        self.assertEqual((local['name'], local['exits']), ('node:start', {}))
        self.rt['owners']['start'] = 'demo.Day'
        with self.assertRaisesRegex(ValueError, '归属'):
            evolution._bind(self.rt)

    def test_clockless(self):
        self.rt['layers']['demo.Sleep'] = {'space': 'abstract'}
        self.rt['facets']['sleeper']['position'] = 'native'
        local = evolution_view.view(self.state, self.who)
        self.assertEqual(local['clocks'], {})
        self.assertIsNone(local['position'])
        self.assertEqual(projection.panel(self.state), [])

    def context(self, state, node, since=None, previous=None):
        reader = Mock(hot={'$simulation': True}, rules=SimpleNamespace(digest='rules'))
        reader.cognition.return_value = {'memories': ['NATIVE'], 'scope': {'actor': self.who}}
        reader.window.return_value = previous
        if state['evolution']['active'] == 'body':
            reader.hot = {}
        lines = []
        args = SimpleNamespace(keywords='', regenerate=False, since=since)
        with patch.object(story.tree, 'context_scope', return_value='main'), \
                patch.object(story.tree, 'reader', return_value=reader), \
                patch.object(story.tree, 'parent', return_value=node - 1), \
                patch.object(story.tree, 'recent', side_effect=AssertionError('history')):
            result = story.context(None, Path('test.sqlite'), 'main', node, state, reader, 'version', args,
                                   lambda *parts: lines.append(' '.join(parts)))
        if state['evolution']['active'] == 'sleeper':
            reader.cognition.assert_not_called()
        return result, '\n'.join(lines)

    def test_context_delta_and_switch(self):
        self.state['turn'].update(input='PRIVATE', narration='PRIVATE')
        first, text = self.context(self.state, 1)
        self.assertIn('demo.Night', text)
        self.assertNotIn('PRIVATE', text)
        self.assertNotIn('【导演】', text)
        self.assertNotIn('【当前世界书】', text)
        later = deepcopy(self.state)
        later['evolution']['times']['demo.Night'] = 1
        meta, text = self.context(later, 2, first['cursor'], self.state)
        self.assertEqual(meta['mode'], 'delta')
        self.assertEqual(json.loads(text.splitlines()[-1])['changed']['perceptions'][self.who]['evolution']['clocks'],
                         {'demo.Night': 1})
        self.assertNotIn('PRIVATE', text)
        later['evolution']['active'] = 'body'
        later['turn']['evolution_report'] = {'switch': True, 'events': ['PRIVATE']}
        native, text = self.context(later, 3, meta['cursor'])
        self.assertEqual(native['mode'], 'full')
        self.assertIn('NATIVE', text)
        self.assertNotIn('demo.Night', text)
        self.assertNotIn('PRIVATE', text + views.render(later))
        later['evolution']['active'] = 'sleeper'
        again, text = self.context(later, 4, native['cursor'])
        self.assertEqual(again['mode'], 'full')
        self.assertNotIn('NATIVE', text)
        self.assertNotIn('PRIVATE', text + views.render(later))

    def test_preview_reports(self):
        draft = {'input': 'wait', 'narration': 'discarded', 'advance': {'clock': 'demo.Night', 'ticks': 5}}
        with patch.object(story.tree, 'reader', return_value=SimpleNamespace(hot={})):
            for brief in (True, False):
                after, result = story.preview_turn(self.state, draft, db=None, node=0, agent_version='v', brief=brief)
                self.assertEqual(result['evolution_report']['actual_until'], 2)
                self.assertEqual(result['evolution']['actions'], ['demo.Wake'])
                self.assertNotIn('events', result['evolution_report'])
                self.assertNotIn('graph', result)
                self.assertNotIn('PRIVATE', json.dumps(result))
                self.assertNotIn('discarded', views.render(after))
                self.assertIn('Water rises', views.render(after))
                self.assertEqual(self.rt['times']['demo.Night'], 0)
