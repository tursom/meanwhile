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

    def test_ordered_action_accounts_and_replay(self):
        give = dict(id='gift', type='inventory.Give', roles=dict(actor='character:anna',
                    item='item:polar_bear_doll', recipient='character:tursom'))
        door = dict(id='open', type='spatial.SetDoor', roles=dict(actor='character:anna'),
                    params=dict(passage='front', door='open'))
        draft = spoken(say(), give, door, say('again'))
        draft['graph'] = dict(events={'gift_log': dict(summary='玩偶易手')}, event_sources={'gift_log': 'gift'})
        ctx = self.call(MAIN + '/context')
        self.assertIn('【动作经历】', ctx['text'])
        preview = self.query('graph', 'preview', draft=draft)
        self.assertFalse(self.query('graph', 'memories', 'anna'))
        body = dict(turn=draft, version=ctx['version'], request_id='mixed')
        result = self.call(MAIN + '/turns', body, replayed=False)
        self.assertEqual(result, self.call(MAIN + '/turns', body, replayed=True))
        self.assertEqual(preview['rendered'], result['rendered'])
        giver = self.query('graph', 'memories', 'anna')
        receiver = self.query('graph', 'memories', 'tursom')
        self.assertEqual([e['event'] for e in giver], ['spoken_0', 'acted_1', 'acted_2', 'spoken_3'])
        self.assertEqual([e['event'] for e in receiver], ['spoken_0', 'acted_1', 'spoken_2'])
        self.assertEqual(giver[1]['summary'], '我交出了北极熊玩偶。')
        self.assertEqual(receiver[1]['summary'], '我收到了北极熊玩偶。')
        self.assertEqual(giver[2]['summary'], '我打开了门。')
        self.assertEqual(json.loads(cli('graph', 'memories', 'anna')), giver)
        cli('commit', cli('context').split()[1], draft=dict(TURN, actions=[door], graph=dict(recall={'anna': 'acted_2'})))
        self.assertEqual(self.query('graph', 'memories', 'anna'), giver)
        door['params']['door'] = 'closed'
        cli('commit', cli('context').split()[1], draft=dict(TURN, actions=[door]))
        self.assertEqual(self.query('graph', 'memories', 'anna')[-1]['summary'], '我关上了门。')

    def test_linked_event_is_protected_in_preview_and_commit(self):
        event = dict(summary='初次问好')
        draft = dict(spoken(say()), graph=dict(events={'hello': event}, event_sources={'hello': 'hi'}))
        self.submit(draft, 'meet')
        correction = dict(TURN, graph=dict(events={'hello': dict(summary='第一次问好')}))
        self.submit(correction, 'correct')
        before = self.call(MAIN + '/context')
        for i, changes in enumerate((dict(participants=['anna']), dict(witnesses=['tursom']),
                                     dict(participants=['tursom'], perspectives={'tursom': '补写'}))):
            late = dict(TURN, graph=dict(events={'hello': dict(event, **changes)}))
            with self.assertRaisesRegex(ValueError, '不能追加受众'):
                cli('graph', 'preview', draft=late)
            self.call(MAIN + '/query', dict(command='graph', args=['preview'], draft=late), expected=400)
            self.submit(late, f'late{i}', 400)
        self.submit(draft, 'rebind', 400)
        self.assertEqual(self.call(MAIN + '/context'), before)
        for who in ('anna', 'tursom'):
            self.assertEqual([r['event'] for r in self.query('graph', 'memories', who)], ['spoken_0'])
        self.submit(dict(TURN, graph=dict(events={'hello': None})), 'remove')
        self.submit(dict(TURN, graph=dict(events={'hello': dict(summary='另一次问好', witnesses=['tursom'])})),
                    'reuse')
        self.assertEqual([r['event'] for r in self.query('graph', 'memories')], ['spoken_0', 'hello'])

    def test_duplicate_or_failed_action_cannot_publish_accounts(self):
        give = dict(id='gift', type='inventory.Give', roles=dict(actor='character:anna',
                    item='item:polar_bear_doll', recipient='character:tursom'))
        version = self.call(MAIN + '/context')['version']
        for i, graph in enumerate((
                dict(events={'acted_0': dict(summary='重复')}),
                dict(events={'e': dict(summary='重复', witnesses=['anna'])}, event_sources={'e': 'gift'}),
                dict(events={'e': dict(summary='未知')}, event_sources={'e': 'missing'}),
                dict(events={'e': dict(summary='重复'), 'f': dict(summary='重复')},
                     event_sources={'e': 'gift', 'f': 'gift'}))):
            self.submit(dict(TURN, actions=[give], graph=graph), f'duplicate{i}', 400)
        self.submit(dict(TURN, actions=[give, dict(give, id='bad')]), 'fail', 400)
        self.submit(dict(TURN, actions=[give], narration=[dict(type='narrative.Utterance', action='gift')]),
                    'not-speech', 400)
        self.assertEqual(self.call(MAIN + '/context')['version'], version)
        for who in ('anna', 'tursom'):
            self.assertFalse(self.query('graph', 'memories', who))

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

    def test_reunion_after_ninety_days_in_another_room(self):
        draft = spoken(say())
        draft['narration'][0]['anonymous'] = True
        self.submit(draft, 'meet')
        initial = self.query('scene', '--as', 'tursom')['cognition']
        self.assertEqual(initial['relevant_memories'], [])
        heard, = initial['memories']
        self.submit(dict(TURN, routes={'anna': ['cafe']}), 'away')
        events = {f'errand_{i}': dict(summary=f'整理第{i}份文件', participants=['tursom']) for i in range(300)}
        self.submit(dict(TURN, minutes=90 * 1440, graph=dict(events=events)), 'later')
        self.submit(dict(TURN, minutes=0), 'pause')
        before = self.call(MAIN + '/context')
        self.assertIn('"relevant_memories":[]', before['text'])
        self.assertFalse(self.query('scene', '--as', 'tursom')['cognition']['relevant_memories'])
        result = self.submit(dict(TURN, routes={'tursom': ['cafe']}), 'reunion')
        delta = self.call(MAIN + '/context?since=' + before['cursor'] + ':' + result['version'])
        self.assertIn('我叫安娜', delta['text'])
        self.assertIn('我叫安娜', cli('context'))
        current = self.call(MAIN + '/context')
        private = self.query('scene', '--as', 'tursom')['cognition']
        self.assertTrue(private['relevant_complete'])
        self.assertNotIn(heard, private['memories'])
        self.assertEqual(private['relevant_memories'], [heard])
        self.assertEqual(self.query('graph', 'memories', 'tursom', '--relevant'), private)
        self.assertEqual(json.loads(cli('graph', 'memories', 'tursom', '--relevant')), private)
        self.assertEqual(json.loads(cli('scene', '--as', 'tursom'))['cognition'], private)
        self.assertFalse(self.query('scene', '--as', 'anna')['cognition']['relevant_memories'])
        self.assertEqual(self.call(MAIN + '/context')['version'], current['version'])
        self.submit(dict(TURN, changes={'characters': {'anna': {'extensions': {'visual_mark': None}}}}), 'hide')
        self.assertFalse(self.query('scene', '--as', 'tursom')['cognition']['relevant_memories'])
        self.assertIn('"relevant_memories":[]', self.call(MAIN + '/context')['text'])

    def test_both_sides_recall_their_own_account_of_a_reply_at_reunion(self):
        reply = say('reply', words='我叫林舟。')
        reply['roles']['actor'] = 'character:tursom'
        words = '我答应你，九十天后在咖啡馆还你蓝色笔记本。'
        self.submit(dict(TURN, actions=[say(), reply, say('promise', words=words)]), 'meet')
        self.submit(dict(TURN, routes={'anna': ['cafe']}), 'separate')
        events = {f'work{i}': dict(summary=f'日常{i}', participants=['anna', 'tursom']) for i in range(300)}
        self.submit(dict(TURN, minutes=90 * 1440, graph=dict(events=events)), 'later')
        for who in ('anna', 'tursom'):
            self.assertFalse(self.query('scene', '--as', who)['cognition']['relevant_memories'])
        self.submit(dict(TURN, routes={'tursom': ['cafe']}), 'reunion')
        for who, summary, intro in [('anna', f'我说过：“{words}”', '我叫林舟。'),
                                    ('tursom', f'听到有人说：“{words}”', '我叫安娜。')]:
            projected = self.query('scene', '--as', who)['cognition']
            self.assertEqual([r['summary'] for r in projected['relevant_memories']],
                             [summary, f'听到有人说：“{intro}”'])
            self.assertEqual(json.loads(cli('graph', 'memories', who, '--relevant')), projected)
            self.assertNotIn(words, str(projected['memories']))

    def test_explicit_addressee_across_turns_is_bound_at_the_action(self):
        line = say(words='约好了。')
        line['roles'] = dict(actor='character:tursom', room='scene:street', addressee='character:anna')
        draft = spoken(line)
        self.assertEqual(self.query('graph', 'preview', draft=draft)['rendered'],
                         self.submit(draft, 'promise')['rendered'])
        events = {f'work{i}': dict(summary='日常', participants=['tursom']) for i in range(12)}
        self.submit(dict(TURN, graph=dict(events=events), routes={'anna': ['cafe']}), 'leave')
        self.assertFalse(self.query('scene', '--as', 'tursom')['cognition']['relevant_memories'])
        self.submit(draft, 'distant', 400)
        self.submit(dict(TURN, routes={'anna': ['street']}), 'return')
        recalled, = self.query('scene', '--as', 'tursom')['cognition']['relevant_memories']
        self.assertEqual(recalled['summary'], '我说过：“约好了。”')

    def test_hearing_an_unseen_person_does_not_enable_visual_recall(self):
        door = dict(id='open', type='spatial.SetDoor', roles=dict(actor='character:anna'),
                    params=dict(passage='front', door='open'))
        self.submit(dict(TURN, actions=[door], routes={'anna': ['entrance']}), 'leave')
        self.submit(spoken(say(room='entrance')), 'voice')
        self.assertIn('我叫安娜', self.query('graph', 'memories')[0]['summary'])
        events = {f'job_{i}': dict(summary='工作', participants=['tursom']) for i in range(12)}
        self.submit(dict(TURN, graph=dict(events=events), routes={'anna': ['street']}), 'meet')
        self.assertEqual(self.query('scene', '--as', 'tursom')['cognition']['relevant_memories'], [])

    def test_subjective_attribution_requires_a_prior_local_name(self):
        draft = spoken(say(words='你好。'))
        draft['narration'][0]['subjective'] = True
        label = dict(type='core.Text', audience='self', label='称呼依据')
        fields = {'address_mark_a': dict(label, value='湛蓝眼睛，左眼下有泪痣'),
                  'address_name_a': dict(label, value='小蓝')}
        first = self.submit(dict(draft, changes={'characters': {'tursom': {'extensions': fields}}}), 'learn')
        self.assertIn('有人说：“你好。”', first['rendered'])
        second = self.submit(dict(draft, changes={'characters': {'tursom': {'extensions': {'address_name_a': None}}}}),
                             'forget')
        self.assertIn('小蓝：“你好。”', second['rendered'])
        self.assertIn('有人说：“你好。”', self.submit(draft, 'again')['rendered'])
        self.assertNotIn('小蓝', str(self.query('graph', 'memories')))
