"""Visual cues are local evidence, not identity, display attribution or a new memory source."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from domains import recognition, speech
from native_db import temporary
from projection import panel, turn_projection
from runtime import game
import state
import story
import timeline


def say(i):
    return dict(id=f'line{i}', type='speech.Say', roles=dict(actor='character:anna', room='scene:street'),
                params=dict(words=f'第{i}句。'))


class RecognitionTest(unittest.TestCase):
    def setUp(self):
        self.root = state.initial(seed=19)
        self.people = self.root['characters']

    def observe(self):
        return speech.observe(self.root, dict(say(1), at=0))['tursom']

    def start(self):
        self.db = self.enterContext(closing(temporary()))
        timeline.start(self.db, self.root)

    def play(self, *actions, **edits):
        draft = dict(input='听', narration='街边。', minutes=1, actions=list(actions), **edits)
        return timeline.reader(self.db, timeline.play(self.db, draft))

    def context(self, *args):
        command = story.command_parser().parse_args(['context', *args])
        lines = []
        meta = story.execute(self.db, Path('context.sqlite'), command,
                             emit=lambda *parts: lines.append(' '.join(map(str, parts))))
        if meta['mode'] == 'delta':
            return meta, json.loads(lines[-1])['changed']
        return meta, next(json.loads(line) for line in lines if line.startswith('{"memories":'))

    def test_topic_filter_only_narrows_current_speech_and_expires_in_delta(self):
        self.start()
        rent, study = say(0), say(1)
        rent['params']['words'] = '房租怎么交？'
        study['params']['words'] = '明年留学。'
        self.play(rent, study)
        events = {f't{i}': dict(summary='杂事', participants=['tursom']) for i in range(12)}
        self.play(graph=dict(events=events), routes={'anna': ['cafe']})
        before, absent = self.context('房租')
        self.assertFalse(absent['relevant_memories'])
        current = say(2)
        current['roles']['actor'] = 'character:tursom'
        current['params']['words'] = '留学和房租。'
        view = self.play(current)
        same, full = self.context('房租')
        self.assertEqual([e['event'] for e in full['relevant_memories']], ['spoken_0'])
        meta, change = self.context('房租', '--since', before['cursor'])
        self.assertEqual(meta['mode'], 'delta')
        self.assertEqual(change['relevant_memories'], full['relevant_memories'])
        switched, other = self.context('留学', '--since', same['cursor'])
        self.assertEqual(switched['mode'], 'full')
        self.assertEqual([e['event'] for e in other['relevant_memories']], ['spoken_1'])
        self.assertEqual(len(view.cognition('tursom')['relevant_memories']), 2)
        self.assertFalse(view.cognition('anna')['relevant_memories'])
        self.play()
        meta, gone = self.context('留学', '--since', switched['cursor'])
        self.assertEqual(meta['mode'], 'delta')
        self.assertEqual(gone['relevant_memories'], [])

    def test_restricted_sight_hides_room_fields_but_preserves_authorized_sound(self):
        room = self.root['scenes']['street']
        room['environment'].update(noise='风声', lighting='霓虹灯')
        room['details'] = {'sign': '店招'}
        for sight in ('reduced', 'blocked'):
            self.root['components']['character:tursom']['play.SensoryDeprivation'] = dict(
                sight=sight, sound='open', touch='open', speech='open', mobility='limited',
                state='active', safe_signal='暂停', duration=10)
            self.start()
            view = self.play(say(0))
            current = view.full()
            local = story.observer_view(current, 'tursom', view)
            facts, _ = story.context_facts(current, view)
            for source in (local, facts['perceptions']['tursom']):
                self.assertNotIn('anna', source['people'])
                self.assertNotIn('anna', source.get('outerwear', {}))
                self.assertNotIn('anna', source['positions'])
                self.assertIn('tursom', source['positions'])
                self.assertEqual(source['environment']['noise'], '风声')
                self.assertNotIn('lighting', source['environment'])
                self.assertFalse(source['details'])
                self.assertFalse(source['items'])
            self.assertFalse(any(r['owner'] == 'character:anna' for r in panel(current)))
            self.assertNotIn('character:anna', turn_projection(current)[0])
            self.assertEqual(local['cognition']['memories'][0]['summary'], '听到有人说：“第0句。”')
            self.assertFalse(recognition.marks(current, 'tursom'))

    def test_directed_speech_is_not_a_hearing_grant(self):
        self.people['anna']['gaze'] = None
        self.root['components']['character:tursom']['play.SensoryDeprivation'] = dict(
            sight='open', sound='blocked', touch='open', speech='open', mobility='limited',
            state='active', safe_signal='暂停', duration=10)
        self.start()
        line = say(0)
        line['roles']['addressee'] = 'character:tursom'
        line['expected_generations'] = {'addressee': 1}
        view = self.play(line)
        self.assertFalse(view.memories('tursom'))
        self.assertEqual(view.full()['turn']['outcomes'][0]['generations']['addressee'], 1)
        path = '@scope/actors/anna/1/observations/rows/' + '0' * 20
        row = view.get(path)
        self.assertEqual(row['cues'], {'visual/1': 0})
        self.assertNotIn('tursom', str(row))
        before = self.db.info()
        for ref, gen in [('character:anna', 1), ('character:tursom', 2), ('scene:street', 1)]:
            invalid = dict(line, roles=dict(line['roles'], addressee=ref), expected_generations={'addressee': gen})
            with self.assertRaises(ValueError):
                self.play(invalid)
            self.assertEqual(self.db.info(), before)
        self.play(routes={'tursom': ['cafe']})
        with self.assertRaisesRegex(ValueError, '同室'):
            self.play(line)

    def test_directed_speech_uses_only_the_speakers_unambiguous_visual_evidence(self):
        line = dict(say(0), at=0)
        line['roles']['addressee'] = 'character:tursom'
        self.people['other'] = deepcopy(self.people['tursom'])
        self.root['generations']['character:other'] = 1
        self.assertNotIn('visual_mark', speech.observe(self.root, line)['anna'])
        self.people['other']['extensions']['visual_mark']['value'] = '白发'
        self.people['anna']['gaze'] = 'other'
        recipient = recognition.marks(self.root, 'anna')['tursom']
        frame = speech.observe(self.root, line)
        self.assertEqual(frame['anna']['visual_mark'], recipient)
        self.assertNotEqual(frame['other'].get('visual_mark'), recipient)
        self.root['components']['character:anna']['play.SensoryDeprivation'] = dict(sight='blocked')
        self.assertNotIn('visual_mark', speech.observe(self.root, line)['anna'])

    def test_gaze_does_not_link_a_monologue_or_a_nonadjacent_reply(self):
        self.start()
        first = say(0)
        first['roles']['actor'] = 'character:tursom'
        door = dict(id='open', type='spatial.SetDoor', roles=dict(actor='character:tursom'),
                    params=dict(passage='front', door='open'))
        view = self.play(say(1), first, door, say(2))
        rows = [row for _, row in view.items('@scope/actors/anna/1/observations/rows/')]
        self.assertEqual([bool(r.get('cues')) for r in rows], [False, True, False])

    def test_location_item_and_visual_postings_match_scan_and_fallback(self):
        self.people['anna']['inventory'].remove('polar_bear_doll')
        self.root['items']['polar_bear_doll']['location'] = dict(scene='cafe', relation='at')
        self.start()
        self.play(routes={'anna': ['cafe'], 'tursom': ['cafe']})
        lines = [say(i) for i in range(8)]
        for line in lines:
            line['roles']['room'] = 'scene:cafe'
        view = self.play(*lines)
        who = 'tursom'
        frame = view.window(who)
        people, features = recognition.visible(frame, who, True)
        self.assertEqual(set(features), {'item/1', 'place/1'})
        features['visual/1'] = people.values()
        before = self.db.info()
        reference = game.relevant(view, who, features, set(), indexed=False)
        self.assertEqual([r['event'] for r in reference['relevant_memories']], ['spoken_7', 'spoken_6', 'spoken_5'])
        for kind in features:
            with patch.object(game, '_stream', side_effect=AssertionError('expected postings')):
                self.assertEqual(game.relevant(view, who, {kind: features[kind]}, set()), reference)
        self.assertEqual(game.relevant(view, who, features, set()), reference)
        read = view.get
        for suffix in ('next', 'item/1/0'):
            with patch.object(view, 'get', side_effect=lambda k: None if k.endswith('/cues/1/' + suffix) else read(k)):
                self.assertEqual(game.relevant(view, who, features, set()), reference)
        self.assertEqual(self.db.info(), before)
        frame['items']['polar_bear_doll']['location']['relation'] = 'under'
        self.assertNotIn('item/1', recognition.visible(frame, who, True)[1])

    def test_muffled_sound_does_not_supply_topic(self):
        self.people['anna']['spatial']['scene'] = 'entrance'
        outcome = dict(say(0), at=0, params={'words': '房租'})
        outcome['roles']['room'] = 'scene:entrance'
        listener = speech.observe(self.root, outcome)['tursom']
        self.assertEqual(listener['precision'], 'muffled')
        self.assertNotIn('topic/1', listener['context_cues'])

    def test_candidate_limit_is_after_deduplication(self):
        self.start()
        for _ in range(16):
            view = self.play(*(say(i) for i in range(32)))
        features = {'visual/1': recognition.marks(self.root, 'tursom').values()}
        self.assertTrue(game.relevant(view, 'tursom', features, set())['relevant_complete'])
        view = self.play(say(0))
        for indexed in (True, False):
            self.assertEqual(game.relevant(view, 'tursom', features, set(), indexed=indexed),
                             dict(relevant_complete=False, relevant_memories=[]))
        self.assertTrue(view.cognition('tursom', 1)['relevant_complete'])

    def test_seed_budget_and_branch_isolation(self):
        terms = [f'专题{i:02}' for i in range(17)]
        config = self.root['resources']['catalog']['resources']['saint_petersburg.Story']['data']['recognition']
        config['topics'] = terms
        self.start()
        phrase = say(0)
        phrase['roles']['actor'] = 'character:tursom'
        phrase['params']['words'] = '，'.join(terms)
        self.play(phrase)
        with self.db:
            self.db.begin(write=True)
            timeline.mark(self.db, 'other', 1, branch=True)
        side = self.play(phrase)
        self.assertFalse(side.cognition('tursom', 1)['relevant_complete'])
        limited = side.cognition('tursom', 1, topic_filter=terms[:16])
        self.assertTrue(limited['relevant_complete'])
        self.assertEqual([r['event'] for r in limited['relevant_memories']], ['spoken_0'])
        # The parent has no second observation or second posting, even after a fork.
        parent = timeline.reader(self.db, 1)
        key = '@scope/actors/tursom/1/cues/1/topic/1/0'
        self.assertEqual(side.get(key), [0, 1])
        self.assertEqual(parent.get(key), [0])
        self.assertEqual(parent.get('@scope/actors/anna/1/cues/1/topic/1/0'), [0])

    def test_people_rank_before_topic_and_place(self):
        self.start()
        self.play(say(0))
        rent = say(1)
        rent['roles']['actor'] = 'character:tursom'
        rent['params']['words'] = '房租'
        self.play(rent)
        self.play(routes={'anna': ['cafe'], 'tursom': ['cafe']})
        local = say(2)
        local['roles'] = dict(actor='character:tursom', room='scene:cafe')
        self.play(local)
        rent['roles']['room'] = 'scene:cafe'
        view = self.play(rent)
        results = view.cognition('tursom', 1)['relevant_memories']
        self.assertEqual([r['event'] for r in results], ['spoken_0', 'spoken_1', 'spoken_2'])

    def test_visual_ambiguity_and_hidden_fields(self):
        anna = self.people['anna']
        mark = self.observe()['visual_mark']
        anna['profile']['identity']['name'] = '后台新名称'
        self.assertEqual(self.observe()['visual_mark'], mark)
        self.people['other'] = deepcopy(anna)
        self.root['generations']['character:other'] = 1
        self.people['other']['extensions']['visual_mark']['value'] = ' ' + mark + ' '
        self.assertEqual(recognition.marks(self.root, 'tursom'), {})
        self.assertNotIn('visual_mark', self.observe())
        self.people.pop('other')
        del self.root['generations']['character:other']
        for audience in ('hidden', 'self'):
            anna['extensions']['visual_mark']['audience'] = audience
            self.assertNotIn('visual_mark', self.observe())
        anna['extensions']['visual_mark']['audience'] = 'observable'
        for sight in ('reduced', 'blocked'):
            self.root['components']['character:tursom']['play.SensoryDeprivation'] = dict(sight=sight)
            self.assertNotIn('visual_mark', self.observe())

    def test_handoff_recalled_from_item_without_person(self):
        from test_spatial_actions import GIVE, action
        self.start()
        first = self.play(GIVE)
        account, = first.memories('tursom')
        self.assertEqual(account['role'], 'core.Participated')
        events = {f't{i}': dict(summary='杂事', participants=['tursom']) for i in range(12)}
        away = self.play(routes={'anna': ['cafe']}, graph=dict(events=events))
        self.assertFalse(away.cognition('tursom')['relevant_memories'])
        dropped = self.play(action('inventory.Drop', 'tursom', item='polar_bear_doll'))
        self.assertEqual(dropped.cognition('tursom')['relevant_memories'], [account])
        self.assertFalse(dropped.cognition('anna')['relevant_memories'])

    def test_handoff_with_blocked_sight_does_not_leak_visual_information(self):
        from test_spatial_actions import GIVE
        from domains import occurrences
        after = state.advance(self.root, dict(input='收', minutes=1, narration='收下。', actions=[GIVE]))
        after['components']['character:tursom']['play.SensoryDeprivation'] = dict(sight='blocked')
        delivery = occurrences.observe(after, after['turn']['outcomes'][0])['tursom']
        self.assertEqual(delivery['summary'], '我收到了一件物品。')
        self.assertNotIn('visual_mark', delivery)
        self.assertFalse(delivery['context_cues'])

    def test_legacy_policy_and_conflicting_projection(self):
        from test_spatial_actions import GIVE
        projection = {'event': dict(summary='旧投影', participants=['actor'])}
        self.root['rewrites']['projections']['inventory.Give'] = projection
        with self.assertRaisesRegex(ValueError, '重复配置事件投影'):
            state.normalize(self.root)
        config = self.root['resources']['catalog']['resources']['saint_petersburg.Story']['data']['recognition']
        del config['actions']
        self.start()
        view = self.play(GIVE)
        self.assertEqual([e['summary'] for e in view.memories('anna')], ['旧投影'])
        self.assertFalse(view.memories('tursom'))

    def test_policy_is_pinned_and_reader_names_do_not_enter_strict_mode(self):
        catalog = self.root['resources']['catalog']
        story = catalog['resources']['saint_petersburg.Story']['data']
        story['recognition']['attribution'] = 'subject'
        self.assertNotIn('display_speaker', self.observe())
        del story['recognition']
        self.assertNotIn('visual_mark', self.observe())
        self.assertEqual(self.observe()['display_speaker'], 'anna')

    def test_unreferenced_speech_ranking_expiry_and_rehearsal(self):
        db = self.enterContext(closing(temporary()))
        timeline.start(db, self.root)
        draft = dict(input='听', minutes=1, narration='街上很安静。')
        node = timeline.play(db, dict(draft, actions=[say(i) for i in range(9)]))
        view = timeline.reader(db, node)
        base = '@scope/actors/tursom/1/'
        self.assertEqual(list(view.get(base + 'recognition/visual/1').values()), [0])
        self.assertIsNone(view.get('@scope/actors/anna/1/recognition/visual/1'))
        path = base + 'observations/rows/' + '0' * 20
        original = view.get(path)
        self.assertEqual(original['cues'], {'visual/1': 0})
        self.assertNotIn('anna', str(original))
        self.assertNotIn('安娜', str(original))
        before = db.info()
        for _ in range(2):
            result = view.cognition('tursom', 5)['relevant_memories']
            self.assertEqual([e['event'] for e in result], ['spoken_3', 'spoken_2', 'spoken_1'])
        self.assertEqual(before, db.info())
        self.assertEqual(timeline.reader(db, node).get(path), original)
        node = timeline.play(db, dict(draft, graph=dict(recall={'tursom': 'spoken_0'})))
        view = timeline.reader(db, node)
        self.assertGreater(view.get(path)['stability'], original['stability'])
        self.assertEqual(view.get(path)['cues'], original['cues'])
        view.now += 3000 * 1440
        self.assertEqual(view.cognition('tursom', 5)['relevant_memories'], [])
