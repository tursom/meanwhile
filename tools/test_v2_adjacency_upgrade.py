"""Synthetic config/2 workspace frozen before ADJ-03, with current pack IDs."""
import base64
import json
from pathlib import Path
import sqlite3
import zlib

import pytest

from meanwhile.apps.core.local import RestorePosition, folder
from meanwhile.apps.core.native import unpack_value
from meanwhile.apps.core.workspace import MeanwhileError, canonical
from meanwhile.contracts import ErrorCode, QueryRequest
from tools.test_v2_index_upgrade import KEY, binary, host_at, mark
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


def test_same_pack(binary, old, tmp_path):
    before = fingerprint(old)
    with pytest.raises(MeanwhileError) as failure:
        host_at(old).open(KEY)
    assert failure.value.code == ErrorCode.VERSION_CONFLICT
    preview = run(binary, old, {})
    assert preview['ready'] and preview['migration_needed'], preview
    store = preview['targets'][0]['history']['store']
    assert store['format'] == 'config/2' and not store['legacy']
    out = tmp_path / 'new'
    assert run(binary, old, {}, out, preview['confirmation'])['published']
    assert fingerprint(old) == before
    assert not run(binary, out, {})['migration_needed']
    host = host_at(out)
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


def test_missing_legacy_pages(binary, old, tmp_path):
    with sqlite3.connect(folder(old / 'workspaces', KEY) / 'store') as db:
        db.execute('delete from records where substr(k,1,1)=?', (b'b',))
    db.close()
    out = tmp_path / 'invalid'
    assert not run(binary, old, {}, out, 'unused')['ready']
    assert not out.exists()
