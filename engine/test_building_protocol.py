"""One branch, no chat history: exercise the same entry points as the CLI."""

import argparse
import json
from pathlib import Path
import unittest

import building_protocol as protocol
from native_db import temporary
import story
import timeline
from state import initial


def turn(*actions, **extra):
    return {'input': '操作', 'narration': '结果', 'minutes': 1, **({'actions': list(actions)} if actions else {}), **extra}


def action(kind, *, roles=None, **params):
    return {'id': kind.split('.')[1].lower(), 'type': kind,
            'roles': {'actor': 'character:player', **(roles or {})}, 'params': params}


def envelope(draft, replies=None, ticket=None):
    return {'protocol': protocol.PROTOCOL, 'draft': draft, 'replies': replies or {}, 'ticket': ticket}


def prepare():
    return turn(action('building.Prepare', roles={'ingredient': 'item:grounds'}, detail='brewer',
                       item='brewer', recipe='brew', product='coffee_1'))


class AgentExchange(unittest.TestCase):
    def setUp(self):
        self.db = temporary()
        self.addCleanup(self.db.close)
        timeline.schema(self.db)
        timeline.start(self.db, initial(story_id='kitchen'))
        self.path = Path('test.sqlite')
        self.db.commit()

    @property
    def node(self):
        return timeline.position(self.db, 'main')[1]

    def snapshot(self):
        return timeline.load(self.db, self.node)

    def execute(self, command, **kwargs):
        lines = []
        with self.db:
            self.db.begin(write=command == 'commit')
            result = story.execute(self.db, self.path, argparse.Namespace(command=command, **kwargs),
                                   branch='main', emit=lambda *a: lines.append(' '.join(map(str, a))))
        return result or json.loads('\n'.join(lines))

    def context(self):
        return self.execute('context', keywords='', regenerate=False, mode='full', since=None)

    def preview(self, raw, brief=True):
        return self.execute('graph', query='preview', brief=brief, director=False, draft=raw, regenerate=False)

    def commit(self, raw):
        return self.execute('commit', version=self.context()['version'], turn=raw, regenerate=None)

    def play(self, draft):
        version = self.context()['version']
        report = self.preview(draft)
        self.assertEqual(report['version'], version)
        replies = {q['task_id']: q['reply'] for q in report['building']['requests']}
        if replies:
            report = self.preview(envelope(draft, replies))
        self.assertTrue(report['valid'])
        raw = envelope(draft, replies, report['building'].get('ticket'))
        result = self.commit(raw)
        self.assertEqual(result['outcomes'], report['outcomes'])
        return result

    def test_direct_and_timed(self):
        self.assertEqual(self.context()['building']['protocol'], 'building/1')
        self.commit(turn(input='你还喝咖啡吗？'))
        self.assertEqual(self.node, 1)
        before = self.snapshot()
        with self.assertRaises(protocol.PreviewRequired):
            self.commit(turn(minutes=10080))
        self.assertEqual(self.snapshot(), before)
        self.play(turn(minutes=10080))
        self.assertNotIn('mat', self.snapshot()['items'])

    def test_binding_revisions_and_no_double_debit(self):
        draft = prepare()
        before = self.snapshot()
        first = self.preview(draft, brief=False)
        self.assertFalse(first['valid'])
        request, = first['building']['requests']
        replies = {request['task_id']: request['reply']}
        with self.assertRaises(protocol.PreviewRequired):
            self.commit(draft)
        with self.assertRaisesRegex(ValueError, '来源不匹配'):
            self.preview(envelope(draft, {request['task_id']: {**request['reply'], 'source_matches': False}}))
        with self.assertRaisesRegex(ValueError, '过期'):
            self.preview(envelope({**draft, 'input': '换一个目标'}, replies))
        with self.assertRaisesRegex(ValueError, '过期'):
            self.preview(envelope({**draft, 'minutes': 4}, replies))
        ready = self.preview(envelope(draft, replies))
        revised = {**draft, 'narration': '咖啡煮好了。'}
        with self.assertRaises(protocol.PreviewRequired):
            self.commit(envelope(revised, replies, ready['building']['ticket']))
        self.assertEqual(self.node, 0)
        self.assertEqual(self.snapshot(), before)
        final = self.preview(envelope(revised, replies))
        self.commit(envelope(revised, replies, final['building']['ticket']))
        self.assertEqual(self.node, 1)
        state = self.snapshot()
        self.assertNotIn('brewer', state['scenes']['kitchen']['details'])
        self.assertEqual(state['components']['item:brewer']['reality.Reservoir']['water_ml'], 200)
        self.assertEqual(state['components']['item:grounds']['reality.Material']['portions'], 1)
        self.assertIn('coffee_1', state['items'])

    def test_independent_turn_keeps_transport_outside_pulse(self):
        from test_evolution import pulse
        state = initial(story_id='chime')
        state['resources']['building'] = {'enabled': True, 'policies': {}}
        db = temporary()
        self.addCleanup(db.close)
        timeline.schema(db)
        timeline.start(db, state)
        draft = pulse('Sleep', who='body')
        after, report = story.preview_turn(state, draft, db=db, node=0, agent_version='test')
        with self.assertRaises(ValueError):
            timeline.play(db, {**draft, 'replies': {}}, agent_version='test')
        saved = timeline.play(db, envelope(draft, ticket=report['building']['ticket']), agent_version='test')
        self.assertEqual(after, timeline.load(db, saved))
        self.assertEqual(after['items'], state['items'])

    def test_kitchen_homecoming(self):
        self.play(prepare())
        device = 'item:brewer'
        gen = self.snapshot()['generations'][device]
        self.play(turn(action('building.Drain', roles={'device': device})))
        self.play(turn(action('inventory.PickUp', roles={'item': device}),
                       action('spatial.Move', route=['living_room']), action('inventory.Drop', roles={'item': device})))
        self.play(turn(action('spatial.Move', route=['kitchen', 'outside'])))
        self.play(turn(minutes=10080))
        self.play(turn(action('spatial.Move', route=['kitchen'])))
        state = self.snapshot()
        self.assertEqual(state['items']['brewer']['location']['scene'], 'living_room')
        self.assertNotIn('mat', state['items'])
        self.assertIn('mat', state['scenes']['kitchen']['details'])
        self.assertEqual(state['generations'][device], gen)
        # Cold start: discover the machine by its name, then use its live generation to verify the product.
        ctx = self.context()
        parser = story.command_parser()

        def locate(*args):
            command = parser.parse_args(['graph', 'locate', '--version', ctx['version'], *args])
            lines = []
            story.execute(self.db, self.path, command, branch='main', emit=lines.append)
            return json.loads(lines[0])

        self.assertFalse(locate('--name', '咖啡机', '--scope', 'observed')['matches'])
        machine, = locate('--name', '咖啡机')['matches']
        self.assertEqual(machine['location']['scene'], 'living_room')
        self.assertEqual((machine['ref'], machine['generation']), (device, gen))
        lookup = locate('--ref', device, '--generation', str(gen), '--recent', '1', '--action-type', 'building.Process')
        self.assertEqual(lookup['recent']['actions'][0]['roles']['product'], 'item:coffee_1')
        process = action('building.Process', roles={'device': device, 'ingredient': 'item:grounds'},
                         recipe='brew', product='coffee_2')
        self.play(turn(action('spatial.Move', route=['living_room']), process))
        state = self.snapshot()
        self.assertNotIn('coffee_2', state['items'])
        self.assertEqual(state['components'][device]['reality.Reservoir']['water_ml'], 0)
        self.assertEqual(state['components']['item:grounds']['reality.Material']['portions'], 1)
        self.play(turn(action('spatial.Move', route=['kitchen']),
                       action('building.Materialize', item='mat_again', detail='mat'),
                       action('inventory.PickUp', roles={'item': 'item:mat_again'})))
        state = self.snapshot()
        self.assertIn('mat_again', state['characters']['player']['inventory'])
        self.assertNotIn('mat', state['scenes']['kitchen']['details'])
