"""Cross-backend v2 conversion, owner lifetime and branch-copy integration tests."""
from itertools import product
import hashlib
import os
import stat
import subprocess
import sys

import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.contracts import ErrorCode
from tools import convert_world_store as tool, store_workload as workload


def image(path):
    files = sorted(path.rglob('*')) if path.is_dir() else [path]
    return {p.relative_to(path): hashlib.sha256(p.read_bytes()).digest() for p in files if p.is_file()}


@pytest.mark.parametrize('src,dst', list(product(tool.SUFFIXES, repeat=2)))
def test_all_physical_formats(tmp_path, src, dst):
    initial = tmp_path / 'initial.sqlite'
    original, target = tmp_path / ('原档 #1' + src), tmp_path / ('新档 #2' + dst)
    payload = os.urandom(32768).hex()
    first = workload.request(1, 'sample', payload, '保留回执')
    second = workload.request(3, 'private', '分支独有\n\0雪', 'side', branch='side')
    with workload.opened(initial, 'sqlite', create=True) as db:
        receipt = db.apply('bench', first)
        db.manage('bench', dict(cmd='create_branch', name='side', from_branch='main', at=2))
        side = db.apply('bench', second)
        db.manage('bench', dict(cmd='tag', name='标记', branch='side', at=4))
        db.manage('bench', dict(cmd='switch_branch', name='side'))
    digest = tool.convert(initial, original, options=workload.OPTIONS)
    before, entries = image(original), tool._manifest(original)
    assert tool.convert(original, target, expect_digest=digest, options=workload.OPTIONS) == digest
    assert image(original) == before and tool._manifest(original) == entries
    assert stat.S_IMODE(target.stat().st_mode) == (0o700 if dst == '.blobdb' else 0o600)
    if dst.endswith('.zst'):
        restored = tool._hot(target).with_name('reopened' + tool._hot(target).suffix)
        assert tool.convert(target, restored, options=workload.OPTIONS) == digest
        target = restored
    with workload.opened(target, tool.HOT[target.suffix]) as db:
        assert db.manage('bench', dict(cmd='list_branches')) == dict(
            active='side', branches={'main': 2, 'side': 4}, tags={'标记': 4})
        assert db.apply('bench', first) == {**receipt, 'replayed': True}
        assert db.apply('bench', second) == {**side, 'replayed': True}
        workload.check_page(db.query('bench', workload.query(2)), 2, payload, '保留回执')
        workload.check_page(db.query('bench', workload.query(4, branch='side')), 4, '分支独有\n\0雪', 'side')
        with pytest.raises(MeanwhileError) as error:
            db.apply('bench', workload.request(2, 'sample', 'changed'))
        assert error.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    assert not list(tmp_path.glob('.convert-*'))


def test_cli_expected_digest_and_owner_lifetime(tmp_path):
    source, target = tmp_path / 'source.sqlite', tmp_path / 'new.blobdb'
    options = tmp_path / 'options.json'
    options.write_text(workload.OPTIONS.model_dump_json())
    with workload.opened(source, 'sqlite', create=True) as db:
        with pytest.raises(ValueError, match='-wal'):
            tool.convert(source, target, options=workload.OPTIONS)
        workload.check_commit(db.apply('bench', workload.request(1, 'write', 'data')), 2)
    digest = tool.convert(source, tmp_path / 'backup.sqlite.zst', options=workload.OPTIONS)
    cmd = [sys.executable, '-B', tool.__file__, source, target, '--options', options, '--expect-digest']
    assert subprocess.run([*cmd, 'wrong'], cwd=tmp_path, capture_output=True).returncode == 1
    assert not target.exists()
    assert subprocess.check_output([*cmd, digest], cwd=tmp_path, text=True).strip() == digest
    other = tmp_path / 'other.blobdb'
    # v2 shares one RocksDB owner until the last same-process handle closes.
    with workload.opened(target, 'blobdb'):
        with workload.opened(target, 'blobdb') as db:
            workload.check_page(db.query('bench', workload.query(2)), 2, 'data', '')
            with pytest.raises(ValueError, match='停服'):
                tool.convert(target, other, options=workload.OPTIONS)
        with pytest.raises(ValueError, match='停服'):
            tool.convert(target, other, options=workload.OPTIONS)
    assert tool.convert(target, other, options=workload.OPTIONS) == digest


@pytest.mark.parametrize('backend,dest', [('sqlite', 'blobdb'), ('blobdb', 'sqlite')])
def test_native_copy_preserves_sparse_lineage_and_filters_siblings(tmp_path, backend, dest):
    source, target = tmp_path / 'source', tmp_path / 'copy'
    # Native copy selects one ancestry. Tick creates real user receipts without
    # the initial_nodes bootstrap receipt. Whole-store tests above include both.
    first = workload.request(0, 'first')
    selected = workload.request(2, 'selected', branch='side')
    with workload.opened(source, backend, create=True, nodes=[]) as db:
        receipt = db.apply('bench', first)
        db.manage('bench', dict(cmd='create_branch', name='side', from_branch='main', at=1))
        workload.check_commit(db.apply('bench', workload.request(1, 'sibling')), 3)
        db.manage('bench', dict(cmd='tag', name='excluded', branch='main', at=3))
        side = db.apply('bench', selected)
        db.manage('bench', dict(cmd='tag', name='included', branch='side', at=4))
        workload.check_commit(db.apply('bench', workload.request(4, 'later', branch='side')), 5)
        cmd = dict(cmd='copy', target_uri=f'{dest}:{target}', branch='side', at=4)
        assert db.manage('bench', cmd)['revision'] == 4
        with pytest.raises(MeanwhileError) as error:
            db.manage('bench', cmd)
        assert error.value.code == ErrorCode.VERSION_CONFLICT
    with workload.opened(target, dest) as db:
        assert db.manage('bench', dict(cmd='list_branches')) == dict(
            active='main', branches={'main': 4}, tags={'included': 4})
        assert db.manage('bench', dict(cmd='timeline', branch='main', limit=10)) == dict(
            entries=[dict(revision=r, parent_rev=p) for r, p in [(4, 2), (2, 1), (1, 0), (0, None)]],
            next_cursor=None)
        assert db.apply('bench', first) == {**receipt, 'replayed': True}
        # The receipt stays bound to its original branch. A lineage copy names
        # the single branch main, so recreate the name before replaying.
        with pytest.raises(MeanwhileError) as missing:
            db.apply('bench', selected)
        assert missing.value.code == ErrorCode.NOT_FOUND
        db.manage('bench', dict(cmd='create_branch', name='side', from_branch='main', at=4))
        assert db.apply('bench', selected) == {**side, 'replayed': True}
        # An excluded request ID is free to use for a new commit.
        workload.check_commit(db.apply('bench', workload.request(4, 'sibling')), 6)
