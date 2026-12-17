"""Frozen synthetic SQLite snapshots created by c68f2c3 and 5200303."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import zlib

import meanwhile_v2
import msgpack
import pytest
import yaml

from meanwhile.apps.core.local import (Create, LocalWorkspaces, NamedPosition, Position,
                                       RestorePosition, folder)
from meanwhile.apps.core.native import NativeEngine, unpack_value
from meanwhile.apps.core.workspace import MeanwhileError, canonical, digest
from meanwhile.contracts import ApplyRequest, QueryRequest, StoreOptions

DOC = yaml.safe_load('''
format: meanwhile.blueprint/2
pack: {id: lab.idx, version: 1}
components:
  Data:
    target: node
    fields:
      active: {type: bool}
      body: {type: str}
      peer: {type: 'ref(node)'}
  'Off': {target: node}
predicates:
  enabled: {expr: 'not has(node, Off)'}
indexes:
  live: {target: Data, where: 'enabled()', order_by: [body, entity_id]}
  refs: {target: Data, where: 'has(peer, Data)', order_by: [entity_id]}
search_indexes:
  live: {target: Data, fields: [body], analyzers: [token_bm25]}
actions:
  Write:
    required_perm: write
    params: {item: 'ref(node)', body: str, active: bool}
    body:
      - {op: patch, target: item, component: Data, fields: {body: body, active: active, peer: item}}
views:
  Live:
    body:
      - {op: index_range, index: live, limit: 10}
      - {op: project, fields: {body: 'get(node, Data.body)'}}
  Text:
    params: {q: str}
    body:
      - {op: text_search, index: live, query: q, limit: 10}
      - {op: project, fields: {body: 'get(node, Data.body)'}}
''')
FIX = {'filters': {'lab.idx.live': 'active', 'lab.idx.refs': 'true'},
       'rename_search': {'lab.idx.live': 'words'}}
PLAN = {digest([DOC]): FIX}
FIXTURE = Path(__file__).with_name('fixtures') / 'v2_index_c68f2c3.json'
KEY = '旧工作区'
EDGE = yaml.safe_load('''
format: meanwhile.blueprint/2
pack: {id: lab.edge, version: 1}
components:
  A: {target: node}
  B: {target: edge, edge_index: true}
  C: {target: edge, requires: [B], fields: {body: {type: str}}}
scope_facets:
  Owner: {privileged: true, fields: {home: {type: 'ref(node)'}, home_generation: {type: int}}}
search_indexes:
  words: {target: C, fields: [body], analyzers: [token_bm25]}
actions:
  Mark:
    required_perm: write
    params: {link: 'ref(edge)', text: str}
    body:
      - {op: patch, target: link, component: C, fields: {body: text}}
queries:
  Peers:
    params: {root: 'ref(node)'}
    body:
      - op: graph_op
        seed: root
        graph: {op: neighbors, direction: outgoing, edge_filter: {primary_comp: B, required_all: [B]}, limit: 8}
''')
EDGE_FIXTURE = FIXTURE.with_name('v2_edge_5200303.json')


def host_at(root):
    return LocalWorkspaces(root, NativeEngine(meanwhile_v2, msgpack), [DOC])


def write(host, request_id, rev, body, branch='main', active=True):
    token = host.authority(KEY, 'tester', 1, ['read', 'write'], write=True)
    args = {'item': {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': 'a'}}},
            'body': {'t': 'str', 'v': body}, 'active': {'t': 'bool', 'v': active}}
    return host.workspaces.apply(KEY, ApplyRequest(branch=branch, expected_rev=rev, token=token,
        batch={'request_id': request_id, 'commands': [{'action': 'lab.idx.Write', 'scope': 's', 'args': args}]}))


def generate(root):
    """Run with c68f2c3's Python host and matching extension in a private temporary directory."""
    host = host_at(root)
    host.create(Create(id=KEY, packs=['lab.idx'], initial_nodes={'s': ['a']}))
    write(host, 'first', 1, 'alphabet')
    host.mutate(KEY, 'fork', NamedPosition(expected_rev=2, name='side'))
    write(host, 'side-write', 3, 'sibling', 'side')
    host.mutate(KEY, 'tag', NamedPosition(expected_rev=4, branch='side', name='saved'))
    host.mutate(KEY, 'archive', NamedPosition(expected_rev=2, name='checkpoint'))
    write(host, 'last', 2, 'hidden', active=False)
    host.mutate(KEY, 'undo', Position(expected_rev=5))
    host.engine.close(KEY)
    home = host.path(KEY)
    return {p.name: base64.b64encode(zlib.compress(p.read_bytes(), 9)).decode()
            for p in [home / 'store', folder(home, 'checkpoint')]}


