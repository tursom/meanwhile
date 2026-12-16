import json
from pathlib import Path
import unittest
from unittest.mock import patch

import blocks
import generations
import modeling_context as projection
from native_db import temporary
import state
import story
import timeline


def wardrobe():
    root = state.initial(seed=1)
    before = dict(generations.identities(root))
    me, other = (root['characters'][key] for key in ('tursom', 'anna'))
    me['attire'] = {'description': '灰袜', 'foot_mm': {'left': 231, 'right': 254}, 'worn': {
        'left_shoe': {'item': 'old'},
        'shirt': {'garment': {'slot': 'top', 'label': '白衬衫', 'sleeves': True, 'material': 'linen',
                              'fit': 'loose', 'garment_mm': {'chest_inner': 1234}}}}}
    me['inventory'].extend(['old', 'held'])
    other['attire'] = {'worn': {'personal': {'garment': {'slot': 'inner', 'label': 'PRIVATE'}}}}
    other['outfit'] = {}
    other['inventory'].append('theirs')
    shoe = {'label': '拖鞋', 'slot': 'shoes', 'min_mm': 231, 'max_mm': 245, 'size': 'PRIVATE_SIZE'}
    for key, location in [('old', None), ('held', None), ('theirs', None),
                          ('loose', {'scene': 'street', 'relation': 'at'}),
                          ('hidden', {'target': 'loose', 'relation': 'under'}),
                          ('nested', {'target': 'suitcase', 'relation': 'inside'}),
                          ('remote', {'scene': 'cafe', 'relation': 'at'})]:
        garment = dict(shoe, label='PRIVATE') if key in ('theirs', 'hidden', 'nested', 'remote') else shoe
        root['items'][key] = dict(name=key, garment=garment, location=location)
    root['items']['held']['garment'] = dict(shoe, side='right', fastening='closed')
    root['resources']['modeling'] = dict(root['resources']['modeling'], overrides={
        'character:tursom': {'footwear': 'minimal'}, 'item:loose': {'footwear': 'detailed'}})
    generations.advance(root, before)
    return root


