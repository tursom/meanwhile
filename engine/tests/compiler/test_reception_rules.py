"""R3: exercise existing compiler/runtime contracts, not a production story binding."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from compiler import schema
from compiler.graph_plans import compile_graph_programs
from domains import recognition
from native_db import temporary
from runtime import Access, Runtime
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
import scenes
import state
from test_spatial_actions import GIVE, action
import timeline

from .test_compilation import DATA, approve, compile_fixture
from .test_scoped_graph import edge, node, ref, span


def declarations():
    story = dict(api_version='story.assembly/1', story=dict(id='reception_trial', version='1.0.0'),
                 imports=[dict(package='reception', version='1.0.0')],
                 world_scopes=[dict(id='point', kind='reception.Source')],
                 entities=[dict(id='viewer', preset='reception.observer')],
                 wiring=[dict(channel='reception.frame', from_scope='point', to_entity_slots=['viewer.input'],
                              out_policy='reception.evidence', valid_while_edge='reception.Local',
                              constraints=dict(max_depth=1, max_nodes=4, max_bytes=4096, allow_cycle=False))])
    return story, schema.load_package((DATA / 'reception.yaml').read_bytes())


def turn(**data):
    return dict(input='观察', minutes=1, narration='片刻过去。', **data)


class ReceptionFixture:
    def setUp(self):
        story, package = declarations()
        self.compile(story, package)

    def compile(self, story, package):
        self.ir, report = compile_fixture(story, [package], levels=frozenset())
        meta = self.ir['meta_topology']
        scopes = frozenset((s['id'], s['gen']) for s in meta['scopes'])
        routes = frozenset((r['out_grant'], r['in_grant']) for r in meta['routes'])
        self.access = Access(approve(self.ir), scopes, scopes, routes)
        self.source = report['instances']['point']['scope']
        self.target = report['instances']['viewer']['scope']
        self.slots = report['instances']['viewer']['slots']
        self.scope = ref(self.target, dict(scopes)[self.target])
        return report['instances']

    def frame(self, label, before=0, after=1, *, local=True, sight=True):
        fields = dict(label=label, before=before, after=after, local=local, sight=sight)
        return [dict(op='assign', scope=self.source, fields={self.slots[k]: v for k, v in fields.items()}),
                dict(op='window', scope=self.target, routes=[0], arbitration='a0')]

    def rows(self, rt):
        return rt.view(self.target).get('journals', {}).get(self.slots['records'], [])


class ReceptionRulesTest(ReceptionFixture, unittest.TestCase):
    def test_local_vision_against_ordinary_recognition(self):
        for local in (True, False):
            for sight in ('open', 'reduced', 'blocked'):
                with self.subTest(local=local, sight=sight):
                    root = state.initial(seed=19)
                    root['components']['character:tursom']['play.SensoryDeprivation'] = dict(
                        sight=sight, sound='open', touch='open', speech='open', mobility='limited',
                        state='active', safe_signal='暂停', duration=1)
                    if not local:
                        root['characters']['anna']['gaze'] = None
                        root['characters']['anna']['spatial']['scene'] = 'cafe'
                    root = state.normalize(root)
                    mark = root['characters']['anna']['extensions']['visual_mark']['value']
                    rt = Runtime(self.ir, lambda: self.access)
                    rt.commit(self.frame(mark, local=local, sight=sight == 'open'), expected_revision=0)
                    expected = recognition.marks(root, 'tursom').get('anna')
                    labels = [r['result'][self.slots['label']] for r in self.rows(rt)]
                    self.assertEqual(labels, [expected] if expected else [])
                    if not expected:
                        self.assertNotIn(mark, str(rt.view(self.target)))
                    # Baseline discrepancy: the room view does not use the sight gate.
                    if local and sight == 'blocked':
                        self.assertIn('anna', scenes.view(root, 'tursom')['people'])

    def test_post_selection_guard_is_not_an_authorization_boundary(self):
        rt = Runtime(self.ir, lambda: self.access)
        rt.commit(self.frame('visible but unchanged', before=1), expected_revision=0)
        self.assertFalse(self.rows(rt))
        self.assertIn('visible but unchanged', str(rt.view(self.target)['windows']))
        rt.commit(self.frame('hidden', sight=False), expected_revision=1)
        self.assertNotIn('hidden', str(rt.view(self.target)))

    def test_shared_source_requires_receiver_specific_input(self):
        story, package = declarations()
        story['entities'].append(dict(id='second', preset='reception.observer'))
        story['wiring'][0]['to_entity_slots'].append('second.input')
        second = self.compile(story, package)['second']
        for capacity in (0, 1):
            rt = Runtime(self.ir, lambda: self.access)
            assign, _ = self.frame('mark')
            commands = [assign, dict(op='gauge', scope=second['scope'], metric=second['metrics']['capacity'],
                                     value=capacity)]
            commands.extend(dict(op='window', scope=r['target'], routes=[i], arbitration='a0')
                            for i, r in enumerate(self.ir['meta_topology']['routes']))
            rt.commit(commands, expected_revision=0)
            self.assertEqual(len(self.rows(rt)), 1)
            other = rt.view(second['scope'])
            self.assertEqual(len(other.get('journals', {}).get(second['slots']['records'], [])), capacity)
            if not capacity:
                self.assertNotIn('mark', str(other))

    def test_native_effects_share_one_change_rule(self):
        root = state.initial(seed=19)
        rt = Runtime(self.ir, lambda: self.access)
        # The trusted adapter supplies role and typed before/after; it does not decide admission.
        for step, request in enumerate((GIVE, action('spatial.SetDoor', passage='front', door='open'),
                                         action('spatial.SetDoor', passage='front', door='open'))):
            after = state.advance(root, turn(actions=[request]))
            outcome, = after['turn']['outcomes']
            if request == GIVE:
                actor = outcome['roles']['actor']
                change, = [e for e in outcome['effects'] if e['owner'] == actor and e['field'] == 'inventory']
                item = outcome['roles']['item'].removeprefix('item:')
                commands = self.frame('held', int(item in change['before']), int(item in change['after']))
            else:
                door = outcome['params']['passage']
                codes = {'closed': 0, 'open': 1, 'locked': 2}
                commands = self.frame('door', *(codes[s['passages'][door]['door']] for s in (root, after)))
            rt.commit(commands, expected_revision=step)
            root = after
        self.assertEqual([r['result'][self.slots['label']] for r in self.rows(rt)], ['held', 'door'])


class SourcePrograms:
    def programs(self):
        selector = self.slots['sources']
        graph = dict(scope=self.scope, type_version=1, anchors={}, dedup={}, edges=[], boundary=[],
                     nodes=[node('fact', 'Fact'), node('automatic', 'Account'), node('manual', 'Account')])
        initial = {self.target: dict(selections={selector: dict(graph=graph)})}
        policy = dict(type_version=1, max_steps=32, max_operations=1, max_nodes=8, max_bytes=8192,
                      allowed_ops=['assert'], counters={'time': 0}, node_types={'Fact': {}, 'Account': {}},
                      edge_types={'Delivered': dict(source='Fact', target='Account', max_out=1)})
        key = (self.ir['artifact_digest'], self.target, self.scope['gen'], selector)
        programs = {}
        for mode in ('automatic', 'manual'):
            link = edge('via_' + mode, 'fact', mode, 'Delivered', valid_span=span(0))
            programs[mode] = dict(selector=selector, operations=[dict(op='assert', edge=link)])
        compiled = compile_graph_programs(self.ir, self.access.trust, initial=initial,
                                          declarations={self.target: programs}, policies={key: policy})
        return initial, compiled


class SourceRulesTest(SourcePrograms, ReceptionFixture, unittest.TestCase):
    def test_fixed_source_cardinality_on_reopen_and_fork(self):
        initial, programs = self.programs()
        path = Path(self.enterContext(TemporaryDirectory())) / 'records.db'
        store = ProgramStore(path)
        try:
            rt = PersistentRuntime.create(self.ir, lambda: self.access, store, initial=initial, programs=programs)
            store.fork('main', 'alternate', 0)
            take = dict(op='program', scope=self.target, name='automatic')
            late = dict(take, name='manual')
            rt.commit([take, *self.frame('gift')], expected_revision=0)
        finally:
            store.close()
        store = ProgramStore(path)
        self.addCleanup(store.close)
        rt = PersistentRuntime.open(self.ir, lambda: self.access, store, programs=programs)
        before = store.load('main')
        with self.assertRaisesRegex(ValueError, 'cardinality violation'):
            rt.commit([*self.frame('late'), late], expected_revision=rt.revision)
        self.assertEqual(store.load('main'), before)
        alternate = PersistentRuntime.open(self.ir, lambda: self.access, store, 'alternate', programs=programs)
        alternate.commit([late, *self.frame('alternative')], expected_revision=alternate.revision)
        self.assertEqual(len(self.rows(alternate)), 1)
        self.assertEqual(store.load('main'), before)
        # An identical assert is idempotent, but a fresh journal append is independent.
        rt.commit([take, *self.frame('gift')], expected_revision=rt.revision)
        self.assertEqual(len(self.rows(rt)), 2)
        graph = rt.view(self.target)['selections'][self.slots['sources']]['graph']
        self.assertEqual(len(graph['edges']), 1)

    def test_unconditional_claim_outlives_a_rejected_frame(self):
        initial, programs = self.programs()
        rt = Runtime(self.ir, lambda: self.access, initial=initial, programs=programs)
        take = dict(op='program', scope=self.target, name='automatic')
        rt.commit([*self.frame('gift', sight=False), take], expected_revision=0)
        self.assertFalse(self.rows(rt))
        graph = rt.view(self.target)['selections'][self.slots['sources']]['graph']
        self.assertEqual(len(graph['edges']), 1)

    def test_ordinary_late_audience_is_rejected(self):
        db = temporary()
        self.addCleanup(db.close)
        timeline.start(db, state.initial(seed=19))
        event = dict(summary='玩偶易手')
        first = timeline.play(db, turn(actions=[GIVE], graph=dict(events={'gift': event},
                              event_sources={'gift': GIVE['id']})))
        before = db.info()
        with self.assertRaisesRegex(ValueError, '不能追加受众'):
            timeline.play(db, turn(graph=dict(events={'gift': dict(event, participants=['tursom'])})))
        self.assertEqual(db.info(), before)
        self.assertEqual([e['event'] for e in timeline.reader(db, first).memories('tursom')], ['acted_0'])

    def test_copy_keeps_inherited_origin_and_issues_new_local_origins(self):
        db, copy = temporary(), temporary()
        self.addCleanup(db.close)
        self.addCleanup(copy.close)
        timeline.start(db, state.initial(seed=19))
        event = dict(summary='交付')
        first = timeline.play(db, turn(actions=[GIVE], graph=dict(events={'gift': event},
                              event_sources={'gift': GIVE['id']})))
        timeline.export(db, copy, first)
        inherited = timeline.reader(copy, first)
        key = f"@scope/event_sources/{inherited.get('events/gift')[0]:020}"
        origin = inherited.get(key)
        self.assertEqual(origin['save_id'], db.info()['save_id'])
        self.assertNotEqual(origin['save_id'], copy.info()['save_id'])
        late = turn(graph=dict(events={'gift': dict(event, witnesses=['tursom'])}))
        with self.assertRaisesRegex(ValueError, '不能追加受众'):
            timeline.play(copy, late)
        back = dict(GIVE, roles=dict(GIVE['roles'], actor='character:tursom', recipient='character:anna'))
        second = timeline.play(copy, turn(actions=[back], graph=dict(events={'back': event},
                               event_sources={'back': GIVE['id']})))
        view = timeline.reader(copy, second)
        self.assertEqual(view.get(key), origin)
        new = view.get(f"@scope/event_sources/{view.get('events/back')[0]:020}")
        self.assertEqual(new, dict(save_id=copy.info()['save_id'], node=second, ordinal=0))
        self.assertEqual([r['event'] for r in view.memories('tursom')], ['acted_0', 'acted_1'])
        copy.undo('main', copy.info()['branches']['main'])
        self.assertEqual(copy.info()['branches']['main']['head'], first)
        with self.assertRaisesRegex(ValueError, '不能追加受众'):
            timeline.play(copy, late)
