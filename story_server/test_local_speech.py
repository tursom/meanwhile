"""Ordinary unbound story; the only input is a public turn draft."""

import json

from .test_http import IsolatedHTTP, MAIN, SAVE, SIDE, TURN
from .test_subjective import cli


def say(key='hi', room='street', words='我叫安娜。'):
    return dict(id=key, type='speech.Say', roles=dict(actor='character:anna', room='scene:' + room),
                params=dict(words=words))


def spoken(*actions):
    return dict(TURN, input='停下听她说。', actions=list(actions),
                narration=[dict(type='narrative.Utterance', action='hi')])


class LocalSpeechTest(IsolatedHTTP):
    def setUp(self):
        super().setUp()
        self.call('/api/v1/saves/new', dict(name='测试档', story_id='old-town', seed=19), 'admin')

    def query(self, command, *args, draft=None, path=MAIN):
        return self.call(path + '/query', dict(command=command, args=args, draft=draft, structured=True))['data']

    def submit(self, draft, request, expected=200):
        version = self.call(MAIN + '/context')['version']
        body = dict(turn=draft, version=version, request_id=request)
        return self.call(MAIN + '/turns', body, expected=expected)

    def test_ordinary_preview_commit_replay_and_local_read(self):
        ctx = self.call(MAIN + '/context')
        self.assertIn('speech.Say', ctx['text'])
        draft = spoken(say())
        preview = self.query('graph', 'preview', draft=draft)
        self.assertEqual(self.query('graph', 'memories'), [])
        body = dict(version=ctx['version'], request_id='heard', turn=draft)
        result = self.call(MAIN + '/turns', body, replayed=False)
        self.assertEqual(result, self.call(MAIN + '/turns', body, replayed=True))
        self.assertEqual(preview['rendered'], result['rendered'])
        self.assertIn('安娜：“我叫安娜。”', result['rendered'])
        for who, role in [('anna', 'core.Participated'), ('tursom', 'core.Witnessed')]:
            records = self.query('graph', 'memories', who)
            self.assertEqual(records, json.loads(cli('graph', 'memories', who)))
            self.assertEqual(self.query('scene', '--as', who)['cognition']['memories'], records)
            item, = records
            self.assertEqual(item['role'], role)
            self.assertIn('我叫安娜。', item['summary'])
        delta = self.call(MAIN + '/context?since=' + ctx['cursor'] + ':' + result['version'])
        self.assertIn('听到有人说', delta['text'])
        self.assertNotIn('我说过：', delta['text'])
        self.submit(dict(TURN, graph=dict(recall={'tursom': item['event']})), 'recall')
        self.assertEqual(len(self.query('graph', 'memories')), 1)

    def test_door_order_in_alternate_history(self):
        def door(value):
            return dict(id=value, type='spatial.SetDoor', roles=dict(actor='character:anna'),
                        params=dict(passage='front', door=value))

        self.submit(dict(TURN, actions=[door('open')], routes={'anna': ['entrance']}), 'move')
        phrase = '晚上的风很冷。'
        speech = say(room='entrance', words=phrase)
        clear = self.submit(spoken(speech, door('closed')), 'clear')
        self.assertIn(f'有人说：“{phrase}”', clear['rendered'])
        base = self.call(MAIN + '/context?regenerate=true')
        other = self.call(MAIN + '/turns', dict(version=base['version'], request_id='muffled',
                          turn=spoken(door('closed'), speech), regenerate='side'))
        self.assertNotIn(phrase, other['rendered'])
        self.assertIn('模糊的人声', other['rendered'])
        self.assertNotIn(phrase, str(self.query('graph', 'memories', path=SIDE)))
        self.assertIn(phrase, str(self.query('graph', 'memories', 'anna', path=SIDE)))
        self.assertIn(phrase, str(self.query('graph', 'memories')))

    def test_three_lines_use_their_own_speaker_and_one_delivery_each(self):
        reply = say('reply', words='我听见了。')
        reply['roles']['actor'] = 'character:tursom'
        draft = spoken(say(words='早。'), reply, say('again', words='走吧。'))
        draft['narration'] = [dict(type='narrative.Utterance', action=a['id']) for a in draft['actions']]
        receipt = self.submit(draft, 'conversation')
        text = receipt['rendered']
        lines = ['安娜：“早。”', '你说：“我听见了。”', '安娜：“走吧。”']
        self.assertEqual([text.count(line) for line in lines], [1, 1, 1])
        self.assertLess(text.index(lines[0]), text.index(lines[1]))
        self.assertLess(text.index(lines[1]), text.index(lines[2]))
        records = self.query('graph', 'memories')
        self.assertEqual([r['role'] for r in records], ['core.Witnessed', 'core.Participated', 'core.Witnessed'])
        self.assertNotIn('安娜', str(records))

    def test_speaker_attribution_is_sampled_before_moving(self):
        move = dict(id='go', type='spatial.Move', roles=dict(actor='character:anna'), params=dict(route=['cafe']))
        draft = spoken(say(words='先走了。'), move, say('outside', room='cafe', words='还在吗？'))
        draft['narration'].append(dict(type='narrative.Utterance', action='outside'))
        text = self.submit(draft, 'moving')['rendered']
        self.assertIn('安娜：“先走了。”', text)
        self.assertIn('有人说：“还在吗？”', text)

    def test_anonymous_reference_does_not_change_the_observation(self):
        draft = spoken(say(words='你好。'))
        draft['narration'][0]['anonymous'] = True
        text = self.submit(draft, 'anonymous')['rendered']
        self.assertIn('有人说：“你好。”', text)
        self.assertNotIn('安娜：“你好。”', text)
        item, = self.query('graph', 'memories')
        self.assertEqual(item['summary'], '听到有人说：“你好。”')
        draft['narration'][0]['speaker'] = 'tursom'
        self.submit(draft, 'fake-speaker', 400)

    def test_invalid_or_display_only_does_not_record_and_equal_utterances_are_distinct(self):
        before = self.call(MAIN + '/context')['version']
        reserved = dict(TURN, graph={'events': {'spoken_0': {'summary': '重复', 'participants': ['anna']}}})
        self.submit(reserved, 'reserved', 400)
        for i, draft in enumerate((spoken(), spoken(say(room='entrance')), spoken(say('other')),
                                   spoken(say(words='字' * 241)))):
            self.submit(draft, f'bad{i}', 400)
        self.assertEqual(self.call(MAIN + '/context')['version'], before)
        self.submit(dict(TURN, narration=[dict(type='narrative.Dialogue', speaker='anna', text='我叫安娜。')]), 'display')
        self.assertFalse(self.query('graph', 'memories'))
        draft = spoken(say(), say('again'))
        draft['narration'] *= 2
        self.submit(draft, 'repeat')
        records = self.query('graph', 'memories')
        self.assertEqual([item['event'] for item in records], ['spoken_0', 'spoken_1'])
        self.call(SAVE + '/control', {'who': 'anna'}, 'admin')
        self.assertIn('我说过：', self.call(MAIN + '/context')['text'])

    def test_out_of_range_controlled_character_does_not_hear_the_line(self):
        front = dict(id='open', type='spatial.SetDoor', roles=dict(actor='character:anna'),
                     params=dict(passage='front', door='open'))
        self.submit(dict(TURN, actions=[front], routes={'anna': ['entrance', 'living_room', 'bedroom']}), 'leave')
        draft = spoken(say(room='bedroom', words='只在屋内说。'))
        draft['narration'].append(dict(type='narrative.Paragraph', text='街上很静。'))
        receipt = self.submit(draft, 'distant')
        self.assertNotIn('只在屋内说', receipt['rendered'])
        self.assertFalse(self.query('graph', 'memories'))
        self.assertIn('只在屋内说', str(self.query('graph', 'memories', 'anna')))