class ModelingContextTest(unittest.TestCase):
    def start(self, root):
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        timeline.start(self.db, root)

    def context(self, *args):
        command = story.command_parser().parse_args(['context', *args])
        lines = []
        with patch.object(blocks.View, 'full', side_effect=AssertionError('unexpected full read')):
            meta = story.execute(self.db, Path('test.sqlite'), command,
                                 emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        text = '\n'.join(lines)
        for raw in ('"attire"', '"garment"', 'foot_mm', 'garment_mm', 'min_mm', 'max_mm', 'PRIVATE'):
            self.assertNotIn(raw, text)
        if meta['mode'] == 'delta':
            data = json.loads(lines[-1])
        else:
            data, = [json.loads(line) for line in lines if line.startswith('{') and '"controlled_id"' in line]
        return meta, data

    def test_no_task_without_modeling_or_relevant_data(self):
        root = state.initial(seed=1)
        self.start(root)
        ordinary, data = self.context()
        self.assertNotIn('modeling', data)
        same, delta = self.context('换鞋', '--since', ordinary['cursor'])
        self.assertEqual(same['cursor'], ordinary['cursor'])
        self.assertEqual(delta, {'changed': {}, 'removed': []})
        root = wardrobe()
        del root['resources']['modeling']
        self.start(root)
        self.assertNotIn('modeling', self.context('试穿')[1])

    def test_visible_local_and_held_only(self):
        root = wardrobe()
        for person in root['characters'].values():
            person['gaze'] = None
        root['characters']['anna']['spatial']['scene'] = 'cafe'
        root['characters']['tursom']['capabilities'].append('perception.Network')
        root['characters']['tursom']['observation_sources'] = ['anna']
        self.start(root)
        before = timeline.load(self.db, 0)
        _, data = self.context('换鞋')
        task = data['modeling']
        self.assertEqual(task['actor'], 'character:tursom')
        self.assertIn('clothing.ChangeFootwear', task['actions'])
        self.assertEqual([(r['key'], r['item'], r['side']) for r in task['worn']],
                         [('left_shoe', 'item:old', 'left')])
        self.assertEqual([(r['item'], r['source']) for r in task['available']],
                         [('item:held', 'held'), ('item:loose', 'room')])
        self.assertEqual(task['available'][0]['fastening'], 'closed')
        self.assertNotIn('fit', task['available'][0])
        self.assertEqual(timeline.load(self.db, 0), before)

    def test_same_node_switch_and_clear(self):
        self.start(wardrobe())
        ordinary, data = self.context()
        self.assertNotIn('modeling', data)
        trial, delta = self.context('试穿', '--since', ordinary['cursor'])
        task = delta['changed']['state']['modeling']
        held, loose = task['available']
        self.assertEqual(held['fit'], {'right': {'evidence': 'qualitative', 'result': 'too_small'}})
        self.assertEqual(loose['fit']['left'], {'evidence': 'exact', 'result': 'within_known_limits', 'at_limit': True})
        self.assertEqual(loose['fit']['right']['result'], 'too_small')
        self.assertEqual(task['worn'][1]['fit']['cut'], 'loose')
        _, unchanged = self.context('试穿', '--since', trial['cursor'])
        self.assertEqual(unchanged, {'changed': {}, 'removed': []})
        wash, delta = self.context('清洗', '--since', trial['cursor'])
        self.assertIn(['state', 'modeling', 'available'], delta['removed'])
        self.assertEqual(delta['changed']['state']['modeling']['worn'][1]['material'], 'linen')
        cleared, delta = self.context('--since', wash['cursor'])
        self.assertEqual(delta, {'changed': {}, 'removed': [['state', 'modeling']]})
        self.assertEqual(cleared['cursor'], ordinary['cursor'])

    def test_lookup_only_and_missing_local_perception(self):
        class LookupOnly:
            def get(self, key, default=None):
                if key not in ('old', 'held', 'suitcase'):
                    raise AssertionError(key)
                return items.get(key, default)

        self.start(wardrobe())
        reader = timeline.reader(self.db, 0)
        selected = projection.tasks('试穿')
        self.assertIsNone(projection.project(reader.hot, {}, selected))
        window = reader.window(context=True)
        items = window['items']
        window['items'] = LookupOnly()
        del window['characters']['tursom']['attire']['foot_mm']['right']
        task = projection.project(window, {'scene': None, 'sources': {'anna': {'items': {'remote': '鞋'}}}}, selected)
        held, = task['available']
        self.assertEqual(held['item'], 'item:held')
        self.assertEqual(held['fit']['right']['result'], 'unknown')

    def test_parent_delta_uses_previous_task_and_window(self):
        self.start(wardrobe())
        meta, data = self.context('卷袖')
        self.assertEqual(data['modeling']['actions'], ['clothing.Refine', 'clothing.Adjust'])
        self.assertEqual(data['modeling']['worn'][0]['rolled'], [])
        timeline.play(self.db, {'input': '卷左袖', 'narration': '袖口卷起。', 'minutes': 1, 'actions': [{
            'id': 'roll', 'type': 'clothing.Adjust', 'roles': {'actor': 'character:tursom'},
            'params': {'key': 'shirt', 'side': 'left', 'rolled': True}}]})
        _, delta = self.context('卷左袖', '--since', meta['cursor'])
        row, = delta['changed']['state']['modeling']['worn']
        self.assertEqual(row['rolled'], ['left'])
        _, data = self.context('卷袖', '--mode', 'turn', '--since', meta['cursor'])
        self.assertEqual(data['modeling']['worn'], [row])
        self.assertNotIn('modeling', self.context()[1])

    def test_fit_requires_side_specific_evidence(self):
        shoe = {'min_mm': 220, 'max_mm': 230}
        self.assertEqual(projection.fit(219, shoe, 'standard'), {'evidence': 'range', 'result': 'too_large'})
        self.assertEqual(projection.fit(230, shoe, 'standard')['result'], 'within_known_limits')
        self.assertEqual(projection.fit(None, shoe, 'detailed')['result'], 'unknown')
        self.assertEqual(projection.fit(241, {'size': 'XL', 'garment_mm': {'length': 240}}, 'detailed'),
                         {'evidence': 'unknown', 'result': 'unknown'})
