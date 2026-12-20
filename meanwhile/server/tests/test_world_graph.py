"""World graph HTTP endpoint, pack-level pruning, BFS expansion, and strict redaction."""
from pathlib import Path

from meanwhile.contracts import AuthorityToken, ScopeGrant
from meanwhile.contracts.studio import StudioConfig
from meanwhile.sdk.mw import read_packs
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.test_blueprint_host import ROOT, W, _owner
from pydantic import TypeAdapter


PACKS = Path(__file__).resolve().parents[3] / 'packs'


def _ref(id_, kind='node', scope='main'):
    return {'origin': 'persistent', 'scope': scope, 'id': {'kind': kind, 'id': id_}}


def _ref_val(id_, kind='node', scope='main'):
    return {'t': 'ref', 'v': _ref(id_, kind, scope)}


def _apply(s, rev, request_id, op, args):
    body = {
        'branch': 'main',
        'expected_rev': rev,
        'batch': {
            'request_id': request_id,
            'commands': [{'action': op, 'scope': 'main', 'args': args}],
        },
    }
    preview = s.call(W + '/story/author/preview', body, 'author')
    return s.call(W + '/story/author/apply', {
        **body,
        'approval': preview['approval'],
        'confirm': True,
    }, 'author')


def test_nightbus_world_graph_pruning_bfs_and_studio_preset():
    defaults = read_packs(PACKS)
    with ephemeral_server(store_backend='sqlite') as s:
        s.app.state.deployment.packs = PACKS
        _owner(s).host.defaults = defaults
        s.call(ROOT, {
            'id': 'world',
            'packs': ['story.nightbus'],
            'initial_nodes': {'main': ['ward', 'passenger']},
        }, 'manage')

        # Studio config loads nightbus's pruned station_graph module cleanly.
        cfg = s.call(W + '/studio-config', token='manage')
        assert cfg['source'] == 'composed'
        validated = TypeAdapter(StudioConfig).validate_python(cfg['configs'][0])
        station = validated['modules']['station_graph']
        assert station['kind'] == 'world_graph'
        assert station['filter']['node_comps'] == ['std.spatial.Scene']
        assert station['filter']['edge_comps'] == ['std.spatial.Route']
        assert station['display']['lock_filters'] is True

        r1 = _apply(s, cfg['at'], 'init-1', 'story.nightbus.InitStation', {'ward': _ref_val('ward')})
        assert r1['status'] == 'committed'
        r2 = _apply(s, r1['revision'], 'wake-1', 'story.nightbus.WakePassenger', {
            'passenger': _ref_val('passenger'),
            'ward': _ref_val('ward'),
            'name': {'t': 'str', 'v': '林晚'},
            'skill': {'t': 'str', 'v': '听风'},
            'promise': {'t': 'str', 'v': '记下站钟'},
            'gesture': {'t': 'str', 'v': '扶门框'},
        })
        assert r2['status'] == 'committed'
        rev = r2['revision']

        # Full graph includes the three isolated signal pulses at the station.
        beacons = {'beacon_violet', 'beacon_green', 'beacon_red'}
        full = s.call(W + '/graph', {'branch': 'main'}, 'game')
        full_ids = {n['id']['id']['id'] for n in full['nodes']}
        assert {'ward', 'hall', 'nursery', 'skylight', 'gallery', 'platform', 'yard', 'passenger', *beacons} <= full_ids
        assert 'std.spatial.Scene' in full['node_comps']
        assert 'std.spatial.Route' in full['edge_comps']
        assert full['truncated'] is False

        # Pruned spatial map view returns strictly the 7 station scenes and 7 routes.
        pruned = s.call(W + '/graph', {
            'branch': 'main',
            'node_comps': ['std.spatial.Scene'],
            'edge_comps': ['std.spatial.Route'],
            'include_isolated': True,
        }, 'game')
        assert {n['id']['id']['id'] for n in pruned['nodes']} == {
            'ward', 'hall', 'nursery', 'skylight', 'gallery', 'platform', 'yard'
        }
        assert len(pruned['edges']) == 7
        assert all('std.spatial.Route' in e['comps'] for e in pruned['edges'])

        # Dropping isolated nodes hides passenger and beacon in full graph.
        connected = s.call(W + '/graph', {
            'branch': 'main',
            'include_isolated': False,
        }, 'game')
        connected_ids = {n['id']['id']['id'] for n in connected['nodes']}
        assert 'passenger' not in connected_ids
        assert beacons.isdisjoint(connected_ids)
        assert 'ward' in connected_ids

        # BFS 1-hop around 'hall' returns hall + its direct neighbors (ward, nursery, gallery).
        ego = s.call(W + '/graph', {
            'branch': 'main',
            'seeds': [_ref('hall')],
            'hops': 1,
            'node_comps': ['std.spatial.Scene'],
            'edge_comps': ['std.spatial.Route'],
        }, 'game')
        assert {n['id']['id']['id'] for n in ego['nodes']} == {'hall', 'ward', 'nursery', 'gallery'}
        assert len(ego['edges']) == 3

        # Post-redaction search matches Chinese field values.
        found = s.call(W + '/graph', {
            'branch': 'main',
            'node_comps': ['std.spatial.Scene'],
            'search': '菜棚',
        }, 'game')
        assert [n['id']['id']['id'] for n in found['nodes']] == ['nursery']

        # Lock mismatch is rejected.
        try:
            s.call(W + '/graph', {'branch': 'main', 'expected_lock_id': 'sha256:' + '0' * 64}, 'game')
            assert False, 'expected version conflict'
        except Exception as exc:
            assert 'VERSION_CONFLICT' in str(exc)

        # Direct native redaction check: hidden components & redacted fields never leak or respond to probes.
        owner = _owner(s)
        owner.host.open('world')
        schema = owner.host.studio_at('world', 'main', rev)
        scene_id = schema.schemas['std.spatial.Scene'].id
        card_id = schema.schemas['story.nightbus.PassengerCard'].id
        def _graph_with_token(token, **extra):
            return owner.host.engine.blueprint('world', {
                'cmd': 'blueprint_graph',
                'branch': 'main',
                'at': rev,
                'graph': {
                    'token': token.model_dump(),
                    'include_isolated': True,
                    'node_comps': [],
                    'exclude_node_comps': [],
                    'edge_comps': [],
                    'exclude_edge_comps': [],
                    'seeds': [],
                    'hops': 0,
                    'max_nodes': 200,
                    'max_edges': 500,
                    **extra,
                },
            })

        restricted = _graph_with_token(AuthorityToken(
            principal='viewer',
            purpose='user_query',
            auth_epoch=1,
            scope_grants={
                'main': ScopeGrant(perms=['read'], hidden_comps=[card_id], redacted_fields={scene_id: ['name']}),
                'secret_other': ScopeGrant(perms=[]),
            },
        ))
        assert 'story.nightbus.PassengerCard' not in restricted['node_comps']
        ward = next(n for n in restricted['nodes'] if n['id']['id']['id'] == 'ward')
        assert 'name' not in ward['props']['std.spatial.Scene']

        # Cannot probe hidden component or redacted field value.
        probe_comp = _graph_with_token(
            AuthorityToken(
                principal='viewer',
                purpose='user_query',
                auth_epoch=1,
                scope_grants={'main': ScopeGrant(perms=['read'], hidden_comps=[card_id])},
            ),
            node_comps=['story.nightbus.PassengerCard'],
        )
        assert probe_comp['nodes'] == []

        probe_field = _graph_with_token(
            AuthorityToken(
                principal='viewer',
                purpose='user_query',
                auth_epoch=1,
                scope_grants={'main': ScopeGrant(perms=['read'], redacted_fields={scene_id: ['name']})},
            ),
            search='菜棚',
        )
        assert probe_field['nodes'] == []


