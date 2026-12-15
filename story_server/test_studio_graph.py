"""Studio discovery and topology contracts on isolated temporary slots."""

from copy import deepcopy
import os
from unittest.mock import patch

from .service import bridge, story
from .studio_catalog import catalog
from .test_http import IsolatedHTTP, MAIN, SAVE, SIDE, TURN
from worldgraph import WorldGraph


class StudioGraphHTTP(IsolatedHTTP):
    def start(self):
        with patch.dict(os.environ, STORY_AUTHOR_TOKEN='author'):
            super().start()

    def graph(self, base, path=MAIN, *, regenerate=False, token='admin', expected=200):
        url = f"{path}/studio/graph?version={base['version']}&regenerate={str(regenerate).lower()}"
        return self.call(url, token=token, expected=expected)

    def test_admin_only_and_required_version(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        base = self.call(MAIN + '/studio', token='admin')
        for token, status in [(None, 401), ('bad', 401), ('game', 403), ('author', 403)]:
            self.graph(base, token=token, expected=status)
        self.call(MAIN + '/studio/graph', token='admin', expected=422)
        self.graph({'version': 'bad'}, expected=422)
        self.graph(base, SIDE, expected=404)
        self.graph(base, regenerate=True, expected=400)
        self.call(SAVE + '/fork', {'branch': 'side'}, 'admin')
        self.graph(base, SIDE, expected=409)
        side = self.call(SIDE + '/studio', token='admin')
        self.assertEqual(self.graph(side, SIDE)['version'], side['version'])
        self.assertEqual(self.graph(base)['node'], base['node'])
        with story.database(story.slot('测试档')) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM nodes').fetchone(), (1,))
            self.assertEqual(db.execute('SELECT count(*) FROM turn_receipts').fetchone(), (0,))
        self.assertIsNone(story.active_name())

    def test_regenerated_parent_and_multigraph(self):
        bridge.create_new_save('测试档', 'herbalist', switch_to=False)
        base = self.call(MAIN + '/studio', token='admin')
        original = self.graph(base)
        loop = dict(type='graph.Loop', source='node:gem', target='node:gem')
        graph = {
            'node_types': {'graph.Gem': {'fields': {}}}, 'nodes': {'gem': {'type': 'graph.Gem'}},
            'edge_types': {'graph.Loop': dict(source='graph.Gem', target='graph.Gem', unique=False, allow_self=True)},
            'edges': {'first': loop, 'second': dict(loop, enabled=False)},
            'events': {'glow': dict(summary='亮光', participants=['traveler'], witnesses=['keeper'],
                                    perspectives={'keeper': '我看见了亮光。'})},
        }
        self.call(MAIN + '/turns', dict(version=base['version'], turn=dict(TURN, graph=graph), request_id='graph'))
        head = self.call(MAIN + '/studio', token='admin')
        parent = self.call(MAIN + '/studio?regenerate=true', token='admin')
        self.graph(base, expected=409)
        self.graph(head, regenerate=True, expected=409)
        self.graph(parent, expected=409)
        self.assertEqual(self.graph(parent, regenerate=True), dict(original, version=parent['version']))
        self.assertEqual(parent['catalog'], base['catalog'])
        result = self.graph(head)
        self.assert_topology(head, result)
        loops = {e['ref']: e['enabled'] for e in result['links'] if e['source'] == e['target'] == 'node:gem'}
        self.assertEqual(loops, {'edge:first': True, 'edge:second': False})
        self.assertIn(dict(ref='event:glow', type='core.Event', path=['graph', 'events', 'glow']), result['vertices'])
        self.assertIn(dict(source='character:keeper', target='event:glow', type='core.Witnessed', enabled=True),
                      result['links'])

    def assert_topology(self, studio, result):
        state = studio['snapshot']
        world = WorldGraph(state)
        self.assertEqual(set(result), {'version', 'node', 'vertices', 'links'})
        self.assertEqual((result['version'], result['node']), (studio['version'], studio['node']))
        self.assertCountEqual([(v['ref'], v['type']) for v in result['vertices']], world._index.nodes(data='type'))
        self.assertCountEqual([(e['source'], e['target'], e['type']) for e in result['links']],
                              world._index.edges(data='type'))
        objects = {row['ref']: row for row in studio['catalog']['objects']}
        self.assertEqual(len(objects), len(studio['catalog']['objects']))
        self.assertEqual(set(objects), {v['ref'] for v in result['vertices']} |
                         {e['ref'] for e in result['links'] if 'ref' in e})
        for row in [*result['vertices'], *result['links']]:
            if 'source' in row:
                self.assertIsInstance(row['enabled'], bool)
                self.assertFalse(set(row) - {'source', 'target', 'type', 'enabled', 'ref', 'path'})
            if 'ref' in row:
                self.assertEqual(objects[row['ref']], {k: row[k] for k in ('ref', 'type', 'path')})
                value = state
                for key in row['path']:
                    value = value[key]
        exported = world.topology()
        exported['vertices'][0]['path'].clear()
        exported['links'][0]['source'] = 'changed'
        self.assertEqual(world.topology(), {k: result[k] for k in ('vertices', 'links')})

    def test_catalog_paths_native_links_and_property_preview(self):
        bridge.create_new_save('测试档', 'pilbara', seed=0, switch_to=False)
        base = self.call(MAIN + '/studio', token='admin')
        state, data = base['snapshot'], base['catalog']
        self.assertEqual(data['format'], 'studio/1')
        self.assertTrue(data['operations'])
        self.assertEqual(data['bindings'], [dict(collection=k, fieldPath=['properties'], mode='turn',
                                                adapter='graph.property_edits') for k in ('nodes', 'edges')])
        result = self.graph(base)
        self.assert_topology(base, result)
        self.assertCountEqual([v['path'] for v in result['vertices'] if v['type'] == 'core.Facility'],
                              [['scenes', key, 'facilities', name] for key, room in state['scenes'].items()
                               for name in room['facilities'] or {}])
        for key, door in state['passages'].items():
            arcs = [e for e in result['links'] if e.get('ref') == 'passage:' + key]
            self.assertCountEqual(arcs, [dict(source='scene:' + door[a], target='scene:' + door[b],
                                              type='core.Passage', enabled=door['door'] == 'open',
                                              ref='passage:' + key, path=['passages', key])
                                         for a, b in [('a', 'b'), ('b', 'a')]])
        for pair in state['relationships']:
            self.assertIn(dict(ref='relationship:' + pair, type='core.Feelings', path=['relationships', pair]),
                          data['objects'])
        self.assertIn(dict(ref='node:basalt_seal', type='pilbara.BasaltSeal', path=['graph', 'nodes', 'basalt_seal']),
                      data['objects'])
        edits = {'node:basalt_seal': {'integrity': 65}}
        body = dict(version=base['version'], draft=dict(TURN, minutes=0, graph={'property_edits': edits}))
        preview = self.call(MAIN + '/studio/preview', body, 'admin')
        self.assertIn(dict(path=['graph', 'nodes', 'basalt_seal', 'properties', 'integrity'], before=68, after=65),
                      preview['diff'])
        self.assertEqual(self.graph(base), result)

        state['future.group'] = [{'id': 'a.b'}]
        state['nodes'] = {'unrelated': {}}
        state['graph']['extra'] = {'a->b': {}}
        state['resources']['waiting'] = {}
        before = deepcopy(state)
        extended = catalog(state)
        self.assertEqual(state, before)
        self.assertEqual(extended['bindings'], data['bindings'])
        rows = {tuple(row['path']): row for row in extended['collections']}
        self.assertEqual([p for p, row in rows.items() if row['id'] == 'nodes'], [('graph', 'nodes')])
        self.assertEqual({path[0] for path in rows}, set(state))
        self.assertEqual({p[1] for p in rows if p[0] == 'graph'}, set(state['graph']))
        for path, shape in [(('future.group',), 'list'), (('world',), 'record'), (('pending',), 'list'),
                            (('graph', 'extra'), 'map'), (('resources', 'waiting'), 'map')]:
            self.assertEqual(rows[path]['shape'], shape)
