"""Privileged object identity and the actual private response path."""

import json
from unittest.mock import Mock, patch

from runtime.bindings import EpistemicBindingTable, INDEX, PREFIX, key
from runtime.cognition_scheduler import CognitionScheduler
from runtime.subjective_patch import audit_key, root
from test_recall_pages import turn
from test_spatial_actions import action, DOLL, GIVE
from test_timers import graph
import timeline
from .test_cognition_scheduler import ConversationCase
from .test_phenomenal import normalize


ITEM = 'item:' + DOLL
PERSON = 'character:bob'
GRAPH = root('anna', 1) + 'graph'
TABLE = key('anna', 1)


class BindingTest(ConversationCase):
    def connect(self, mode='rw'):
        super().connect(mode)
        self.table = EpistemicBindingTable(self.db)

    def setUp(self):
        super().setUp()
        _, session = self.api.open('main', 'anna')
        create = [dict(ref='$thing', kind='subjective.Entity', content='随身物品', affordance='inventory.Hold'),
                  dict(ref='$other', kind='subjective.Entity', content='另一个印象')]
        receipt = self.api.submit('main', session.registry.token, dict(operations=dict(create=create)))
        self.db.fork('plain', receipt['node'])

    def records(self):
        head = self.db.info()['branches']['main']['head']
        return self.db._call('read', node=head, section='private')

    def payload(self, branch):
        env, box = self.api.open(branch, 'anna')
        return normalize(box.registry, env['payload'])[0]

    def test_many_to_many_private_reopen_and_fork(self):
        before = self.records()
        for node, target in [('n2', ITEM), ('n2', PERSON), ('n3', PERSON), ('n3', 'scene:street')]:
            result = self.table.bind('main', 'anna', node, target)
            self.assertNotIn(target, str(result))
            self.assertNotIn(target, str(self.db.read(result['node'], 'turn')))
        after = self.records()
        self.assertEqual({k for k in after if k.startswith(PREFIX)}, {TABLE, INDEX})
        self.assertEqual(before, {k: v for k, v in after.items() if not k.startswith(PREFIX)})
        self.db.close()
        self.connect()
        self.assertEqual(self.table.targets('main', 'anna', 'n2'), {ITEM: 1, PERSON: 1})
        self.assertEqual(self.table.subjects('main', PERSON), [('anna', 1, 'n2'), ('anna', 1, 'n3')])
        self.assertFalse(self.table.targets('plain', 'anna', 'n2'))
        self.assertFalse(self.table.subjects('plain', PERSON))
        payload = self.payload('main')
        self.assertEqual(payload, self.payload('plain'))
        for hidden in (DOLL, PERSON, PREFIX):
            self.assertNotIn(hidden, str(payload))
        self.table.bind('main', 'anna', 'n2', PERSON, remove=True)
        self.assertEqual(self.table.targets('main', 'anna', 'n2'), {ITEM: 1})
        self.assertEqual(self.table.subjects('main', PERSON), [('anna', 1, 'n3')])

    def hold(self, scheduler):
        window = self.ask(scheduler)
        (_, env, session), = scheduler.dispatch(budget=1)
        entity, = [row for row in env['payload']['self_identity'] if row.get('affordance')]
        attempt = dict(operation='inventory.Hold', arguments=dict(item=entity['ref'], hand='left'))
        scheduler.answer(session.registry.token, dict(graph_patch=dict(operations={}), action_attempts=[attempt]))
        result = scheduler.resume(window)
        return self.db.read(result['node'], 'characters', 'anna', 'hands', 'left')

    def test_hold_after_reopen_without_resolver(self):
        self.table.bind('main', 'anna', 'n2', ITEM)
        self.db.close()
        self.connect()
        self.assertEqual(self.hold(self.scheduler), DOLL)
        self.assertEqual(self.table.targets('main', 'anna', 'n2'), {ITEM: 1})
        self.assertNotIn(DOLL, str(self.payload('main')))

    def test_owner_change_is_not_a_subject_update_or_a_rebind_on_return(self):
        for node in ('n2', 'n3'):
            self.table.bind('main', 'anna', node, ITEM)
        before = self.records()
        timeline.play(self.db, turn(GIVE, minutes=0))
        timeline.play(self.db, turn(action('inventory.Give', 'tursom', DOLL, 'anna'), minutes=0))
        after = self.records()
        self.assertNotIn(INDEX, after)
        self.assertEqual(after[TABLE], {})
        self.assertEqual(after[PREFIX + 'detached/anna/1']['n2'][ITEM], dict(status='detached', generation=1))
        for path in (GRAPH, audit_key('anna', 1)):
            self.assertEqual(before[path], after[path])
        legacy = Mock(return_value=DOLL)
        self.assertIsNone(self.hold(CognitionScheduler(self.api, resolve_item=legacy)))
        legacy.assert_not_called()

    def test_ambiguous_items_cannot_be_disambiguated_by_possession(self):
        for target in (ITEM, 'item:cigarette'):
            self.table.bind('main', 'anna', 'n2', target)
        legacy = Mock(return_value=DOLL)
        self.assertIsNone(self.hold(CognitionScheduler(self.api, resolve_item=legacy)))
        legacy.assert_not_called()

    def test_same_turn_owner_round_trip_detaches(self):
        self.table.bind('main', 'anna', 'n2', ITEM)
        give_back = dict(action('inventory.Give', 'tursom', DOLL, 'anna'), id='back')
        timeline.play(self.db, turn(GIVE, give_back, minutes=0))
        self.assertFalse(self.table.targets('main', 'anna', 'n2'))
        self.db.undo('main', self.db.info()['branches']['main'])
        self.assertEqual(self.table.targets('main', 'anna', 'n2'), {ITEM: 1})
        self.assertNotIn(PREFIX + 'detached/anna/1', self.records())

    def test_location_change_detaches_only_that_object(self):
        items = dict(bag=dict(name='包'), note=dict(name='信', location=dict(target='bag', relation='inside')))
        timeline.play(self.db, turn(minutes=0, changes=dict(items=items)))
        for target in ('item:note', 'item:bag', PERSON):
            self.table.bind('main', 'anna', 'n2', target)
        timeline.play(self.db, turn(action('inventory.PickUp', 'anna', 'bag'), minutes=0))
        self.assertEqual(self.table.targets('main', 'anna', 'n2'), {PERSON: 1})
        self.assertFalse(self.table.subjects('main', 'item:note'))

    def test_tombstone_and_recreation_do_not_revive_an_old_binding(self):
        gem = {k: v for k, v in graph().items() if k in ('node_types', 'nodes')}
        timeline.play(self.db, turn(minutes=0, graph=gem))
        self.table.bind('main', 'anna', 'n2', 'node:gem')
        timeline.play(self.db, turn(minutes=0, graph=dict(nodes=dict(gem=None))))
        self.assertFalse(self.table.targets('main', 'anna', 'n2'))
        with self.assertRaises(ValueError):
            self.table.bind('main', 'anna', 'n2', 'node:gem')
        timeline.play(self.db, turn(minutes=0, graph=dict(nodes=gem['nodes'])))
        self.assertFalse(self.table.subjects('main', 'node:gem'))
        self.table.bind('main', 'anna', 'n2', 'node:gem', target_generation=2)
        self.assertEqual(self.table.targets('main', 'anna', 'n2'), {'node:gem': 2})

    def test_invalid_endpoints_and_stale_incarnations_are_atomic(self):
        before = self.db.info()
        for node, target, options in [('n0', ITEM, {}), ('n1', ITEM, {}), ('n9', PERSON, {}),
                                      ('n2', DOLL, {}), ('n2', 'world', {}), ('n2', 'item:missing', {}),
                                      ('n2', ITEM, dict(generation=2)), ('n2', ITEM, dict(target_generation=2))]:
            with self.subTest(node=node, target=target), self.assertRaises(ValueError):
                self.table.bind('main', 'anna', node, target, **options)
            self.assertEqual(before, self.db.info())

    def test_native_rejects_tampered_bind_and_ordinary_private_write(self):
        self.table.bind('main', 'anna', 'n2', ITEM)
        before = self.db.info()
        settle = self.db._settle

        def tamper(candidate, outcome, preview):
            data = json.loads(outcome)
            mutate(data['private'])
            return settle(candidate, json.dumps(data), preview)

        for mutate in (lambda p: p[TABLE]['n2'].clear(), lambda p: p[TABLE]['n3'].update({PERSON: 2}),
                       lambda p: p[INDEX].clear(), lambda p: p[GRAPH]['nodes']['n3'].update(content='changed'),
                       lambda p: p[audit_key('anna', 1)].update(extra={}), lambda p: p.update({PREFIX + 'other': {}})):
            with patch.object(self.db, '_settle', tamper), self.assertRaises(ValueError):
                self.table.bind('main', 'anna', 'n3', PERSON)
            self.assertEqual(before, self.db.info())
        for mutate in (lambda p: p.pop(INDEX), lambda p: p.pop(TABLE), lambda p: p.update({PREFIX + 'x': {}})):
            with patch.object(self.db, '_settle', tamper), self.assertRaises(ValueError):
                timeline.play(self.db, turn(minutes=0))
            self.assertEqual(before, self.db.info())