def test_world_graph_edit_crud_and_guards():
    defaults = read_packs(PACKS)
    with ephemeral_server(store_backend='sqlite') as s:
        s.app.state.deployment.packs = PACKS
        _owner(s).host.defaults = defaults
        s.call(ROOT, {
            'id': 'world',
            'packs': ['story.nightbus'],
            'initial_nodes': {'main': ['ward', 'passenger']},
        }, 'manage')

        cfg = s.call(W + '/studio-config', token='manage')
        rev = cfg['at']
        lock_id = cfg['lock_id']

        # Game-only token cannot edit the graph directly.
        try:
            s.call(W + '/graph/edit', {
                'branch': 'main',
                'expected_rev': rev,
                'request_id': 'edit-denied',
                'ops': [{'op': 'create_node', 'scope': 'main', 'id': 'tea_room', 'components': {}}],
            }, 'game')
            assert False, 'expected 403 UNAUTHORIZED'
        except Exception as exc:
            assert '403' in str(exc) or 'UNAUTHORIZED' in str(exc)

        # Create node with std.spatial.Scene component and defaults.
        r1 = s.call(W + '/graph/edit', {
            'branch': 'main',
            'expected_rev': rev,
            'expected_lock_id': lock_id,
            'request_id': 'edit-create-node',
            'ops': [{
                'op': 'create_node',
                'scope': 'main',
                'id': 'tea_room',
                'components': {
                    'std.spatial.Scene': {
                        'name': {'t': 'str', 'v': '山茶歇室'},
                    },
                },
            }],
        }, 'author')
        assert r1['replayed'] is False
        assert r1['applied_ops'] == 1
        assert r1['revision'] == rev + 1

        # Idempotent replay returns same revision with replayed=True.
        replay = s.call(W + '/graph/edit', {
            'branch': 'main',
            'expected_rev': rev,
            'expected_lock_id': lock_id,
            'request_id': 'edit-create-node',
            'ops': [{
                'op': 'create_node',
                'scope': 'main',
                'id': 'tea_room',
                'components': {
                    'std.spatial.Scene': {
                        'name': {'t': 'str', 'v': '山茶歇室'},
                    },
                },
            }],
        }, 'author')
        assert replay['replayed'] is True
        assert replay['revision'] == r1['revision']

        # Stale expected_rev fails with VERSION_CONFLICT.
        try:
            s.call(W + '/graph/edit', {
                'branch': 'main',
                'expected_rev': rev,
                'request_id': 'edit-stale',
                'ops': [{'op': 'create_node', 'scope': 'main', 'id': 'stale_node', 'components': {}}],
            }, 'author')
            assert False, 'expected VERSION_CONFLICT'
        except Exception as exc:
            assert 'VERSION_CONFLICT' in str(exc)

        rev = r1['revision']

        # Create edge with std.spatial.Passage + std.spatial.Route connecting ward -> tea_room.
        r2 = s.call(W + '/graph/edit', {
            'branch': 'main',
            'expected_rev': rev,
            'request_id': 'edit-create-edge',
            'ops': [{
                'op': 'create_edge',
                'scope': 'main',
                'id': 'route_ward_tea',
                'src': 'ward',
                'dst': 'tea_room',
                'components': {
                    'std.spatial.Passage': {
                        'open': {'t': 'bool', 'v': True},
                    },
                    'std.spatial.Route': {
                        'a': _ref_val('ward'),
                        'b': _ref_val('tea_room'),
                        'bidirectional': {'t': 'bool', 'v': True},
                    },
                },
            }],
        }, 'author')
        rev = r2['revision']

        # Update node component field & edge field in one atomic batch.
        r3 = s.call(W + '/graph/edit', {
            'branch': 'main',
            'expected_rev': rev,
            'request_id': 'edit-patch',
            'ops': [
                {
                    'op': 'set_component',
                    'target': _ref('tea_room'),
                    'comp': 'std.spatial.Scene',
                    'fields': {'name': {'t': 'str', 'v': '夜班茶室'}},
                },
                {
                    'op': 'set_component',
                    'target': _ref('route_ward_tea', 'edge'),
                    'comp': 'std.spatial.Passage',
                    'fields': {'open': {'t': 'bool', 'v': False}},
                },
            ],
        }, 'author')
        rev = r3['revision']

        graph = s.call(W + '/graph', {'branch': 'main'}, 'game')
        tea = next(n for n in graph['nodes'] if n['id']['id']['id'] == 'tea_room')
        assert tea['props']['std.spatial.Scene']['name'] == {'t': 'str', 'v': '夜班茶室'}
        edge = next(e for e in graph['edges'] if e['id']['id']['id'] == 'route_ward_tea')
        assert edge['props']['std.spatial.Passage']['open'] == {'t': 'bool', 'v': False}

        # Remove Route (keeping Passage succeeds), then cannot remove the last component Passage.
        r3b = s.call(W + '/graph/edit', {
            'branch': 'main',
            'expected_rev': rev,
            'request_id': 'edit-rm-route',
            'ops': [{
                'op': 'remove_component',
                'target': _ref('route_ward_tea', 'edge'),
                'comp': 'std.spatial.Route',
            }],
        }, 'author')
        rev = r3b['revision']

        try:
            s.call(W + '/graph/edit', {
                'branch': 'main',
                'expected_rev': rev,
                'request_id': 'edit-rm-last',
                'ops': [{
                    'op': 'remove_component',
                    'target': _ref('route_ward_tea', 'edge'),
                    'comp': 'std.spatial.Passage',
                }],
            }, 'author')
            assert False, 'expected GUARD_REJECTED'
        except Exception as exc:
            assert 'GUARD_REJECTED' in str(exc)

        # Cannot delete node with attached edge without cascade_edges=True.
        try:
            s.call(W + '/graph/edit', {
                'branch': 'main',
                'expected_rev': rev,
                'request_id': 'edit-del-attached',
                'ops': [{'op': 'delete_node', 'scope': 'main', 'id': 'tea_room', 'cascade_edges': False}],
            }, 'author')
            assert False, 'expected GUARD_REJECTED'
        except Exception as exc:
            assert 'GUARD_REJECTED' in str(exc)

        # Cascade delete removes the node and its incident edge atomically.
        r4 = s.call(W + '/graph/edit', {
            'branch': 'main',
            'expected_rev': rev,
            'request_id': 'edit-del-cascade',
            'ops': [{'op': 'delete_node', 'scope': 'main', 'id': 'tea_room', 'cascade_edges': True}],
        }, 'author')
        assert len(r4['deleted_edges']) == 1
        assert r4['deleted_edges'][0]['id']['id'] == 'route_ward_tea'
        rev = r4['revision']

        after = s.call(W + '/graph', {'branch': 'main'}, 'game')
        assert all(n['id']['id']['id'] != 'tea_room' for n in after['nodes'])
        assert all(e['id']['id']['id'] != 'route_ward_tea' for e in after['edges'])

        # Retired IDs cannot be reused.
        try:
            s.call(W + '/graph/edit', {
                'branch': 'main',
                'expected_rev': rev,
                'request_id': 'edit-reuse',
                'ops': [{'op': 'create_node', 'scope': 'main', 'id': 'tea_room', 'components': {}}],
            }, 'author')
            assert False, 'expected GUARD_REJECTED'
        except Exception as exc:
            assert 'GUARD_REJECTED' in str(exc)