def mark(host, hidden, epoch=1):
    token = host.authority(KEY, 'tester', epoch, ['read', 'write'], write=True)
    token.scope_grants['s'].hidden_comps = [hidden]
    args = {'link': {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'edge', 'id': 'ab'}}},
            'text': {'t': 'str', 'v': 'alphabet'}}
    return host.workspaces.apply(KEY, ApplyRequest(expected_rev=1, token=token,
        batch={'request_id': 'mark', 'commands': [{'action': 'lab.edge.Mark', 'scope': 's', 'args': args}]}))


def generate_edge(root):
    """Use 5200303 for this previously valid import, including a pinned binding."""
    host = host_at(root)
    options = StoreOptions(docs=[EDGE], initial_nodes={'s': ['a', 'b']},
        initial_edges={'s': {'ab': {'src': 'a', 'dst': 'b', 'components': {'lab.edge.B': {}}}}},
        initial_bindings={'row': {'facet': 'lab.edge.Owner', 'scope': 's', 'owner': 'a', 'nodes': {'home': 'b'}}},
        binding_keys=['row'])
    host.initialize(KEY, options, source={'name': 'lab', 'digest': digest(options.model_dump())})
    mark(host, 0)
    host.engine.close(KEY)
    home = host.path(KEY)
    return {'manifest': json.loads((home / 'manifest.json').read_bytes()),
            'store': base64.b64encode(zlib.compress((home / 'store').read_bytes(), 9)).decode()}


@pytest.fixture(scope='module')
def binary():
    from tools.v2_index_upgrade import helper
    return helper()


@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'source'
    owner = folder(root, 'local')
    home = folder(owner / 'workspaces', KEY)
    home.mkdir(parents=True)
    (owner / 'library.json').write_bytes(canonical([DOC]))
    (home / 'manifest.json').write_bytes(canonical({'id': KEY, 'docs': [DOC], 'scopes': ['s']}))
    (home / 'approval.key').write_bytes(bytes(range(32)))
    for name, data in json.loads(FIXTURE.read_text()).items():
        (home / name).write_bytes(zlib.decompress(base64.b64decode(data)))
    return root


def read(host, *, branch='main', at=None, text=None, key=KEY):
    result = host.workspaces.query(key, QueryRequest(branch=branch, at=at,
        query='lab.idx.Live' if text is None else 'lab.idx.Text',
        params={} if text is None else {'q': {'t': 'str', 'v': text}},
        token=host.authority(key, 'tester', 1, ['read'], write=False)))
    assert result['complete']
    return [row['body'] for row in unpack_value(result['data'])]


