"""Boundary and failure tests on real, closed v2 stores in private directories."""
import fcntl
import hashlib
from itertools import product
import os
from pathlib import Path
import stat
from unittest.mock import patch

import pytest

from meanwhile.apps.core import MeanwhileError
from meanwhile.apps.core.native import NativeEngine
from meanwhile.contracts import StoreOptions
from tools import convert_world_store as tool
# Keep the historical unittest entry point discoverable in the tools pytest suite.
from tools.frozen_export_tests import ExportTest as ExportTest


@pytest.fixture
def paths(tmp_path):
    source, target = tmp_path / '原档.sqlite', tmp_path / 'out' / '新档.sqlite'
    target.parent.mkdir()
    with tool._opened(source, StoreOptions()) as db:
        db.manage('store', dict(cmd='tag', name='start', branch='main', at=0))
    before = source.read_bytes()
    yield source, target
    assert not list(tmp_path.rglob('.convert-*'))
    assert source.read_bytes() == before


def test_cli_and_expected_digest(paths, capsys):
    source, target = paths
    args = [str(source), str(target), '--expect-digest']
    assert tool.main(args + ['wrong']) == 1
    assert '预期' in capsys.readouterr().err and not target.exists()
    digest = tool.convert(source, source.with_name('备份.sqlite.zst'))
    assert len(bytes.fromhex(digest)) == 32
    assert tool.main(args + [digest]) == 0
    assert capsys.readouterr().out == digest + '\n'
    with tool._opened(target, StoreOptions()) as db:
        assert db.manage('store', {'cmd': 'list_branches'})['tags'] == {'start': 0}


@pytest.mark.parametrize('existing,requested', list(product(tool.SUFFIXES, repeat=2)))
def test_four_suffix_collisions_both_ends(paths, existing, requested):
    source, target = paths
    occupied = target.with_suffix(existing)
    if existing == '.blobdb':
        occupied.mkdir()
    else:
        occupied.write_bytes(b'keep')
    before = occupied.stat()
    with pytest.raises(FileExistsError):
        tool.convert(source, target.with_suffix(requested))
    assert before == occupied.stat()
    with pytest.raises(FileExistsError):
        tool.convert(source, source.with_suffix(requested))
    source.with_suffix('.blobdb.zst').touch()
    with pytest.raises(ValueError, match='冲突'):
        tool.convert(source, target)


def test_paths_and_missing_source(paths):
    source, target = paths
    for name in ('bad.db', 'bad.zst', 'bad.sqlite.zst.zst', '.sqlite', 'out/../bad.sqlite', 'missing/a.sqlite'):
        with pytest.raises((OSError, ValueError)):
            tool.convert(source, source.parent / name)
    assert not (source.parent / 'missing').exists()
    with pytest.raises(FileNotFoundError):
        tool.convert(source.with_suffix('.sqlite.zst'), target)
    with pytest.raises(ValueError, match='初始化'):
        tool.convert(source, target, options=StoreOptions(initial_nodes={'s': ['node']}))
    assert not target.exists()


@pytest.mark.parametrize('sidecar', ['-wal', '-shm', '-journal'])
@pytest.mark.parametrize('index', [0, 1])
def test_paths_sidecars(paths, index, sidecar):
    source, target = paths
    log = Path(str(paths[index]) + sidecar)
    log.write_bytes(b'keep')
    with pytest.raises(ValueError, match=sidecar):
        tool.convert(source, target.with_suffix('.blobdb'))
    assert log.read_bytes() == b'keep'
    assert not target.with_suffix('.blobdb').exists()


