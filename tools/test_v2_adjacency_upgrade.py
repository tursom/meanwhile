"""Synthetic config/2 workspace frozen before ADJ-03 and expr-ast/v1."""
import base64
import json
from pathlib import Path
import sqlite3
import zlib

import pytest

from meanwhile.apps.core.local import NamedPosition, RestorePosition, folder
from meanwhile.apps.core.native import unpack_value
from meanwhile.apps.core.workspace import MeanwhileError, canonical
from meanwhile.contracts import ErrorCode, QueryRequest, StoreOptions
from tools.test_v2_index_upgrade import KEY, PLAN, binary, host_at, mark, source
from tools.v2_index_upgrade import fingerprint, run


@pytest.fixture
def old(tmp_path):
    root = tmp_path / 'source'
    home = folder(root / 'workspaces', KEY)
    home.mkdir(parents=True)
    fixture = json.loads(Path(__file__).with_name('fixtures').joinpath('v2_adj_config2.json').read_bytes())
    (home / 'manifest.json').write_bytes(canonical(fixture.pop('manifest')))
    (home / 'approval.key').write_bytes(bytes(32))
    for name, value in fixture.items():
        (home / name).write_bytes(zlib.decompress(base64.b64decode(value)))
    return root


def test_text_digest_is_rejected_even_when_component_numbers_match(binary, old):
    before = fingerprint(old)
    with pytest.raises(MeanwhileError) as failure:
        host_at(old).open(KEY)
    assert failure.value.code == ErrorCode.VERSION_CONFLICT
    preview = run(binary, old, {})
    assert not preview['ready'] and 'confirmation' not in preview
    assert preview['targets'][0]['error']['code'] == 'VERSION_CONFLICT'
    assert fingerprint(old) == before


def test_same_graph_with_ast_digest_replays_and_restores(old, tmp_path):
    # Build fresh synthetic data rather than patching the lock in a frozen store.
    doc = json.loads((folder(old / 'workspaces', KEY) / 'manifest.json').read_bytes())['docs'][0]
    host = host_at(tmp_path / 'new')
    options = StoreOptions(docs=[doc], initial_nodes={'s': ['a', 'b', 'c']}, initial_edges={'s': {
        'ab': {'src': 'a', 'dst': 'b', 'components': {'lab.edge.B': {}}},
        'ac': {'src': 'a', 'dst': 'c', 'components': {'lab.edge.D': {}}},
    }})
    host.initialize(KEY, options)
    assert not mark(host, 128)['replayed']
    host.mutate(KEY, 'archive', NamedPosition(expected_rev=2, name='old'))
    assert mark(host, 128)['replayed']
    host.mutate(KEY, 'restore', RestorePosition(expected_rev=2, name='restored', archive='old'))
    for key in (KEY, 'restored'):
        token = host.authority(key, 'tester', 1, ['read'], write=False)
        node = {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': 'a'}}}
        for rev in (1, 2):
            for view, expected in [('All', ['b', 'c']), ('Peers', ['b'])]:
                result = host.workspaces.query(key, QueryRequest(query='lab.edge.' + view, at=rev,
                                                               token=token, params={'root': node}))
                assert [row['id']['id'] for row in unpack_value(result['data'])] == expected
        host.engine.close(key)


def test_missing_legacy_pages(binary, source, tmp_path):
    # Use the index tool's authenticated legacy fixture so a digest mismatch
    # cannot mask failure to verify graph pages.
    assert run(binary, source, PLAN)['ready']
    with sqlite3.connect(folder(folder(source, 'local') / 'workspaces', KEY) / 'store') as db:
        db.execute('delete from records where substr(k,1,1)=?', (b'b',))
    db.close()
    out = tmp_path / 'invalid'
    report = run(binary, source, PLAN, out, 'unused')
    assert not report['ready']
    assert report['targets'][1]['error']['code'] == 'STORAGE_CORRUPT'
    assert not out.exists()