def test_offline_upgrade(binary, source, tmp_path):
    from tools.v2_index_upgrade import fingerprint, run
    original = fingerprint(source)
    scan = run(binary, source, {})
    assert not scan['ready'] and 'confirmation' not in scan
    library, lock = scan['targets']
    assert lock['workspace'] == KEY and library['issues'] == lock['issues']
    assert {i['span']['rule'] for i in lock['issues']} == {'indexes.live.where', 'indexes.refs.where', 'search_indexes.live'}
    assert lock['history']['store'] == {'legacy': True, 'format': 'config/2', 'branches': {'main': 6, 'side': 4},
                                       'revisions': 7, 'receipts': 4, 'outbox': 9}
    preview = run(binary, source, PLAN)
    assert preview['ready'], preview
    out = tmp_path / 'result'
    assert run(binary, source, PLAN, out, preview['confirmation'])['published'] == str(out)
    assert fingerprint(source) == original
    assert not run(binary, out, {})['migration_needed']
    owner = folder(out, 'local')
    host = host_at(owner)
    assert host.approval_key(KEY) == bytes(range(32))
    assert host.describe(KEY)['tags'] == {'saved': 4}
    assert read(host, at=1) == []
    assert read(host, at=2) == read(host, at=6) == ['alphabet']
    assert read(host, at=5) == []
    assert read(host, at=5, text='hidden') == ['hidden']
    assert read(host, text='alphabex') == []
    assert read(host, branch='side', at=3) == ['alphabet']
    assert read(host, branch='side') == read(host, branch='side', text='sibling') == ['sibling']
    assert write(host, 'first', 1, 'alphabet')['replayed']
    assert write(host, 'side-write', 3, 'sibling', 'side')['replayed']
    with pytest.raises(MeanwhileError, match='request ID reused'):
        write(host, 'first', 1, 'changed')
    assert host.describe(KEY)['branches'] == {'main': 6, 'side': 4}
    host.mutate(KEY, 'restore', RestorePosition(expected_rev=6, name='restored', archive='checkpoint'))
    assert read(host, key='restored', branch='side') == ['sibling']
    host.mutate(KEY, 'undo', Position(expected_rev=4, branch='side'))
    assert read(host, branch='side') == ['alphabet']
    assert write(host, 'new', 6, 'new')['revision'] == 8
    assert write(host, 'new', 6, 'new')['replayed']
    assert read(host, text='new') == ['new']
    lib = host.library()
    host.edit('lab.ok', {'format': DOC['format'], 'pack': {'id': 'lab.ok', 'version': 1}}, lib.catalog()['revision'])
    host.create(Create(id='fresh', packs=['lab.idx']))
    for name in host.list():
        host.engine.close(name)


def test_fails_closed(binary, source, tmp_path):
    from tools.v2_index_upgrade import fingerprint, run
    out = tmp_path / 'failed'
    original = fingerprint(source)
    bad = deepcopy(PLAN)
    bad[digest([DOC])]['filters']['lab.idx.live'] = 'enabled()'
    assert not run(binary, source, bad, out, 'unused')['ready']
    assert not out.exists() and fingerprint(source) == original
    check = run(binary, source, PLAN)
    with pytest.raises(ValueError, match='confirmation'):
        run(binary, source, PLAN, out, 'wrong')
    with pytest.raises(ValueError, match='new output'):
        run(binary, source, PLAN, source, check['confirmation'])
    home = folder(folder(source, 'local') / 'workspaces', KEY)
    (home / 'approval.key').write_bytes(bytes(32))
    with pytest.raises(ValueError, match='confirmation'):
        run(binary, source, PLAN, out, check['confirmation'])
    assert not out.exists()
    (home / 'store-wal').touch()
    with pytest.raises(ValueError, match='closed'):
        run(binary, source, {})
    (home / 'store-wal').unlink()
    archive = folder(home, 'checkpoint')
    archive.write_bytes(archive.read_bytes()[:20])
    assert not run(binary, source, PLAN, out, check['confirmation'])['ready']
    assert not out.exists()


def test_lock_mismatch_keeps_other_diagnostics(binary, source, tmp_path):
    from tools.v2_index_upgrade import run
    manifest = folder(folder(source, 'local') / 'workspaces', KEY) / 'manifest.json'
    info = json.loads(manifest.read_bytes())
    info['docs'][0]['pack']['version'] = 2
    manifest.write_bytes(canonical(info))
    out = tmp_path / 'mismatched'
    result = run(binary, source, {}, out, 'unused')
    lib, lock = result['targets']
    assert len(lib['issues']) == len(lock['issues']) == 3
    assert lock['error']['code'] == 'VERSION_CONFLICT'
    assert not result['ready'] and not out.exists()


