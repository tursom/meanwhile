"""Can yesterday's local state change tomorrow's native perception? Disposable timelines only."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from compiler import schema
from domains.speech import Hearing
from native_db import NativeDB
from native_scopes import Binding
from runtime import Access, Conflict
from runtime.persistent import PersistentRuntime
from runtime.store import TimelineStore
from story_server.turn_binding import TurnBinding
from test_native_facts import close, say, street
import timeline

from .test_compilation import DATA, approve, compile_fixture


SIGNAL = '蓝风铃。'


def scenario(progress=(), selectors=()):
    package = schema.load_package((DATA / 'speech.yaml').read_bytes())
    package['slots'].extend(dict(id=name, kind='Selector') for name in selectors)
    package['slots'].append(dict(id='strength', kind='Integer', min=0, max=100))
    package['rules'][0]['effects'].append(dict(bind='strength', from_field='loudness'))
    package['metrics'].extend([
        dict(id='elapsed', type='Counter', initial=0),
        dict(id='salience', type='Derived', target='Source', axis='elapsed', fields=['strength'],
             expr='max(0, strength - elapsed)', states=[[50, 100, 'high'], [0, 49, 'low']]),
    ])
    package['presets']['listener']['attach_metrics'].extend(['elapsed', 'salience'])
    for name in progress:
        package['metrics'].append(dict(id=name, type='Counter', initial=0))
        package['presets']['listener']['attach_metrics'].append(name)
    story = dict(api_version='story.assembly/1', story=dict(id='feedback', version='1.0.0'),
                 imports=[dict(package='speech', version='1.0.0')],
                 world_scopes=[dict(id='speaker', kind='speech.Source')],
                 entities=[dict(id='ear', preset='speech.listener')],
                 wiring=[dict(channel='speech.sound', from_scope='speaker', to_entity_slots=['ear.ear'],
                              out_policy='speech.hearing', valid_while_edge='speech.Nearby',
                              constraints=dict(max_depth=1, max_nodes=4, max_bytes=512, allow_cycle=False))])
    return compile_fixture(story, [package], levels=frozenset())


class FeedbackFixture:
    progress = ()
    selectors = ()

    def bindings(self):
        return {}, {}

    def setUp(self):
        self.ir, report = scenario(self.progress, self.selectors)
        names, meta = report['instances'], self.ir['meta_topology']
        ear = names['ear']
        self.target, self.slots, self.metrics = ear['scope'], ear['slots'], ear['metrics']
        refs = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        pairs = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.full = Access(approve(self.ir), refs, refs, pairs)
        local = frozenset(ref for ref in refs if ref[0] == self.target)
        self.local = Access(self.full.trust, local, local)
        root = street()
        gen = root['generations']
        self.channel = Hearing('tursom', gen['character:tursom'], 'anna', gen['character:anna'],
                               names['speaker']['scope'], self.target, 0, self.slots['loudness'],
                               self.slots['words'], self.metrics['bandwidth'], 'a0')
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'trial.sqlite'
        initial, self.programs = self.bindings()
        self.start(root, initial)
        self.fork('other', 0)

    def start(self, root, initial):
        def sample(point, kind, receipt):
            if kind == 'action' and receipt['outcome']['roles']['actor'] == 'character:anna':
                return receipt['outcome']
            return self.channel.sample(point, kind, receipt)

        def plan(actor, intent, rows):
            if intent['input'] == '发言':
                return self.channel.plan(actor, intent, rows)
            return self.response_plan([row['value'] for row in rows])

        self.access = self.local
        turn = TurnBinding('feedback/1', self.ir, lambda: self.authority(), None, {}, plan,
                           lambda read: {'scope': read(self.target)['scope']},
                           lambda intent, facts, text: facts['scope'] == self.target and bool(text),
                           lambda intent, facts: '门边传来人声。' if intent['input'] == '发言' else '片刻过去。', sample)
        self.binding = Binding('feedback', turn, initial=initial, programs=self.programs)
        self.authority = lambda: self.full
        self.connect()
        self.db.start_facts(root)
        self.store = TimelineStore(self.db)

    def connect(self):
        self.db = NativeDB(self.path, 'rw' if self.path.exists() else 'rwc')
        self.addCleanup(self.db.close)
        self.db.binding = self.binding
        if not self.db.creating:
            self.store = TimelineStore(self.db)

    def fork(self, name, revision):
        position = self.db.info()['branches']['main']
        self.assertEqual(position['revision'], revision)
        self.db.fork(name, position['head'])

    def rewind(self, head, revision):
        position = self.db.info()['branches']['main']
        self.assertEqual(position['revision'], revision)
        self.assertEqual(self.db.undo('main', position)['branches']['main']['head'], head)

    def respond_turn(self, branch, revision, actions, plan, *, minutes=1, revoke=None):
        position = self.db.info()['branches'][branch]
        if position['revision'] != revision:
            raise Conflict('stale revision')
        self.authority = lambda: self.access
        self.response_plan = plan

        def publish(finish):
            if revoke:
                self.access = replace(self.local, **{revoke: frozenset()})
            return finish()

        return self.db.play(dict(input='等', minutes=minutes, actions=actions), branch=branch,
                            expected=position, request_id=uuid4().hex, publish=publish)['result']

    def speak(self, branch, *actions):
        rt = PersistentRuntime.open(self.ir, lambda: self.full, self.store, branch, programs=self.programs)
        self.authority = lambda: self.full
        self.db.play(dict(input='发言', minutes=0, actions=list(actions)), branch=branch,
                     expected=self.db.info()['branches'][branch], request_id=uuid4().hex)
        return rt.view(self.target)


class ScopeFeedbackTest(FeedbackFixture, unittest.TestCase):
    def project(self, read):
        local = read(self.target)
        level = local['metrics'].get(self.metrics['salience'])
        rows = local.get('journals', {}).get(self.slots['quotes'], [])
        heard = any(row['result'][self.slots['words']] == SIGNAL for row in rows)
        return {'open': level is not None and level >= 50 and heard}

    def prepare(self, branch, minutes=1):
        self.access = self.local
        rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store, branch)
        with self.assertRaises(PermissionError):
            rt.view(self.channel.source)
        advance = dict(op='advance', scope=self.target, metric=self.metrics['elapsed'], delta=minutes)
        return rt.prepare_turn([advance], expected_revision=rt.revision, host=None, project=self.project)

    def respond(self, branch, minutes=1, *, passage='front', revoke=False):
        rev = self.store.load(branch)['revision']
        prepared = self.prepare(branch, minutes)
        try:
            decision = prepared.project()
            actions = []
            if decision['open']:
                actions.append(dict(id='reply', type='spatial.SetDoor', roles={'actor': 'character:anna'},
                                    params={'passage': passage, 'door': 'open'}))
            advance = dict(op='advance', scope=self.target, metric=self.metrics['elapsed'], delta=minutes)
            result = self.respond_turn(branch, rev, actions, lambda rows: [advance], minutes=minutes,
                                       revoke='read' if revoke else None)
            return self.db.read(result['node'])
        finally:
            prepared.discard()

    def test_reopen_and_close_the_loop_through_the_next_sound(self):
        self.speak('main', say(words=SIGNAL), close())
        self.speak('other', close(), say(words=SIGNAL))
        self.db.close()
        self.connect()
        for branch, door, level in [('main', 'open', 79), ('other', 'closed', 34)]:
            head = self.store.load(branch)['head']
            self.assertEqual(timeline.load(self.db, head)['passages']['front']['door'], 'closed')
            after = self.respond(branch)
            self.assertEqual(after['passages']['front']['door'], door)
            self.assertNotIn(SIGNAL, str(after['turn']))
            self.assertEqual([a['roles']['actor'] for a in after['turn']['outcomes']],
                             ['character:anna'] if door == 'open' else [])
            rt = PersistentRuntime.open(self.ir, lambda: self.local, self.store, branch)
            self.assertEqual(rt.view(self.target)['metrics'][self.metrics['salience']], level)
            local = self.speak(branch, say(words='明天见。'))
            self.assertEqual(local['fields'][self.slots['strength']], 80 if door == 'open' else 35)
            self.assertEqual('明天见。' in str(local), door == 'open')

    def test_same_current_frame_and_latest_words_only_older_entry_differs(self):
        views = []
        for branch, first in [('main', SIGNAL), ('other', '红风铃。')]:
            view = self.speak(branch, say(words=first), say('last', '晚安。'), close())
            rows = view.pop('journals')[self.slots['quotes']]
            self.assertEqual([row['result'][self.slots['words']] for row in rows], [first, '晚安。'])
            views.append(view)
        self.assertEqual(*views)
        self.assertEqual(self.respond('main')['passages']['front']['door'], 'open')
        self.assertEqual(self.respond('other')['passages']['front']['door'], 'closed')

    def test_graph_metric_threshold_and_projection_are_not_writes(self):
        self.speak('main', say(words=SIGNAL), close())
        before = self.store.load('main')
        for elapsed, expected in [(30, True), (31, False)]:
            candidate = self.prepare('main', elapsed)
            self.assertEqual(candidate.project(), {'open': expected})
            candidate.discard()
            self.assertEqual(self.store.load('main'), before)
        self.assertEqual(self.respond('main', 31)['passages']['front']['door'], 'closed')

    def test_no_history_is_not_an_input_and_reading_does_not_consume_a_signal(self):
        empty = self.prepare('other')
        self.assertEqual(empty.project(), {'open': False})
        empty.discard()
        self.speak('main', say(words=SIGNAL), close())
        self.respond('main')
        # A level condition stays true on a fresh turn. No second action is published here.
        again = self.prepare('main')
        self.assertEqual(again.project(), {'open': True})
        again.discard()

    def test_revoked_access_or_invalid_native_action_leaves_both_sides_unchanged(self):
        self.speak('main', say(words=SIGNAL), close())
        before = self.store.load('main')
        for error, kwargs in [(PermissionError, dict(revoke=True)), (ValueError, dict(passage='missing'))]:
            with self.assertRaises(error):
                self.respond('main', **kwargs)
            self.assertEqual(self.store.load('main'), before)
            self.assertEqual(len(list(timeline.nodes(self.db))), 2)
