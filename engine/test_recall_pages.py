"""Opt-in recall protocol: compare actual storage reads and authorized projections."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from domains import experience, recognition
from native_db import NativeDB, temporary
from runtime import game, recall
import state
import story
from test_recognition import say
import timeline


WHO = 'tursom'
ROOT = '@scope/actors/tursom/1/'
DIRECTORY = ROOT + 'recall/1'


def turn(*actions, minutes=1, **updates):
    return dict(input='听', narration='街边。', minutes=minutes, actions=list(actions), **updates)


class RecallPagesTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'trial.sqlite'
        self.db = self.enterContext(closing(NativeDB(self.path, 'rwc')))
        timeline.start(self.db, state.initial(seed=19), indexed_recall=True)

    def query(self, *args):
        lines = []
        meta = story.execute(self.db, self.path, story.command_parser().parse_args(args),
                             emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        return meta, lines

    def check_reads(self, trace, *, owner=ROOT):
        keys = []
        for call in trace.call_args_list:
            if call.kwargs.get('section') == 'private':
                self.assertEqual(call.kwargs.get('path'), [game.MANIFEST])
            if call.args[0] == 'private_batch':
                keys.extend(call.kwargs['keys'])
        for key in keys:
            if key.startswith('@scope/actors/'):
                self.assertTrue(key.startswith(owner), key)
            self.assertNotIn('/cues/1/', key)
        return [k for k in keys if '/observations/rows/' in k]

    def reference(self, node, *, now=None):
        view = timeline.reader(self.db, node)
        if now is not None:
            view.now = now
        recent = set()
        people, features = recognition.visible(view.full(), WHO, True)
        features['visual/1'] = people.values()
        memories = game.memories(view, WHO, 5, selected=recent, indexed=False)
        return dict(scope={'actor': WHO, 'generation': 1}, memories=memories,
                    **game.relevant(view, WHO, features, recent, indexed=False))

    def test_exact_beyond_old_limit_and_in_place_rehearsal(self):
        for size in [32] * 16 + [6]:
            node = timeline.play(self.db, turn(*(say(i) for i in range(size))))
        expected = self.reference(node)
        self.assertTrue(expected['relevant_complete'])
        self.assertEqual([r['event'] for r in expected['relevant_memories']],
                         ['spoken_512', 'spoken_511', 'spoken_510'])
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            view = timeline.local_reader(self.db, node)
            self.assertEqual(view.cognition(WHO, 5), expected)
            self.assertEqual(view.cognition(WHO, 5), expected)
            self.assertEqual(len(self.check_reads(calls)), 70)
        for setting, limit in [('ROW_BUDGET', 69), ('PAGE_BUDGET', 8), ('DIRECTORY_BYTES', 1)]:
            with patch.object(recall, setting, limit):
                self.assertEqual(view.cognition(WHO, 5),
                                 dict(expected, relevant_complete=False, relevant_memories=[]))
        timeline.mark(self.db, 'side', node, branch=True, activate=False)
        draft = turn(minutes=90 * 1440, graph=dict(recall={WHO: 'spoken_0'}))
        before = self.db.info()
        self.db.play(draft, branch='main', expected=before['branches']['main'], request_id='trial', preview=True)
        self.assertEqual(self.db.info(), before)
        new = timeline.play(self.db, draft)
        current = timeline.local_reader(self.db, new)
        self.assertEqual(current.get(ROOT + 'observations/next'), 518)
        self.assertNotEqual(view.get(DIRECTORY), current.get(DIRECTORY))
        self.assertEqual(current.cognition(WHO, 5), self.reference(new))
        self.assertEqual(current.cognition(WHO, 5)['relevant_memories'][0]['event'], 'spoken_0')
        current.now += 568 * 1440
        self.assertEqual(current.cognition(WHO, 5), self.reference(new, now=current.now))
        self.assertEqual([r['event'] for r in current.memories(WHO)], ['spoken_0'])
        side = timeline.play(self.db, turn(minutes=90 * 1440), branch='side')
        self.assertEqual(timeline.local_reader(self.db, side).cognition(WHO, 5), expected)
        timeline.move(self.db, node)
        with closing(NativeDB(self.path, 'ro')) as reopened:
            self.assertEqual(timeline.local_reader(reopened, timeline.active(reopened)[1]).cognition(WHO, 5), expected)
            self.assertEqual(reopened.memories(new, WHO), expected['memories'])

    def test_local_commands_and_current_topic_disappears_in_delta(self):
        rent = dict(say(1), params=dict(words='房租'))
        timeline.play(self.db, turn(rent))
        events = {f't{i}': dict(summary='杂事', participants=[WHO]) for i in range(12)}
        timeline.play(self.db, turn(routes={'anna': ['cafe']}, graph=dict(events=events)))
        own = dict(rent, roles=dict(actor='character:tursom', room='scene:street'))
        node = timeline.play(self.db, turn(own))
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            first, lines = self.query('context', '房租')
            data = next(json.loads(line) for line in lines if line.startswith('{"memories":'))
            self.assertEqual([e['event'] for e in data['relevant_memories']], ['spoken_0'])
            _, lines = self.query('graph', 'memories', WHO, '--relevant')
            self.assertEqual(json.loads(lines[0])['relevant_memories'], data['relevant_memories'])
            _, lines = self.query('scene', '--as', WHO)
            self.assertEqual(json.loads(lines[0])['cognition']['relevant_memories'], data['relevant_memories'])
            _, lines = self.query('scene', '--as', WHO, '--after', '1')
            self.assertEqual(json.loads(lines[0])['cognition']['relevant_memories'], [])
            self.check_reads(calls)
        self.assertEqual(timeline.active(self.db)[1], node)
        timeline.play(self.db, turn())
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            meta, lines = self.query('context', '房租', '--since', first['cursor'])
            self.assertEqual(meta['mode'], 'delta')
            self.assertEqual(json.loads(lines[-1])['changed']['relevant_memories'], [])
            self.check_reads(calls)

    def test_multiple_cues_missing_page_and_unreadable_history(self):
        timeline.play(self.db, turn(routes={'anna': ['cafe'], WHO: ['cafe']}))
        lines = [dict(say(i), roles=dict(actor='character:anna', room='scene:cafe'),
                      params=dict(words=f'房租{i}')) for i in range(12)]
        node = timeline.play(self.db, turn(*lines))
        view = timeline.local_reader(self.db, node)
        self.assertGreaterEqual(len(view.get(DIRECTORY)[recall.ROWS]['0']['cues']), 3)
        expected = self.reference(node)
        self.assertEqual(view.cognition(WHO, 5), expected)
        self.assertEqual(len({r['event'] for r in expected['relevant_memories']}), 3)
        original = view.get
        with patch.object(view, 'get', side_effect=lambda k: None if k == DIRECTORY else original(k)):
            self.assertEqual(view.cognition(WHO, 5), expected)
        with self.assertRaises(ValueError):
            view.cognition('tursom/1')
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            future = timeline.local_reader(self.db, node)
            future.now += 3000 * 1440
            self.assertEqual(future.cognition(WHO, 5), dict(expected, memories=[], relevant_memories=[]))
            self.assertFalse(self.check_reads(calls))

    def test_sparse_manual_correction_and_directory_guard(self):
        events = {'first': dict(summary='初见', participants=['anna']),
                  'second': dict(summary='问候', participants=[WHO])}
        old = timeline.play(self.db, turn(graph=dict(events=events)))
        changed = dict(events['first'], witnesses=[WHO], perspectives={WHO: '脚步声'})
        new = timeline.play(self.db, turn(graph=dict(events={'first': changed})))
        view = timeline.local_reader(self.db, new)
        self.assertEqual([r['summary'] for r in view.memories(WHO)], ['脚步声', '问候'])
        self.assertEqual(len(self.db.memories(old, WHO)), 1)
        self.assertEqual(self.db.memories(old, 'anna'), self.db.memories(new, 'anna'))
        with closing(temporary()) as dest:
            timeline.export(self.db, dest, new)
            self.assertEqual(dest.memories(new, WHO), view.memories(WHO))
        settle = self.db._settle

        def tamper(candidate, outcome, preview):
            forged = json.loads(outcome)
            forged['private'][DIRECTORY] = {}
            return settle(candidate, json.dumps(forged), preview)

        with patch.object(self.db, '_settle', side_effect=tamper), self.assertRaises(ValueError):
            timeline.play(self.db, turn())
        self.assertEqual(timeline.active(self.db)[1], new)

    def test_loose_upper_bounds_never_publish_partial_answers(self):
        # Construct a trusted stress fixture at genesis. The maximum base and
        # maximum stability never coincide, so every page can outrank the third.
        facts = self.db.read(0)
        mark, = recognition.marks(facts, WHO).values()
        private = {game.MANIFEST: game.INDEXED_FORMAT, '$serial': 0,
                   ROOT + 'observations/next': 640, ROOT + 'recognition/visual/1': {mark: 0}}
        for seq in range(640):
            row = experience.encode_speech(WHO, dict(words='早', precision='clear', minute=0), seq, 0)
            row.update(cues={'visual/1': 0}, base=100 if seq % 2 else 31, stability=1 if seq % 2 else 100)
            private[ROOT + f'observations/rows/{seq:020}'] = row
        with closing(temporary()) as db:
            db._call('start', save_id='stress', state=facts, private=private, summary={})
            view = timeline.local_reader(db, 0)
            view.now = 90 * 1440
            features = {'visual/1': [mark]}
            with patch.object(db, '_call', wraps=db._call) as calls:
                self.assertEqual(game.relevant(view, WHO, features, set()),
                                 dict(relevant_complete=False, relevant_memories=[]))
                self.assertEqual(len(self.check_reads(calls)), 512)
            with patch.object(recall, 'ROW_BUDGET', 640):
                result = game.relevant(view, WHO, features, set())
            self.assertEqual(result, game.relevant(view, WHO, features, set(), indexed=False))
            self.assertEqual(len(result['relevant_memories']), 3)

    def test_batch_missing_keys_and_generation_isolation(self):
        node = timeline.play(self.db, turn(say(1)))
        batch = lambda keys: self.db._call('private_batch', node=node, keys=keys)
        self.assertEqual(batch([DIRECTORY, 'missing', DIRECTORY]),
                         {DIRECTORY: timeline.reader(self.db, node).get(DIRECTORY)})
        for keys in ([], ['missing'] * 257):
            with self.assertRaises(ValueError):
                batch(keys)
        view = timeline.local_reader(self.db, node)
        view.hot['generations']['character:tursom'] += 1
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            current = view.cognition(WHO, 5)
            self.assertFalse(current['memories'] or current['relevant_memories'])
            self.assertFalse(self.check_reads(calls, owner='@scope/actors/tursom/2/'))