def test_links_special_files_and_nested_stores(paths):
    source, target = paths
    blob = source.with_name('closed.blobdb')
    tool.convert(source, blob)
    alias = source.parent / 'alias'
    alias.symlink_to(target.parent, target_is_directory=True)
    link = source.with_name('link.sqlite')
    link.symlink_to(source)
    target.symlink_to(target.parent / 'missing')
    for src, dest in [(link, target.parent / 'ok.sqlite'), (source, alias / 'new.sqlite'),
                      (source, target), (blob, blob / 'data/new.sqlite')]:
        with pytest.raises((OSError, ValueError)):
            tool.convert(src, dest)
    assert target.is_symlink()
    target.unlink()
    ref = blob / 'data/ref'
    ref.symlink_to(source)
    with pytest.raises(ValueError):
        tool.convert(blob, target)
    ref.unlink()
    os.mkfifo(ref)
    with pytest.raises(ValueError):
        tool.convert(blob, target)
    os.link(source, source.with_name('hard.sqlite'))
    with pytest.raises(ValueError):
        tool.convert(source, target)
    assert not target.exists()


def test_deployment_leases_and_directory_lock_order(paths):
    source, target = paths
    for folder in (source.parent, target.parent):
        for name in ('.writer', '.accounts.lock'):
            lease = folder / name
            lease.touch(mode=0o600)
            with lease.open('rb') as stream, pytest.raises(ValueError, match='停服'):
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                tool.convert(source, target)
    with patch.object(tool, '_lock', wraps=tool._lock) as locked:
        def directories():
            return [c.args[1] for c in locked.call_args_list if c.kwargs.get('directory')]
        tool.convert(source, target)
        order = directories()
        assert len(order) == 2
        locked.reset_mock()
        tool.convert(target, source.with_name('back.sqlite'))
        assert directories() == order
        locked.reset_mock()
        tool.convert(source, source.with_name('other.sqlite'))
        assert directories() == [source.parent]


def test_invalid_deployment(paths):
    source, target = paths
    (source.parent / '.story-deployment').touch()
    with pytest.raises(FileNotFoundError):
        tool.convert(source, target)
    lease = source.parent / '.accounts.lock'
    assert not lease.exists()
    lease.touch(mode=0o600)
    switching = source.parent / '.switching'
    switching.touch()
    with pytest.raises(ValueError, match='切换未完成'):
        tool.convert(source, target)
    switching.unlink()
    os.link(lease, source.parent / 'lease-alias')
    with pytest.raises(ValueError, match='锁文件无效'):
        tool.convert(source, target)
    assert not target.exists()


def test_corrupt_archive_and_bad_container(paths):
    source, target = paths
    cold = source.with_name('bad.blobdb.zst')
    tool.convert(source, cold)
    cold.write_bytes(cold.read_bytes()[:-1])
    bad = source.with_name('bad-schema.sqlite')
    bad.touch()
    foreign = source.with_name('foreign.sqlite')
    foreign.write_bytes(b'not a store')
    blob = source.with_name('bad-marker.blobdb')
    tool.convert(source, blob)
    (blob / 'WORLDSTORE').write_bytes(b'meanwhile.lsm/1 blobdb\n')
    for path in (cold, bad, foreign, blob):
        with pytest.raises((ValueError, MeanwhileError)):
            tool.convert(path, target)
        assert not target.exists()


def test_bad_snapshot_and_staged_sidecar(paths, monkeypatch):
    source, target = paths
    with patch.object(hashlib, 'file_digest', return_value=hashlib.sha256(b'corrupt')):
        with pytest.raises(ValueError, match='副本回读'):
            tool.convert(source, target)
    transfer = tool._transfer

    def reopen(*args):
        stage, digest = transfer(*args)
        Path(str(stage) + '-wal').touch()
        return stage, digest

    monkeypatch.setattr(tool, '_transfer', reopen)
    with pytest.raises(ValueError, match='-wal'):
        tool.convert(source, target)
    assert not target.exists()


