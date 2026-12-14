import unittest

from jsonschema import Draft202012Validator

from contracts import default_rules
from scenes import SceneTasks, item_rooms, view
from state import advance, initial, switch_control


def play(state, minutes=1, **edits):
    return advance(state, {'input': '测试', 'narration': '测试', 'minutes': minutes, **edits})


class SceneTest(unittest.TestCase):
    def setUp(self):
        self.home = initial('春节')
        self.route = {'tursom': ['living_room', 'kitchen']}

    def test_new_entity_defaults(self):
        state = play(self.home, changes={'scenes': {'attic': {'name': '阁楼'}}, 'items': {'box': {'name': '小盒'}}})
        self.assertEqual(state['scenes']['attic']['details'], {})
        self.assertEqual(state['scenes']['attic']['extensions'], {})
        self.assertEqual(state['items']['box']['extensions'], {})

    def test_senses(self):
        cooking = play(self.home, routes=self.route, changes={
            'characters': {'tursom': {'pose': '在炉灶前做饭', 'spatial': {'anchor': 'stove'}},
                           'anna': {'pose': '在床上休息'}},
            'scenes': {'kitchen': {'environment': {'noise': '锅盖响', 'noise_range': 3,
                                                   'smell': '炖肉香', 'smell_range': 2}}}})
        self.assertEqual(cooking['world']['location'], '厨房')
        self.assertEqual(cooking['characters']['tursom']['spatial']['anchor'], 'stove')
        self.assertIsNone(cooking['characters']['tursom']['spatial']['covered_by'])
        self.assertEqual(view(cooking, 'anna')['people'], {'anna': '在床上休息'})
        self.assertEqual(view(cooking, 'anna')['smelled'], ['炖肉香'])
        shut = play(cooking, changes={'passages': {'bedroom_door': {'door': 'closed'}}})
        self.assertEqual(view(shut, 'anna')['smelled'], [])
        self.assertEqual(view(shut, 'anna')['heard'], ['锅盖响'])
        quiet = play(shut, changes={'scenes': {'kitchen': {'environment': {'noise_range': 2}}}})
        self.assertEqual(view(quiet, 'anna')['heard'], [])
        with self.assertRaises(ValueError):
            play(quiet, changes={'characters': {'anna': {'gaze': 'tursom'}}})
        self.assertEqual(self.home['characters']['tursom']['spatial']['anchor'], 'bed')

    def test_invalid_routes(self):
        for bad in [
            {'routes': {'tursom': ['kitchen']}}, {'routes': {'nonexistent': ['kitchen']}},
            {'changes': {'world': {'location': '厨房'}}},
            {'changes': {'characters': {'tursom': {'spatial': {'scene': 'kitchen'}}}}},
            {'changes': {'characters': {'anna': {'spatial': {'anchor': 'stove'}}}}},
            {'changes': {'scenes': {'city': {'parent': 'bedroom'}}}},
            {'changes': {'scenes': {'bedroom': {'environment': {'humidity': 101}}}}},
            {'changes': {'passages': {'extra': {'a': 'bedroom', 'b': 'missing', 'door': 'open'}}}},
            {'changes': {'passages': {'bedroom_door': {'b': 'kitchen'}}}},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                play(self.home, **bad)
        locked = play(self.home, changes={'passages': {'bedroom_door': {'door': 'locked'}}})
        with self.assertRaises(ValueError):
            play(locked, routes=self.route, changes={'passages': {'bedroom_door': {'door': 'open'}}})
        closed = play(locked, changes={'passages': {'bedroom_door': {'door': 'closed'}}})
        with self.assertRaises(ValueError):
            play(closed, routes=self.route)
        opened = play(closed, routes=self.route, changes={'passages': {'bedroom_door': {'door': 'open'}}})
        self.assertEqual(view(opened, 'tursom')['scene'], 'kitchen')

    def test_item_location(self):
        packed = play(self.home, changes={'items': {
            'bag': {'name': '包', 'location': {'scene': 'bedroom', 'relation': 'on', 'anchor': 'bed'}},
            'book': {'name': '书', 'location': {'target': 'bag', 'relation': 'inside'}}}})
        self.assertEqual(view(packed, 'anna')['items'], {'bag': '包'})
        with self.assertRaises(ValueError):
            play(packed, changes={'items': {'bag': {'location': {'target': 'book', 'relation': 'inside'}}}})
        with self.assertRaises(ValueError):
            play(packed, routes=self.route, changes={'characters': {'tursom': {'inventory': ['bag']}}})
        held = play(packed, changes={'characters': {'tursom': {'inventory': ['bag']}}})
        with self.assertRaises(ValueError):
            play(held, changes={'items': {'bag': {'location': {'scene': 'bedroom', 'relation': 'at'}}}})
        moved = play(held, routes=self.route)
        self.assertEqual(item_rooms(moved)['book'], 'kitchen')
        dropped = play(moved, changes={'characters': {'tursom': {'inventory': []}}})
        self.assertEqual(view(dropped, 'tursom')['items'], {'bag': '包'})
        self.assertNotIn('bag', view(dropped, 'anna')['items'])

    def test_switch_cancels_only_automatic_action(self):
        task = {'scene': 'bedroom', 'kind': 'pose', 'target': 'anna', 'value': '起身', 'after': 10}
        planned = play(self.home, schedule=[task, {'scene': 'bedroom', 'kind': 'lighting', 'value': '明亮', 'after': 10}])
        controlled = switch_control(planned, 'anna')
        self.assertEqual(len(planned['pending']), 2)
        self.assertEqual(len(controlled['pending']), 1)
        with self.assertRaises(ValueError):
            play(controlled, schedule=[task])
        after = play(controlled, schedule=[{**task, 'target': 'tursom'}], minutes=10)
        self.assertEqual(after['characters']['anna']['pose'], planned['characters']['anna']['pose'])
        self.assertEqual(after['scenes']['bedroom']['environment']['lighting'], '明亮')

    def test_task_handlers_match_schema_and_validate_targets(self):
        self.assertEqual(set(SceneTasks.handlers), set(default_rules().types['spatial.EventKind'].values))
        for kind, target, value in [('facility', 'washer', '完成'), ('lighting', 'bed', '亮'),
                                    ('pose', 'unknown', '起身'), ('temperature', 'tea', '热'),
                                    ('temperature', 'missing', '18')]:
            task = {'scene': 'bedroom', 'kind': kind, 'target': target, 'value': value, 'after': 1}
            with self.subTest(task=task), self.assertRaises(ValueError):
                play(self.home, changes={'items': {'tea': {'name': '茶'}}}, schedule=[task])

    def test_moving_container_cancels_temperature(self):
        held = play(self.home, changes={
            'items': {'bag': {'name': '包'}, 'tea': {'name': '茶', 'temperature': 70,
                                                  'location': {'relation': 'inside', 'target': 'bag'}}},
            'characters': {'tursom': {'inventory': ['bag']}}}, schedule=[
                {'kind': 'temperature', 'scene': 'bedroom', 'target': 'tea', 'value': '30', 'after': 5}])
        moved = play(held, routes=self.route)
        self.assertEqual(moved['pending'], [])
        self.assertEqual(play(moved, minutes=10)['items']['tea']['temperature'], 70)

    def test_offscreen_events(self):
        scheduled = play(self.home, changes={'items': {'tea': {'name': '茶', 'temperature': 72}}}, schedule=[
            {'scene': 'bedroom', 'kind': 'lighting', 'value': '午后阳光', 'after': 30},
            {'scene': 'bedroom', 'kind': 'temperature', 'target': 'tea', 'value': '24', 'after': 60},
            {'scene': 'bathroom', 'kind': 'facility', 'target': 'washer', 'value': '洗完', 'after': 45},
            {'scene': 'bedroom', 'kind': 'pose', 'target': 'anna', 'value': '起身看书', 'after': 10}])
        before = play(scheduled, routes=self.route, minutes=9)
        self.assertEqual(len(before['pending']), 4)
        after = play(before, minutes=351)
        self.assertEqual(after['pending'], [])
        self.assertEqual(after['items']['tea']['temperature'], 24)
        self.assertEqual(after['scenes']['bathroom']['facilities']['washer'], '洗完')
        self.assertEqual(after['scenes']['bathroom']['last_updated'], 46)
        self.assertEqual(view(after, 'anna')['environment']['lighting'], '午后阳光')
        self.assertEqual(view(after, 'anna')['people'], {'anna': '起身看书'})
        left = play(before, routes={'anna': ['living_room']}, minutes=0)
        self.assertNotIn('pose', [entry['task']['kind'] for entry in left['pending']])
        with self.assertRaises(ValueError):
            play(self.home, schedule=[{'scene': 'bedroom', 'kind': 'pose', 'target': 'tursom',
                                       'value': '出门', 'after': 5}])
        Draft202012Validator(default_rules().schema('snapshot')).validate(after)

if __name__ == '__main__':
    unittest.main()