def test_cli_and_cross_pack_search_bindings(tmp_path):
    def cli(action, *args, expected=0):
        proc = subprocess.run([sys.executable, '-m', 'tools.v2_index_upgrade', action, *args],
                              stdout=subprocess.PIPE, text=True)
        assert proc.returncode == expected, proc.stdout
        return json.loads(proc.stdout)

    caller = {'format': DOC['format'], 'pack': {'id': 'other', 'version': 1}, 'requires': [DOC['pack']],
              'queries': {'Dependent': deepcopy(DOC['views']['Text'])}}
    caller['queries']['Dependent']['body'] = [{'op': 'semantic_search', 'index': 'lab.idx.live', 'query': 'q', 'limit': 2}]
    docs = [DOC, caller]
    root, out, plan = tmp_path / 'owner', tmp_path / 'out', tmp_path / 'plan.json'
    root.mkdir()
    (root / 'library.json').write_bytes(canonical(docs))
    plan.write_bytes(canonical({digest(docs): FIX}))
    scan = cli('check', '--root', root, expected=1)
    assert not scan['ready'] and 'confirmation' not in scan
    preview = cli('check', '--root', root, '--plan', plan)
    cli('migrate', '--root', root, '--plan', plan, '--output', out, '--confirm', preview['confirmation'])
    assert not cli('check', '--root', out)['migration_needed']
    fixed, dependent = json.loads((out / 'library.json').read_bytes())
    assert dependent['queries']['Dependent']['body'][0]['index'] == 'lab.idx.words'
    assert fixed['views']['Live'] == DOC['views']['Live']
    assert fixed['views']['Text']['body'][0]['index'] == 'lab.idx.words'
    packs = tmp_path / 'packs'
    path = packs / 'lab' / 'idx' / 'blueprint.yaml'
    path.parent.mkdir(parents=True)
    path.write_text(yaml.safe_dump(DOC), encoding='utf8')
    original = path.read_bytes()
    issues = cli('check', '--packs', packs, expected=1)['targets'][0]['issues']
    assert len(issues) == 3 and path.read_bytes() == original


def test_new_creation_still_rejects_each_case(tmp_path):
    for key in ['live', 'refs', 'collision']:
        doc = deepcopy(DOC)
        for name, spec in doc['indexes'].items():
            if key != name:
                spec['where'] = 'true'
        if key != 'collision':
            doc['search_indexes'] = {}
            del doc['views']['Text']
        host = host_at(tmp_path)
        host.defaults = [doc]
        with pytest.raises(MeanwhileError, match='index'):
            host.create(Create(id=key, packs=['lab.idx']))
        assert host.list() == []


def test_old_valid_edge_lock_and_restricted_retry(binary, tmp_path):
    from tools.v2_index_upgrade import run
    root, out = tmp_path / 'old', tmp_path / 'upgraded'
    home = folder(root / 'workspaces', KEY)
    home.mkdir(parents=True)
    fixture = json.loads(EDGE_FIXTURE.read_text())
    (home / 'manifest.json').write_bytes(canonical(fixture['manifest']))
    (home / 'store').write_bytes(zlib.decompress(base64.b64decode(fixture['store'])))
    (home / 'approval.key').write_bytes(bytes(32))
    preview = run(binary, root, {})
    assert preview['migration_needed'] and preview['ready'] and not preview['targets'][0]['issues']
    assert run(binary, root, {}, out, preview['confirmation'])['published']
    host = host_at(out)
    assert host.open(KEY) == fixture['manifest']
    ids = host.engine.compile_blueprint([EDGE])['schemas']
    assert ids['lab.edge.A']['id'] == 128
    assert mark(host, 128)['replayed']
    for hidden, epoch in [(0, 1), (128, 2)]:
        with pytest.raises(MeanwhileError, match='request ID reused'):
            mark(host, hidden, epoch)
    for rev in (1, 2):
        token = host.authority(KEY, 'tester', 1, ['read'], write=False)
        node = {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': 'a'}}}
        result = host.workspaces.query(KEY, QueryRequest(query='lab.edge.Peers', at=rev, token=token, params={'root': node}))
        assert unpack_value(result['data'])[0]['id']['id'] == 'b'
    host.engine.close(KEY)
