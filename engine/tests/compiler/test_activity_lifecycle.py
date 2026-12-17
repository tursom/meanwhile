"""D7: receipt-triggered short activities. Disposable /6 and program stores only."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from domains import retained, speech
from runtime import game, recall
from runtime.persistent import PersistentRuntime
from runtime.program_store import ProgramStore
import state
from test_local_matters import evidence, promise
from test_recall_pages import turn
from test_recognition import say
from test_spatial_actions import action
import timeline

from .test_decision_evidence import HEARD, MARKS, OFFER, request_mark
from .test_decision_window import CODE, LIMIT, sample
from .test_deliberation import DecisionFixture, conditions
from .test_intention_binding import WHO
from .test_reception_rules import ReceptionFixture, declarations


class ActivityGraph(ReceptionFixture):
    """One private receiver per fixed activity slot, fed in local occurrence order."""

    def compile_activity(self):
        story, package = declarations()
        story['entities'].append(dict(id='other', preset='reception.observer'))
        story['wiring'][0]['to_entity_slots'].append('other.input')
        fields = ('tick', 'cue', 'proposal', 'reset', 'probe', 'epoch')
        stored = dict(seen='latest', start='opening', focus='selected', clash='conflict', owner_epoch='authorized')
        for name in (*fields, *stored.values()):
            package['slots'].append(dict(id=name, kind='Integer', min=0, max=1000))
        package['projections'][0]['lod_levels'][0]['fields'] = list(fields)
        preset = package['presets']['observer']
        for metric, slot in stored.items():
            package['metrics'].append(dict(id=metric, type='Derived', target='Source', fields=[slot],
                                           expr=slot, states=[[0, 1000, 'valid']]))
        package['metrics'].append(dict(id='busy', type='Gauge', min=0, max=1, initial=0))
        package['metrics'].append(dict(id='grant_epoch', type='Gauge', min=1, max=1000, initial=1))
        preset['attach_metrics'].extend([*stored, 'busy', 'grant_epoch'])

        def bind(name, condition, **mapping):
            return dict(id=name, trigger=dict(kind='frame', projection='evidence'),
                        guard_expr=f'probe == 0 and epoch == grant_epoch and tick > seen and ({condition})',
                        effects=[dict(bind=k, from_field=v) for k, v in mapping.items()])

        # Guards see the same old tuple. Only an inactive slot can take a new proposal.
        package['rules'] = [
            bind('advance', 'tick > 0', latest='tick'),
            bind('take', f'epoch != owner_epoch or reset == 1 or focus == 0 or tick >= start + {LIMIT}',
                 opening='tick', selected='proposal', authorized='epoch'),
            bind('disagree', f'epoch == owner_epoch and reset == 0 and focus > 0 and tick < start + {LIMIT} '
                 'and cue > 0 and cue != focus',
                 conflict='tick'),
            dict(id='respond', trigger=dict(kind='frame', projection='evidence'),
                 guard_expr='probe == 1 and epoch == grant_epoch and owner_epoch == grant_epoch '
                            'and focus > 0 and clash < start and busy == 0 and cue == focus',
                 effects=[dict(append_to='records', fields=['cue'], max_entries=16)])]
        preset['attach_rules'] = [r['id'] for r in package['rules']]
        self.names = self.compile(story, package)
        return {self.names[name]['scope']: dict(fields={self.slots[k]: 0 for k in stored.values()})
                for name in ('viewer', 'other')}

    def setUp(self):
        initial = self.compile_activity()
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'activity.db'
        self.connect()
        self.rt = PersistentRuntime.create(self.ir, lambda: self.access, self.store, initial=initial)

    def connect(self):
        self.store = ProgramStore(self.path)
        self.addCleanup(self.store.close)

    def frame_for(self, tick, cue=0, *, match=False, reset=False, probe=False, name='viewer', epoch=1):
        sid = self.names[name]['scope']
        route, = [i for i, r in enumerate(self.ir['meta_topology']['routes']) if r['target'] == sid]
        fields = dict(local=True, sight=True, tick=tick, cue=cue, proposal=cue if match and not reset else 0,
                      reset=int(reset), probe=int(probe), epoch=epoch)
        return [dict(op='assign', scope=self.source, fields={self.slots[k]: v for k, v in fields.items()}),
                dict(op='window', scope=sid, routes=[route], arbitration='a0')]

    def feed(self, *args, **options):
        self.rt.commit(self.frame_for(*args, **options), expected_revision=self.rt.revision)

    def responds(self, cue, name='viewer'):
        slot = self.names[name]
        epoch = self.rt.view(slot['scope'])['metrics'][slot['metrics']['grant_epoch']]
        preview = self.rt.preview(self.frame_for(0, cue, probe=True, name=name, epoch=epoch))
        return any('append_to' in e for e in preview['events'])


class LifecycleTest(ActivityGraph, unittest.TestCase):
    def test_two_slots_pause_resume_and_close_independently(self):
        self.feed(1, 1, match=True)
        self.feed(1, 2, match=True, name='other')
        busy = dict(scope=self.target, op='gauge', metric=self.names['viewer']['metrics']['busy'])
        for value in (1, 0):
            self.rt.commit([dict(busy, value=value)], expected_revision=self.rt.revision)
            self.assertEqual(self.responds(1), not value)
            self.assertTrue(self.responds(2, 'other'))
        self.feed(2, reset=True)
        self.assertFalse(self.responds(1))
        self.assertTrue(self.responds(2, 'other'))

    def test_local_epoch_change_invalidates_without_a_delivery(self):
        self.feed(1, 1, match=True)
        granted = self.access
        self.access = replace(granted, routes=frozenset())
        update = dict(scope=self.target, op='gauge', metric=self.names['viewer']['metrics']['grant_epoch'], value=2)
        self.rt.commit([update], expected_revision=self.rt.revision)
        self.access = granted
        self.assertFalse(self.responds(1))
        self.feed(2, 1, match=True, epoch=1)
        self.assertFalse(self.responds(1))
        self.feed(3, 2, match=True, epoch=2)
        self.assertTrue(self.responds(2))

    def test_reopen_fork_and_duplicate_do_not_renew_activity(self):
        self.feed(1, 1, match=True)
        self.store.fork('main', 'side', self.rt.revision)
        self.feed(2, 2, match=True)
        self.feed(3, 1, match=True)
        self.store.close()
        self.connect()
        self.rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store)
        self.assertFalse(self.responds(1) or self.responds(2))
        self.rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store, 'side')
        self.assertTrue(self.responds(1))
        for tick in (1, 2, 3, 4):
            self.feed(tick, 1, match=True)
        self.assertTrue(self.responds(1))
        self.feed(5, 1)
        self.assertFalse(self.responds(1))

    def test_regrant_alone_does_not_erase_old_state(self):
        self.feed(1, 1, match=True)
        granted = self.access
        self.access = replace(granted, routes=frozenset())
        with self.assertRaises(PermissionError):
            self.feed(2, reset=True)
        self.access = granted
        # Counterexample: revocation blocks the very route that would clear the slot.
        self.assertTrue(self.responds(1))
        self.feed(2, reset=True)
        self.assertFalse(self.responds(1))


class TriggerTest(ActivityGraph, DecisionFixture, unittest.TestCase):
    def prepare(self, sound='open'):
        facts = state.initial(seed=19)
        if sound != 'open':
            facts['components']['character:anna']['play.SensoryDeprivation'] = dict(
                sight='open', sound=sound, touch='open', speech='open', mobility='limited',
                state='active', safe_signal='暂停', duration=10)
        self.start(*(promise(i, words=OFFER.format(mark)) for i, mark in enumerate(MARKS)),
                   changes=conditions(), facts=facts,
                   links=[evidence(WHO), evidence(WHO, key='second', source='line1')])
        for size in (32, 32, 32, 30):
            self.play(*(say(i) for i in range(size)))

    def prefix(self, actions):
        # Reference only. Materialize an earlier action prefix on this exact parent,
        # never count its synthetic receipt as an actual new input.
        if not actions:
            return sample(timeline.local_reader(self.db, timeline.active(self.db)[1]))
        before = self.db.info()
        self.db.begin(write=True)
        try:
            snapshot = sample(self.play(*actions))
        finally:
            self.db.rollback()
        self.assertEqual(self.db.info(), before)
        return snapshot

    def deliver(self, *actions, minutes=0):
        self.assertFalse(minutes and actions)  # Time advances separately in this trial.
        before = self.db.info()
        branch = before['active']
        opts = dict(branch=branch, expected=before['branches'][branch], request_id=f"sample{before['next']}")
        prior = [self.prefix(actions[:i]) if act['type'] == 'speech.Say' else None
                 for i, act in enumerate(actions)]
        draft = turn(*actions, minutes=minutes)
        result = self.db.play(draft, **opts)
        self.assertFalse(result['replayed'])
        node = result['result']['node']
        view = timeline.local_reader(self.db, node)
        outcomes = view.full()['turn']['outcomes']
        self.assertEqual([r['id'] for r in outcomes], [a['id'] for a in actions])
        root = game._root(view.hot, WHO)
        active = retained.local(view, root)['active']
        turn_id = view.hot['tracking']['turn']
        generation = view.hot['generations']['character:' + WHO]
        tick = self.rt.view(self.target)['metrics'][self.names['viewer']['metrics']['seen']]
        commands = []
        if minutes:
            commands.extend(self.frame_for(tick + 1, reset=True))
        for i, (outcome, baseline) in enumerate(zip(outcomes, prior, strict=True)):
            if outcome['type'] == 'spatial.Move':
                # Movement of the fixed peer invalidates continuity, even on return.
                self.assertEqual(outcome['roles']['actor'], 'character:tursom')
                tick += 1
                commands.extend(self.frame_for(tick, reset=True))
                continue
            self.assertEqual(outcome['type'], speech.LOCAL)
            origin = json.dumps(dict(node=node, ordinal=i, save_id=before['save_id']), separators=(',', ':'))
            seq = view.get(f'@scope/ingress/{WHO}/{generation}/{origin}')
            if seq is None:
                continue
            self.assertTrue(active[str(seq)]['detail'])
            (_, row), = recall._read(view, WHO, root + recall.ROWS + '/', [seq], active)
            self.assertEqual(row['turn'], turn_id)
            scope, peer, _, codes = baseline
            self.assertEqual(root, scope)
            row = retained.available(row, active, automatic=True, turn=turn_id, minute=view.now)
            projected = retained.project(row, layered=True, turn=turn_id, minute=view.now)
            cue = 0
            if (row['precision'] == 'clear' and row.get('cues', {}).get('visual/1') == peer
                    and projected['fidelity'] == 'verbatim' and projected['source'] == 'perceived'):
                cue = CODE.get(HEARD.get(projected['summary']), 3)
            tick += 1
            commands.extend(self.frame_for(tick, cue, match=all(codes) and codes.count(cue) == 1))
        if commands:
            self.rt.commit(commands, expected_revision=self.rt.revision)
        self.assertTrue(self.db.play(draft, **opts)['replayed'])
        if commands:
            previous = self.rt.view(self.target)['fields']
            self.rt.commit(commands, expected_revision=self.rt.revision)
            self.assertEqual(self.rt.view(self.target)['fields'], previous)
        return view

    def test_triggering_receipt_can_evict_the_very_detail_it_uses(self):
        self.prepare()
        self.assertFalse(self.responds(1))
        view = self.deliver(request_mark('红线'))
        self.assertEqual(sample(view)[-1].count(0), 1)
        self.assertTrue(self.responds(1))
        self.deliver(request_mark('蓝线'))
        self.assertFalse(self.responds(1) or self.responds(2))

    def test_previous_eviction_is_not_undone_in_one_turn_or_two(self):
        self.prepare()
        parent = timeline.active(self.db)[1]
        self.store.fork('main', 'split', self.rt.revision)
        red = request_mark('红线', 1)
        self.deliver(say(0), red)
        self.assertFalse(self.responds(1))
        timeline.mark(self.db, 'split', parent, branch=True)
        self.rt = PersistentRuntime.open(self.ir, lambda: self.access, self.store, 'split')
        self.deliver(say(0))
        self.deliver(red)
        self.assertFalse(self.responds(1))

    def test_muffled_and_undelivered_requests_do_not_open(self):
        for sound in ('reduced', 'blocked'):
            self.prepare(sound)
            view = self.deliver(request_mark('红线'), say(1))
            received = view.get(game._root(view.hot, WHO) + 'observations/next') - 128
            self.assertEqual(received, 2 if sound == 'reduced' else 1)
            self.assertFalse(self.responds(1))

    def test_same_turn_followup_and_minute_boundary(self):
        self.prepare()
        self.deliver(request_mark('红线'), request_mark('红线', 1))
        self.assertTrue(self.responds(1))
        self.deliver(minutes=1)
        self.assertFalse(self.responds(1))
        self.deliver(request_mark('红线'))
        self.assertFalse(self.responds(1))

    def test_same_turn_departure_and_return_still_close_the_slot(self):
        self.prepare()
        self.deliver(request_mark('红线'))
        self.assertTrue(self.responds(1))
        away = action('spatial.Move', 'tursom', route=['cafe'])
        back = dict(action('spatial.Move', 'tursom', route=['street']), id='back')
        view = self.deliver(away, back, request_mark('红线'))
        self.assertEqual(view.full()['characters']['tursom']['spatial']['scene'], 'street')
        self.assertFalse(self.responds(1))
