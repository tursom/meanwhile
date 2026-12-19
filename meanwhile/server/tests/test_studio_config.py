"""Studio sidecars, sparse source round trips and instance-bound, workspace-wide CAS."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from pydantic import TypeAdapter, ValidationError
import pytest

from meanwhile.apps.core.studio_assets import presets, read_view, views
from meanwhile.contracts import ErrorEnvelope
from meanwhile.contracts.studio import MAX_SOURCE_BYTES, StudioConfig
from meanwhile.sdk.mw import read_packs
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.tests.test_blueprint_host import B, ROOT, W, _draft, _owner, _review
from tools.store_workload import DOC, page_ref, request


CONFIG = W + '/studio-config'
CREATE = dict(id='world', packs=['demo.book'], initial_nodes={'s': ['page']})
EXTRA = dict(format='meanwhile.blueprint/2', pack=dict(id='demo.extra', version=1))
EMPTY = dict(format='meanwhile.studio/1', id='empty', workspace=dict(pages={}, default_tabs=[]))
CUSTOM = dict(
    format='meanwhile.studio/1', id='book',
    variables={
        'reader': dict(label='读者', type='ref(node)', default='page'),
        'flag': dict(label='开关', type='bool', default=False),
        'count': dict(label='次数', type='int', default=0),
        'name': dict(label='名称', type='str', default='', options_from=dict(
            op='bench.Read', params=dict(page='$reader'), value_field='body')),
    },
    actions=dict(tell=dict(op='bench.Tell', defaults=dict(text='$name'), hidden_params=['text'])),
    modules=dict(card=dict(kind='query', title='阅读',
                           source=dict(op='bench.Read', params=dict(page='$page'), auto_run=False),
                           viz=dict(type='table', columns=[dict(field='body', click_set_var='name'), dict(
                               field='page', click_open_page=dict(page='detail', bind=dict(page='$row.page')))],
                                    row_actions=[dict(label='转述', action='tell', bind=dict(text='$row.body'))]))),
    tool_windows=[dict(id='builtin.timeline', builtin='builtin.timeline', default_dock='right'),
                  dict(id='form', module=dict(kind='form', title='操作', action='tell'), default_dock='hidden')],
    workspace=dict(default_tabs=[dict(page='detail', params=dict(page=page_ref('page')), pinned=False)],
                   pages=dict(detail=dict(title='正文', title_template='正文 · $page', toolbar=['book:tell'],
                                          params=dict(page=dict(label='页', type='ref(node)')),
                                          layout=dict(type='grid', children=[dict(module='card', span=4)])))),
)


def _pack(root, name, blueprint, source=None):
    path = root / 'demo' / name
    path.mkdir(parents=True, exist_ok=True)
    if isinstance(blueprint, str):
        (path / 'blueprint.mw').write_text(blueprint)
    else:
        (path / 'blueprint.yaml').write_text(json.dumps(blueprint))
    if source is not None:
        (path / 'studio.yaml').write_text(source if isinstance(source, str) else json.dumps(source))
    return path


@pytest.fixture
def server(tmp_path):
    _pack(tmp_path, 'dep', DOC, dict(EMPTY, id='dep', match_packs=['bench']))
    _pack(tmp_path, 'root', 'pack demo.book @1\nuse bench @1\n', dict(
        EMPTY, id='book', match_packs=['bench', 'demo.book'], order=0))
    _pack(tmp_path, 'addon', EXTRA, dict(EMPTY, id='extra', match_packs=['demo.extra'], order=-1))
    with ephemeral_server(store_backend='sqlite') as s:
        s.app.state.deployment.packs = tmp_path
        _owner(s).host.defaults = read_packs(tmp_path)
        s.call(ROOT, CREATE, 'manage')
        yield s


def _get(s, query=''):
    return s.call(CONFIG + query, token='manage')


def _body(base, config):
    return dict(branch=base['branch'], expected_lock_id=base['lock_id'],
                expected_config_revision=base['config_revision'], config=config)


def _put(s, base, config, expected=200):
    return s.call(CONFIG, _body(base, config), 'manage', expected, method='PUT')


def test_shipped_compositions_and_fallback():
    # Same source vectors as web/test/studioSchema.test.ts; only the client expands names.
    with ephemeral_server(store_backend='sqlite') as s:
        for key, roots, selected in [
            ('empty', [], []),
            ('clock', ['std.time_stepped'], ['std.time_stepped']),
            ('inventory', ['std.inventory'], ['rpg.inventory']),
            ('combo', ['std.inventory', 'std.spatial', 'std.narrative', 'km.api'],
             ['rpg.dashboard', 'rpg.inventory', 'km.dashboard']),
        ]:
            s.call(ROOT, dict(id=key, packs=roots), 'manage')
            url = f'{ROOT}/{key}/studio-config'
            result = s.call(url + '?branch=main&at=0', token='manage')
            assert not result['warnings'] and result['at'] == 0
            assert result['source'] == ('composed' if selected else 'fallback')
            assert [c['id'] for c in result['configs']] == selected
            if len(selected) == 1:
                source, = result['configs']
                saved = s.call(url, _body(result, source), 'manage', method='PUT')
                assert saved['configs'] == [source] and saved['source'] == 'custom'
            if key == 'combo':
                narrative, inventory, km = result['configs']
                assert 'inventory_table' in inventory['modules']
                assert 'rpg.inventory:inventory_table' in json.dumps(narrative)
                assert km['modules']['terms']['source']['params']['scope'] == '$termScope'


def test_select_dependency_and_historical_lock_without_rewriting_sources(server):
    s = server
    before = _get(s, '?branch=main&at=1')
    assert before['source'] == 'composed' and not before['warnings']
    assert [c['id'] for c in before['configs']] == ['book', 'dep']
    assert before['configs'][1] == dict(EMPTY, id='dep', match_packs=['bench'])
    s.call(W + '/fork', dict(name='old', expected_rev=1), 'manage')
    req, _ = _review(s, _draft(s, EXTRA))
    new = s.call(B + '/apply', req, 'author')
    head = _get(s)
    assert head['at'] == new['revision'] and head['lock_id'] == new['target_lock_id'] != before['lock_id']
    assert [c['id'] for c in head['configs']] == ['extra', 'book', 'dep']
    assert head['config_revision'] == before['config_revision']
    assert _get(s, '?at=1') == before
    assert _get(s, '?branch=old') == dict(before, branch='old', at=2)
    assert _put(s, before, CUSTOM, 409)['error']['code'] == 'VERSION_CONFLICT'
    assert _get(s) == head
    current = _put(s, head, CUSTOM)
    assert _get(s, '?branch=old&at=1') == dict(current, at=1, branch='old', lock_id=before['lock_id'])
    assert _get(s, '?at=1')['configs'] == [CUSTOM]  # not a historical UI snapshot
    reset = _put(s, current, None)
    assert reset == _get(s) == dict(head, config_revision=reset['config_revision'])
    assert len({before['config_revision'], current['config_revision'], reset['config_revision']}) == 3


def test_invalid_sidecars_are_local_warnings_not_workspace_failures(server, tmp_path):
    s = server
    base = _get(s)
    (tmp_path / 'demo/dep/studio.yaml').write_text('id: one\nid: two')
    partial = _get(s)
    assert partial['configs'] == base['configs'][:1] and len(partial['warnings']) == 1
    (tmp_path / 'demo/root/studio.yaml').write_text('format: unsupported')
    fallback = _get(s)
    assert fallback['source'] == 'fallback' and not fallback['configs'] and len(fallback['warnings']) == 2
    assert fallback['lock_id'] == base['lock_id'] and fallback['config_revision'] == base['config_revision']
    assert s.call(W + '/studio', token='manage')['views']['bench.Read'] == {'page': 'ref(node)'}
    custom = _put(s, fallback, EMPTY)
    assert custom['configs'] == [EMPTY] and not custom['warnings']
    reset = _put(s, custom, None)
    assert reset == _get(s) == dict(fallback, config_revision=reset['config_revision'])


def test_sparse_roundtrip_sse_cross_branch_cas_and_quota(server):
    s = server
    s.call(W + '/fork', dict(name='other', expected_rev=1), 'manage')
    initial = _get(s)
    before = s.call(W, token='manage')
    assert initial.keys() == {'instance_id', 'branch', 'at', 'lock_id', 'config_revision', 'source', 'configs', 'views', 'warnings'}
    assert before['instance_id'] == initial['instance_id']
    req = Request(s.url + '/api/v2/events', headers={'Authorization': 'Bearer ' + s.tokens['manage']})
    with build_opener(ProxyHandler({})).open(req, timeout=5) as stream:
        assert stream.readline().startswith(b': ready')
        stream.readline()
        saved = _put(s, initial, CUSTOM)
        assert saved == _get(s) == dict(initial, config_revision=saved['config_revision'], source='custom', configs=[CUSTOM])
        assert saved['config_revision'] != initial['config_revision']
        assert json.loads(stream.readline().removeprefix(b'data: ')) == dict(
            topic='workspace.studio', workspace_id='world', branch='main', revision=1,
            view_version=saved['config_revision'])
        stream.readline()
        other = _get(s, '?branch=other')
        assert other == dict(saved, branch='other', at=before['branches']['other'])
        assert _put(s, initial, None, 409)['error']['written'] is False
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda args: _put(s, *args, expected=None), [(saved, EMPTY), (other, None)]))
        assert sorted(codes) == [200, 409]
        event = json.loads(stream.readline().removeprefix(b'data: '))
        winner = _get(s)
        assert winner['config_revision'] == event['view_version'] != saved['config_revision']
        assert event['branch'] == ('main' if codes[0] == 200 else 'other')
        assert winner['configs'] == ([EMPTY] if codes[0] == 200 else initial['configs'])
    assert s.call(W, token='manage') == before
    host = _owner(s).host
    host.engine.close_all()
    assert _get(s) == winner
    for _ in range(2):
        reset = _put(s, winner, None)
        assert reset['config_revision'] != winner['config_revision']
        winner = reset
    assert (host.path('world') / 'studio.json').is_file()
    s.app.state.deployment.quota = 0
    assert _put(s, winner, CUSTOM, 429)['error']['code'] == 'BUDGET_EXCEEDED'
    assert _get(s) == winner


def test_instance_isolation_and_legacy_no_read_side_effects(server):
    s = server
    host = _owner(s).host
    first = _get(s)
    command = request(1, 'tick')
    command.pop('token')
    s.call(W + '/apply', command)
    assert _get(s) == dict(first, at=2)
    for op, name, extra in [('copy', 'clone', {}), ('archive', 'arch', {}), ('restore', 'new', {'archive': 'arch'})]:
        s.call(W + '/' + op, dict(expected_rev=2, name=name, **extra), 'manage')
    copies = [s.call(ROOT + '/' + key + '/studio-config', token='manage') for key in ['clone', 'new']]
    current = s.call(W, token='manage')
    s.call(W, dict(expected_rev=2, confirm=True, delete_token=current['delete_token']), 'manage', method='DELETE')
    s.call(ROOT, CREATE, 'manage')
    rebuilt = _get(s)
    for field in ('instance_id', 'config_revision'):
        assert len({r[field] for r in [first, rebuilt, *copies] if r[field]}) == 4
    assert first['lock_id'] == rebuilt['lock_id']
    _put(s, first, CUSTOM, 409)
    path = host.path('world')
    manifest = path / 'manifest.json'
    info = json.loads(manifest.read_bytes())
    del info['instance_id']
    legacy = json.dumps(info)
    manifest.write_text(legacy)
    old = _get(s)
    assert old['instance_id'] is None and _get(s) == old
    assert manifest.read_text() == legacy and not (path / 'studio.json').exists()
    saved = _put(s, old, CUSTOM)
    assert _get(s) == saved and saved['configs'] == [CUSTOM]
    persisted = json.loads((path / 'studio.json').read_bytes())['config']
    assert json.dumps(persisted, sort_keys=True) == json.dumps(CUSTOM, sort_keys=True)
    (path / 'studio.json').write_text('{')
    fallback = _get(s)
    assert fallback['warnings'] and fallback['source'] == 'composed'
    _put(s, saved, None, 409)
    assert _put(s, fallback, None)['warnings'] == []


def test_policy_and_invalid_drafts_never_publish(server):
    s = server
    current = _get(s)
    for method in ('GET', 'PUT'):
        req = None if method == 'GET' else _body(current, EMPTY)
        for token in ('game', 'author', 'collab'):
            s.call(CONFIG, req, token, 403, method=method)
    for field in _body(current, EMPTY):
        body = _body(current, EMPTY)
        del body[field]
        s.call(CONFIG, body, 'manage', 422, method='PUT')
    for query, status in [('?branch=missing', 404), ('?at=123', 404), ('?at=-1', 422)]:
        s.call(CONFIG + query, token='manage', expected=status)
    missing = deepcopy(CUSTOM)
    missing['workspace']['default_tabs'] = [{'page': 'detail'}]
    cycle = deepcopy(CUSTOM)
    cycle['variables']['reader']['options_from'] = dict(op='bench.Read', params={'page': '$reader'}, value_field='page')
    shadow = deepcopy(CUSTOM)
    shadow['tool_windows'].append(dict(id='global', module='card', default_dock='left'))
    query = CUSTOM['modules']['card']
    for invalid in [
        missing, cycle, shadow, dict(CUSTOM, order='3'), dict(CUSTOM, actions=None), dict(CUSTOM, auto_submit=True),
        dict(CUSTOM, title='x' * MAX_SOURCE_BYTES), dict(CUSTOM, actions={'tell': {'op': 'bench.Read'}}),
        dict(CUSTOM, modules={}), dict(CUSTOM, actions={'tell': {'op': 'bench.Tell', 'defaults': {'text': 1}}}),
        *(dict(CUSTOM, modules={'card': dict(query, source=source)}) for source in [
            dict(op='bench.Tick'), dict(op='missing'), dict(op='bench.Read'),
            dict(op='bench.Read', params=dict(page='$flag')), dict(op='bench.Read', params=dict(page='$row.page')),
            dict(op='bench.Read', params=dict(page='$page', extra=True)),
        ]),
    ]:
        error = ErrorEnvelope.model_validate(_put(s, current, invalid, 422)).error
        assert error.code == 'SCHEMA_INVALID' and error.written is False
    raw = json.dumps(_body(current, EMPTY)).replace('"config":', '"config": null, "config":')
    req = Request(s.url + CONFIG, raw.encode(), {'Authorization': 'Bearer ' + s.tokens['manage'],
                                                'Content-Type': 'application/json'}, method='PUT')
    with pytest.raises(HTTPError) as caught:
        build_opener(ProxyHandler({})).open(req, timeout=5)
    assert caught.value.code == 422
    assert _get(s) == current and not (_owner(s).host.path('world') / 'studio.json').exists()


def test_sidecars_reject_unsafe_yaml_isolate_duplicates_and_preserve_defaults(tmp_path):
    prefix = 'format: meanwhile.studio/1\nid: good\nmatch_packs: [bench]\nworkspace: {pages: {}, default_tabs: []}\n'
    _pack(tmp_path, 'ok', DOC, prefix + 'variables:\n  flag: {label: on, type: str, default: no}\n')
    _pack(tmp_path, 'manual', DOC, EMPTY)
    _pack(tmp_path, 'empty', DOC, dict(EMPTY, match_packs=[]))
    for i in range(2):
        _pack(tmp_path, f'conflict{i}', DOC, dict(EMPTY, match_packs=['bench']))
    errors = ['title: !unsafe name', 'title: &x [*x]', 'title: hello\n---\n{}', 'order: 1e999',
              'variables: {v: {label: a, label: b, type: str}}', 'title: x\ntitle: y',
              'title: ' + 'x' * MAX_SOURCE_BYTES, 'actions: ' + '[' * 100 + ']' * 100,
              'labels: {params: {x: null}}', 'labels: {ops: {1: one}}']
    for i, suffix in enumerate(errors):
        _pack(tmp_path, f'bad{i}', DOC, prefix + suffix)
    warnings = []
    good, = presets(tmp_path, {'bench'}, warnings)
    assert good['variables']['flag'] == dict(label='on', type='str', default='no')
    assert len(warnings) == len(errors) + 1 and 'duplicate studio' in warnings[-1]
    assert not presets(tmp_path, set(), [])


def test_layout_and_strict_source_vectors():
    adapter = TypeAdapter(StudioConfig)
    literals = dict(EMPTY, actions={'example': dict(op='Edit', defaults={'empty': None, 'value': {'t': 'null'}})})
    assert adapter.dump_python(adapter.validate_python(literals)) == literals
    leaf = dict(module='card')
    grid = dict(type='grid', columns=2, children=[dict(leaf, span=2)])
    split = dict(type='split', direction='horizontal', ratios=[1, 2.5], children=[leaf, grid])
    tabs = dict(type='tabs', children=[dict(split, title='one')])

    def layout(node):
        return dict(EMPTY, workspace=dict(pages={'view': dict(title='V', layout=node)}, default_tabs=[]))

    assert adapter.validate_python(layout(tabs)) == layout(tabs)
    for bad in [layout(dict(type='stack', children=[tabs])), layout(dict(grid, columns=1)),
                layout(dict(tabs, children=[leaf])), layout(dict(split, ratios=[False, 2])),
                layout(dict(split, ratios=[1])), layout(dict(grid, columns='2')), dict(EMPTY, id='bad:name'),
                dict(EMPTY, variables={'scope': dict(type='str', label='x')}),
                dict(EMPTY, variables={'v': dict(type='int', label='x', default=True)}),
                dict(EMPTY, tool_windows=[dict(id='builtin.timeline', builtin='builtin.resume', default_dock='right')]),
                dict(EMPTY, modules={'m': dict(kind='query', title='', action='act', source=dict(op='x'),
                                              viz=dict(type='raw'))})]:
        with pytest.raises(ValidationError):
            adapter.validate_python(bad)


def test_pack_views_discovery_isolation_and_http_endpoint(tmp_path):
    pack = _pack(tmp_path, 'api', DOC)
    good_dir = pack / 'views' / 'bridge'
    good_dir.mkdir(parents=True)
    manifest = dict(format='meanwhile.studio.view/1', id='bridge', title='Bridge',
                    match_packs=['bench'], allowed_actions=['bench.Tell'], height=400)
    (good_dir / 'manifest.json').write_text(json.dumps(manifest))
    (good_dir / 'index.html').write_text('<!doctype html><html><body>ok</body></html>')

    # Directory/id mismatch and duplicate IDs must be rejected or isolated.
    bad_dir = pack / 'views' / 'mismatch'
    bad_dir.mkdir(parents=True)
    (bad_dir / 'manifest.json').write_text(json.dumps(dict(manifest, id='other')))
    (bad_dir / 'index.html').write_text('<html></html>')

    warnings = []
    discovered = views(tmp_path, {'bench'}, warnings)
    assert [v.id for v in discovered] == ['bridge']
    assert len(discovered[0].sha256) == 64
    assert len(warnings) == 1
    assert not views(tmp_path, set(), [])
    bundle = read_view(tmp_path, {'bench'}, 'bridge')
    assert bundle is not None and '<body>ok</body>' in bundle.html
    assert read_view(tmp_path, set(), 'bridge') is None

    # Shipped km.api view is exposed only when km.api is locked.
    with ephemeral_server(store_backend='sqlite') as s:
        s.call(ROOT, dict(id='km', packs=['km.api']), 'manage')
        cfg = s.call(f'{ROOT}/km/studio-config?branch=main&at=0', token='manage')
        assert any(v['id'] == 'api-commit-bridge' for v in cfg['views'])
        fetched = s.call(f'{ROOT}/km/studio-views/api-commit-bridge?branch=main&at=0', token='manage')
        assert fetched['manifest']['id'] == 'api-commit-bridge'
        assert 'api-pay' in fetched['html']
        s.call(ROOT, dict(id='plain', packs=['std.time_stepped']), 'manage')
        plain_cfg = s.call(f'{ROOT}/plain/studio-config?branch=main&at=0', token='manage')
        assert plain_cfg['views'] == []
        s.call(f'{ROOT}/plain/studio-views/api-commit-bridge?branch=main&at=0', token='manage', expected=404)


def test_graph_dag_and_custom_module_validation(server):
    s = server
    current = _get(s)
    extended = dict(
        EMPTY, id='ext',
        variables=dict(page=dict(label='页', type='ref(node)', default='page')),
        actions=dict(tell=dict(op='bench.Tell')),
        modules=dict(
            g=dict(kind='query', title='关系图', source=dict(op='bench.Read', params=dict(page='$page')),
                   viz=dict(type='graph', source_field='a', target_field='b', label_field='r', click_set_var='page')),
            d=dict(kind='query', title='轨道', source=dict(op='bench.Read', params=dict(page='$page')),
                   viz=dict(type='dag', id_field='id', parent_field='parent', chips_field='apis', click_set_var='page')),
            c=dict(kind='custom', title='自定义', view='bridge',
                   sources=dict(main=dict(op='bench.Read', params=dict(page='$page'))),
                   params=dict(page='$page'), actions=dict(tell='tell')),
        ),
        workspace=dict(default_tabs=[dict(page='home')],
                       pages=dict(home=dict(title='主页', layout=dict(
                           type='stack', children=[dict(module='g'), dict(module='d'), dict(module='c')])))),
    )
    saved = _put(s, current, extended)
    assert saved['source'] == 'custom'
    bad_custom = deepcopy(extended)
    bad_custom['modules']['c']['sources']['main'] = dict(op='bench.Tell')
    err = ErrorEnvelope.model_validate(_put(s, saved, bad_custom, 422)).error
    assert err.code == 'SCHEMA_INVALID' and err.written is False
