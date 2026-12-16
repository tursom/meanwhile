"""Registered references across writes, partial snapshots and lifetime boundaries."""

from copy import deepcopy
from types import SimpleNamespace
import unittest

from contracts import default_rules
from state import advance, initial, normalize
from story_sdk import Component, Event, RuleSet
from native_db import temporary
import timeline as tree
from type_modules import reflect
from type_system.values import capabilities, reference_target, resolve_value
import visits


TTL = {'policy': 'temporary', 'turns': 1}
FIELDS = {'token': 'local.token'}
DEFS = {
    'types': {'local.Token': {'base': 'core.ItemRef'}, 'local.Key': {'base': 'local.Token'}},
    'properties': {'local.token': {'type': 'local.Key', 'label': '凭据'},
                   'local.person': {'type': 'core.CharacterRef', 'label': '联系人'},
                   'local.room': {'type': 'spatial.SceneRef', 'label': '地点'}},
    'components': {'local.Holder': {'properties': FIELDS}},
    'nodes': {'local.Record': {'properties': FIELDS}},
    'edges': {'local.Link': {'source': 'core.Character', 'target': 'local.Record', 'properties': FIELDS}},
}


def turn(**fields):
    return {'input': '观察', 'narration': '观察', 'minutes': 0, **fields}


def holder(value):
    return {'local.Holder': {'token': value}}


def record(value, **fields):
    return {'type': 'local.Record', 'properties': {'token': value}, **fields}


def link(value, **fields):
    return {'type': 'local.Link', 'source': 'character:anna', 'target': 'node:log',
            'properties': {'token': value}, **fields}