def test_private_staging_and_lease_held_during_copy(paths, monkeypatch):
    source, target = paths
    lease = source.parent / '.writer'
    lease.touch(mode=0o600)
    original = NativeEngine.open
    opened = []

    def check(self, key, uri, options):
        temp = Path(uri.split(':', 1)[1])
        assert temp.parent.parent == target.parent
        assert stat.S_IMODE(temp.parent.stat().st_mode) == 0o700
        assert not target.exists() and temp != source
        with lease.open('rb') as stream, pytest.raises(BlockingIOError):
            fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
        opened.append(temp)
        return original(self, key, uri, options)

    monkeypatch.setattr(NativeEngine, 'open', check)
    tool.convert(source, target)
    assert len(set(opened)) == 2
    with lease.open('rb') as stream:
        fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)


@pytest.mark.parametrize('suffix', tool.SUFFIXES)
def test_partial_copy_bad_digest_and_reread_failure(paths, suffix):
    source, target = paths
    target = target.with_suffix(suffix)
    manage = NativeEngine.manage

    def fail(self, key, cmd):
        result = manage(self, key, cmd)
        if cmd['cmd'] == 'restore':
            raise RuntimeError('partial')
        return result

    with patch.object(NativeEngine, 'manage', fail), pytest.raises(RuntimeError, match='partial'):
        tool.convert(source, target)
    with patch.object(tool, '_archive_digest', side_effect=['a', 'b']), pytest.raises(ValueError, match='回读摘要'):
        tool.convert(source, target)
    with patch.object(tool, '_archive_digest', side_effect=['a', OSError('read')]), pytest.raises(OSError):
        tool.convert(source, target)
    assert not list(target.parent.iterdir())


@pytest.mark.parametrize('which', ['source', 'target', 'sidecar'])
def test_source_change_or_late_format_conflict(paths, which, monkeypatch):
    original, target = paths
    source = original.with_name('working.sqlite')
    source.write_bytes(original.read_bytes())
    path = {'source': source, 'target': target.with_suffix('.blobdb.zst'), 'sidecar': Path(str(source) + '-wal')}[which]
    transfer = tool._transfer

    def interfere(*args):
        result = transfer(*args)
        path.write_bytes(b'concurrent')
        return result

    monkeypatch.setattr(tool, '_transfer', interfere)
    with pytest.raises((OSError, ValueError)):
        tool.convert(source, target)
    assert path.read_bytes() == b'concurrent' and not target.exists()


def test_atomic_no_replace_even_after_last_check(paths):
    source, target = paths
    real_link = os.link

    def race(src, dst):
        dst.write_bytes(b'concurrent')
        real_link(src, dst)

    with patch.object(os, 'link', race), pytest.raises(FileExistsError):
        tool.convert(source, target)
    assert target.read_bytes() == b'concurrent'
    publish = tool._publish_blob
    blob = target.with_name('occupied.blobdb')

    def race_blob(src, dst):
        dst.mkdir()
        publish(src, dst)

    with patch.object(tool, '_publish_blob', race_blob), pytest.raises(FileExistsError):
        tool.convert(source, blob)
    assert list(blob.iterdir()) == []


@pytest.mark.parametrize('change', ['source', 'lease', 'switch'])
def test_recheck_after_staging_sync(paths, change, monkeypatch):
    source, target = paths
    lease = source.parent / '.writer'
    lease.touch()
    sync = tool._sync

    def interfere(path):
        sync(path)
        if change == 'source':
            source.chmod(0o400)
        elif change == 'lease':
            lease.rename(lease.with_name('old'))
            lease.touch()
        else:
            (source.parent / '.switching').touch()

    monkeypatch.setattr(tool, '_sync', interfere)
    with pytest.raises(ValueError):
        tool.convert(source, target)
    assert not target.exists()


def test_sync_failure_before_and_after_publication(paths):
    source, target = paths
    sync = tool._sync
    for after in (False, True):
        def fail(path):
            if (path == target.parent) == after:
                raise OSError('sync failed')
            sync(path)
        with patch.object(tool, '_sync', fail), pytest.raises(OSError, match='sync failed'):
            tool.convert(source, target)
        assert target.exists() == after
    with tool._opened(target, StoreOptions()) as db:
        assert db.manage('store', {'cmd': 'list_branches'})['tags'] == {'start': 0}