class ReferenceTest(unittest.TestCase):
    def setUp(self):
        self.start = advance(initial(seed=1), turn(definitions=DEFS))

    def test_metadata_and_native_integrity(self):
        definitions = self.start['definitions']
        for name, target in [('core.CharacterRef', 'characters'), ('spatial.SceneRef', 'scenes'),
                             ('core.ItemRef', 'items'), ('local.Key', 'items'), ('std.Bounded', None),
                             ('core.Text', None), ('core.Character', None)]:
            self.assertEqual(reference_target(definitions, name), target)
        self.assertEqual(capabilities(resolve_value(definitions, 'local.Key')), {'reference', 'set'})
        entries = reflect(self.start)['entries']
        for name, prop in default_rules().catalogue.properties.items():
            self.assertEqual(definitions['properties'][name], prop.model_dump())
        self.assertIn('core.pose', entries['core.Character']['dependencies'])
        self.assertIn('core.Character', entries['core.pose']['usages'])
        forged = deepcopy(self.start)
        forged['definitions']['types']['std.Bounded'] = definitions['types']['local.Key']
        with self.assertRaises(ValueError):
            normalize(forged)
        for group, name, patch in [('types', 'core.ItemRef', {'target': 'characters'}),
                                   ('structs', 'core.Character', {'properties': {}}),
                                   ('properties', 'core.pose', {'label': '改写'}),
                                   ('types', 'local.Key', {'target': 'scenes'}),
                                   ('types', 'local.Key', {'base': 'local.Key'}),
                                   ('types', 'local.Key', {'operations': ['increase']})]:
            bad = deepcopy(self.start)
            bad['definitions'][group][name].update(patch)
            with self.subTest(name=name, patch=patch), self.assertRaises(ValueError):
                normalize(bad)

    def test_merged_targets_and_strict_edits(self):
        changes = {'items': {'ticket': {'name': '票'}}, 'scenes': {'shop': {'name': '店铺'}},
                   'world': {'extensions': {'contact': {'property': 'local.person', 'value': 'anna'},
                                            'meeting': {'property': 'local.room', 'value': 'shop'},
                                            'proof': {'property': 'local.token', 'value': 'ticket'}}}}
        saved = advance(initial(), turn(definitions=DEFS, changes=changes, components={'world': holder('ticket')},
                                       graph={'nodes': {'log': record('ticket')}, 'edges': {'note': link('ticket')}}))
        for alias, value in [('contact', 'ticket'), ('meeting', 'anna'), ('proof', 'shop'),
                             ('proof', False), ('proof', 1), ('proof', '  ')]:
            with self.subTest(alias=alias, value=value), self.assertRaises(ValueError):
                advance(saved, turn(changes={'world': {'extensions': {alias: {'value': value}}}}))
        for value in ('missing', 'anna', 1, True, {'increase': 2}):
            for draft in (turn(components={'world': holder(value)}),
                          turn(graph={'property_edits': {'node:log': {'token': value}}}),
                          turn(graph={'property_edits': {'edge:note': {'token': value}}})):
                with self.subTest(draft=draft), self.assertRaises(ValueError):
                    advance(saved, draft)
        updated = advance(saved, turn(components={'world': holder('suitcase')},
                                      graph={'property_edits': {'node:log': {'token': 'suitcase'}}}))
        self.assertEqual(updated['components']['world'], holder('suitcase'))
        self.assertEqual(updated['graph']['nodes']['log']['properties']['token'], 'suitcase')

    def test_permissions_and_invalid_initial_values(self):
        for constraints in ({'operations': ['increase']}, {'min': 0}, {'target': 'characters'}):
            with self.subTest(constraints=constraints), self.assertRaises(ValueError):
                advance(self.start, turn(definitions={'types': {'local.Bad': {'base': 'local.Key', **constraints}}}))
        for draft in (turn(components={'world': holder('missing')}),
                      turn(graph={'nodes': {'log': record('missing')}}),
                      turn(changes={'world': {'extensions': {'proof': {'property': 'local.token', 'value': 'anna'}}}})):
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                advance(self.start, draft)
        defs = deepcopy(DEFS)
        defs['types']['local.Key']['operations'] = []
        saved = advance(initial(), turn(definitions=defs, graph={'nodes': {'log': record('suitcase')}},
                                        changes={'items': {'ticket': {'name': '票'}}, 'world': {'extensions': {
                                            'proof': {'property': 'local.token', 'value': 'ticket'}}}}))
        for draft in (turn(graph={'nodes': {'log': record('ticket')}}),
                      turn(changes={'world': {'extensions': {'proof': {'increase': 1}}}}),
                      turn(changes={'world': {'extensions': {'proof': {'value': 'suitcase'}}}})):
            with self.subTest(draft=draft), self.assertRaises(ValueError):
                advance(saved, draft)

    def test_references_not_numeric_in_either_rule_engine(self):
        rule = {'kind': 'adjust', 'source': 'character:anna', 'projection': 'movement', 'reach': 1,
                'target': 'local.Record', 'field': 'token', 'per_minute': 1}
        with self.assertRaisesRegex(ValueError, '数值'):
            advance(self.start, turn(graph={'rules': {'change': rule}}))
        rules = RuleSet('example', '1.0.0')

        @rules.on(Event.TimeElapsed)
        def change(ctx):
            ctx.select(Component('local.Holder')).prop('token').increase(ctx.minutes)

        saved = advance(self.start, turn(components={'world': holder('suitcase')}))
        saved['rulesets'] = [rules.compile()]
        with self.assertRaisesRegex(ValueError, '数值'):
            advance(saved, turn(minutes=1))

    def test_remote_target_in_window_preview_and_commit(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, initial(seed=1))
        remote = {'scenes': {'island': {'name': '岛'}}, 'items': {
            'key': {'name': '钥匙', 'location': {'scene': 'island', 'relation': 'at'}}}}
        node = tree.play(db, turn(definitions=DEFS, changes=remote, graph={'nodes': {'log': record('key')}}))
        self.assertIn('key', tree.window(db, node, context=True)['items'])
        draft = turn(components={'world': holder('key')})
        self.assertIn('key', tree.reader(db, node).preview(draft)['items'])
        head = tree.play(db, draft)
        self.assertEqual(tree.load(db, head), advance(tree.load(db, node), draft))
        with self.assertRaises(ValueError):
            tree.play(db, turn(components={'world': holder('missing')}))
        self.assertEqual(tree.position(db)[1], head)

    def test_live_owners_and_expiring_edges(self):
        items = {key: {'name': key, 'lifecycle': TTL} for key in ('a', 'b', 'c', 'd', 'e')}
        saved = advance(self.start, turn(changes={'items': items, 'world': {'extensions': {
            'proof': {'property': 'local.token', 'value': 'a', 'lifecycle': {'policy': 'temporary', 'turns': 2}}}}},
            components={'item:a': holder('b'), 'edge:note': holder('e')},
            graph={'nodes': {'log': record('c')}, 'edges': {'note': link('d')}}))
        kept = advance(saved, turn())
        self.assertTrue(items.keys() <= kept['items'].keys())
        released = advance(kept, turn(graph={'edges': {'note': link('d', lifecycle=TTL)}}))
        self.assertFalse({'a', 'b'} & released['items'].keys())
        self.assertNotIn('item:a', released['components'])
        expired = advance(released, turn())
        self.assertEqual(items.keys() & expired['items'].keys(), {'c'})
        self.assertNotIn('edge:note', expired['components'])
        self.assertNotIn('c', advance(expired, turn(graph={'nodes': {'log': None}}))['items'])

    def test_expiring_registered_property_releases_item(self):
        prop = {'type': 'local.Key', 'label': '借据', 'lifecycle': {'minutes': 3, 'on_expire': 'remove'}}
        saved = advance(self.start, turn(definitions={'properties': {'local.loan': prop}}, changes={
            'items': {'book': {'name': '书', 'lifecycle': TTL}},
            'world': {'extensions': {'loan': {'property': 'local.loan', 'value': 'book'}}}}))
        kept = advance(saved, turn(minutes=2))
        self.assertIn('book', kept['items'])
        expired = advance(kept, turn(minutes=1))
        self.assertNotIn('loan', expired['world']['extensions'])
        self.assertNotIn('book', expired['items'])

    def test_dead_cycles_and_weak_edge_owners(self):
        items = {key: {'name': key, 'lifecycle': TTL} for key in ('a', 'b', 'c')}
        saved = advance(self.start, turn(changes={'items': items}, components={
            'item:a': holder('b'), 'item:b': holder('a'), 'edge:note': holder('c')}, graph={
            'nodes': {'log': record('a', lifecycle=TTL)}, 'edges': {'note': link('b')}}))
        dead = advance(saved, turn())
        self.assertFalse(items.keys() & dead['items'].keys())
        self.assertEqual(dead['components'], self.start['components'])
        rooted = advance(saved, turn(graph={'edges': {'note': link('b', strength='strong')}}))
        self.assertTrue(items.keys() <= rooted['items'].keys())
        with self.assertRaises(ValueError):
            advance(saved, turn(graph={'property_edits': {'node:log': {'token': 'missing'}}}))

    def test_travel_drops_source_bound_item_extensions(self):
        extensions = {'ref': {'property': 'local.token', 'value': 'suitcase'},
                      'sender': {'type': 'core.CharacterRef', 'value': 'anna', 'label': '寄件人', 'audience': 'public'},
                      'weight_hint': {'type': 'std.Bounded', 'min': 1, 'max': 3, 'value': 2, 'label': '轻重',
                                      'audience': 'public'}}
        source = advance(self.start, turn(changes={'items': {'cigarette': {'extensions': extensions}}}))
        args = SimpleNamespace(who='anna', alias='guest', mode='travel', source='source',
                               memories=False, relationship=False, item=['cigarette'])
        visited = visits.arrive(initial(), source, 0, args)
        self.assertEqual(set(visited['items']['guest__cigarette']['extensions']), {'weight_hint'})
        self.assertEqual(set(source['items']['cigarette']['extensions']), set(extensions))

    def test_departure_cannot_leave_dangling_references(self):
        args = SimpleNamespace(who='anna', alias='guest', mode='guest', source='source',
                               memories=False, relationship=False, item=[])
        visited = visits.arrive(self.start, self.start, 0, args)
        saved = advance(visited, turn(changes={'world': {'extensions': {
            'contact': {'property': 'local.person', 'value': 'guest'}}}}))
        with self.assertRaisesRegex(ValueError, 'guest'):
            visits.depart(saved, 'guest')
        cleared = advance(saved, turn(changes={'world': {'extensions': {'contact': None}}}))
        self.assertNotIn('guest', visits.depart(cleared, 'guest')['characters'])
