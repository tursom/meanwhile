"""Only synthetic closed stores and frozen test fixtures, never a deployment."""
import base64
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import zlib

import pytest

from meanwhile.apps.core.local import folder
from meanwhile.apps.core.workspace import MeanwhileError, canonical, digest
from meanwhile.contracts import AuthorityToken, StoreOptions
from tools import convert_world_store as transfer, store_workload as workload
from tools import v2_blueprint_upgrade as upgrade, v2_index_upgrade as indexes
from tools.test_v2_index_upgrade import EDGE, KEY, PLAN, host_at, read, source, write
from tools.v2_workspace_check import opened

DOCS = [workload.DOC, {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'aaa', 'version': 1},
                       'requires': [workload.DOC['pack']]}]
BRIDGES = [dict(id='test', from_scope='s', to_scope='other', channel='events', allowed_fields=['body'])]


@pytest.fixture(scope='module')
def binary():
    return indexes.helper('v2-blueprint-upgrade')


def legacy(root, backend='sqlite', docs=DOCS, name='test'):
    home = folder(root / 'workspaces', name)
    home.mkdir(parents=True)
    (home / 'approval.key').write_bytes(bytes(range(32)))
    info = dict(id=name, docs=docs, scopes=['s'], bridges=BRIDGES, storage={'backend': backend})
    (home / 'manifest.json').write_bytes(canonical(info))
    options = StoreOptions(docs=docs, bridges=BRIDGES, initial_nodes={'s': ['page']} if docs else {})
    with opened(f'{backend}:{home / "store"}', options):
        pass
    return home


def migrate(binary, root, out):
    before = indexes.fingerprint(root)
    plan = upgrade.run(binary, root)
    assert plan['ready'] and plan['migration_needed'] and not out.exists()
    done = upgrade.run(binary, root, out, plan['confirmation'])
    assert done['targets'] == plan['targets'] and done['published'] == str(out)
    assert indexes.fingerprint(root) == before
    assert not upgrade.run(binary, out)['migration_needed']
    assert not list(out.parent.glob('.blueprint-*'))
    return done['targets']


@pytest.mark.parametrize('backend,other', [('sqlite', 'blobdb'), ('blobdb', 'sqlite')])
def test_convert_and_transfer(binary, tmp_path, backend, other):
    root, out = tmp_path / 'original', tmp_path / 'result'
    home = legacy(root, backend)
    (root / 'credentials.json').write_bytes(b'private-account')
    (root / 'library.json').write_bytes(b'[]')  # the library no longer contains either package
    options = transfer.read_options(home / 'manifest.json')
    assert options.roots is None
    request = workload.request(1, 'first', 'private-value', '雪')
    with opened(f'{backend}:{home / "store"}', options) as engine:
        receipt = engine.apply('store', request)
        engine.manage('store', dict(cmd='archive', archive_path=str(folder(home, 'early'))))
        engine.manage('store', dict(cmd='create_branch', name='sibling', from_branch='main', at=2))
        engine.apply('store', workload.request(3, 'side', 'sibling', branch='sibling'))
        engine.manage('store', dict(cmd='tag', name='saved', branch='sibling', at=4))
        engine.manage('store', dict(cmd='switch_branch', name='sibling'))
        engine.apply('store', workload.request(2, 'main', 'later'))
        engine.manage('store', dict(cmd='undo', branch='main', expected_rev=5))
        branches = engine.manage('store', dict(cmd='list_branches'))
    report, = migrate(binary, root, out)
    assert 'private' not in json.dumps(report) and 'sibling' not in json.dumps(report)
    history = report['history']
    assert history['store']['revisions'] == 7 and history['store']['receipts'] == 4
    assert history['archives'][folder(home, 'early').name]['revisions'] == 3
    assert (out / 'credentials.json').read_bytes() == b'private-account'
    dest = out / home.relative_to(root)
    assert (dest / 'approval.key').read_bytes() == bytes(range(32))
    manifest = dest / 'manifest.json'
    assert indexes.load(manifest) == {**indexes.load(home / 'manifest.json'), 'roots': ['aaa', 'bench'],
                                     'roots_origin': 'legacy_preserved'}
    options = transfer.read_options(manifest)
    assert options.roots == ['aaa', 'bench']
    result = indexes.run(indexes.helper(), out, {})
    assert result['ready'] and not result['migration_needed'], result
    assert result['targets'][1]['history']['store']['format'] == 'config/4'
    cold, hot = tmp_path / 'cold.sqlite.zst', tmp_path / f'hot.{other}'
    checksum = transfer.convert(dest / 'store', cold, options=options)
    assert transfer.convert(cold, hot, options=options, expect_digest=checksum) == checksum
    with transfer._opened(hot, options) as engine:
        assert engine.manage('store', dict(cmd='list_branches')) == branches
        assert engine.apply('store', request) == {**receipt, 'replayed': True}
        for at, body in [(2, 'private-value'), (5, 'later'), (6, 'private-value')]:
            workload.check_page(engine.query('store', workload.query(at)), at, body, '' if at == 5 else '雪')
        workload.check_page(engine.query('store', workload.query(4, branch='sibling')), 4, 'sibling', '')
        state = engine.blueprint('store', dict(cmd='blueprint_state', branch='main', at=0))
        assert state['docs'] == DOCS[::-1] and state['roots'] == options.roots
        assert engine.manage('store', dict(cmd='undo', branch='sibling', expected_rev=4))['revision'] == 7
    with pytest.raises(MeanwhileError):
        transfer.convert(cold, tmp_path / 'wrong.sqlite', options=options.model_copy(update={'roots': ['aaa']}))
    assert not (tmp_path / 'wrong.sqlite').exists()


def freeze_posting_fixture(source, scratch, old_binary):
    """Regenerate only with the pre-Tantivy v2-index-upgrade and the synthetic config/2 fixture."""
    plan = indexes.run(old_binary, source, PLAN)
    indexes.run(old_binary, source, PLAN, scratch, plan['confirmation'])
    home = folder(folder(scratch, 'local') / 'workspaces', KEY)
    files = [home / 'manifest.json', home / 'store', folder(home, 'checkpoint')]
    return {p.name: base64.b64encode(zlib.compress(p.read_bytes(), 9)).decode() for p in files}


def test_pre_tantivy_text_digest_is_not_an_ast_digest(binary, tmp_path):
    # The frozen fixture predates expr-ast/v1. A storage conversion may not
    # silently rebind its historical receipts to the new program identity.
    old, out = tmp_path / 'config3', tmp_path / 'config4'
    home = folder(folder(old, 'local') / 'workspaces', KEY)
    home.mkdir(parents=True)
    (home / 'approval.key').write_bytes(bytes(range(32)))
    fixture = Path(__file__).with_name('fixtures') / 'v2_blueprint_postings.json'
    for name, data in json.loads(fixture.read_bytes()).items():
        (home / name).write_bytes(zlib.decompress(base64.b64decode(data)))
    before = indexes.fingerprint(old)
    with pytest.raises(ValueError, match='VERSION_CONFLICT'):
        upgrade.run(binary, old)
    assert indexes.fingerprint(old) == before
    assert not out.exists() and not list(tmp_path.glob('.blueprint-*'))


def test_after_legacy_index_upgrade(binary, source, tmp_path):
    old, out = tmp_path / 'config3', tmp_path / 'config4'
    tool = indexes.helper()
    plan = indexes.run(tool, source, PLAN)
    indexes.run(tool, source, PLAN, old, plan['confirmation'])
    report, = migrate(binary, old, out)
    assert report['history']['store']['outbox'] == 9
    assert report['history']['store']['revisions'] == 7
    assert [a['revisions'] for a in report['history']['archives'].values()] == [5]
    host = host_at(folder(out, 'local'))
    try:
        assert host.describe(KEY)['tags'] == {'saved': 4}
        assert read(host, at=5, text='hidden') == ['hidden']
        assert read(host, branch='side') == ['sibling']
        assert write(host, 'first', 1, 'alphabet')['replayed']
    finally:
        host.engine.close_all()


def test_import_binding_and_mixed_deployment(binary, tmp_path):
    root, out = tmp_path / 'source', tmp_path / 'new'
    current = folder(root / 'workspaces', 'current')
    current.mkdir(parents=True)
    (current / 'approval.key').write_bytes(bytes(32))
    (current / 'manifest.json').write_bytes(canonical(dict(id='current', docs=[], roots=[], scopes=['main'],
                                                          storage={'backend': 'blobdb'})))
    with opened(f'blobdb:{current / "store"}', StoreOptions(roots=[])):
        pass
    home = folder(root / 'workspaces', 'imported')
    home.mkdir(parents=True)
    (home / 'approval.key').write_bytes(bytes(range(32)))
    options = StoreOptions(docs=[EDGE], initial_nodes={'s': ['a', 'b']}, binding_keys=['row'],
                           initial_bindings={'row': dict(facet='lab.edge.Owner', scope='s', owner='a',
                                                         nodes={'home': 'b'})})
    info = dict(id='imported', docs=[EDGE], scopes=['s'], binding_keys=['row'],
                source=dict(name='lab', digest=digest(options.model_dump())))
    (home / 'manifest.json').write_bytes(canonical(info))
    with opened(f'sqlite:{home / "store"}', options) as db:
        db.manage('store', dict(cmd='archive', archive_path=str(folder(home, 'baseline'))))
    reports = migrate(binary, root, out)
    assert sorted(t['converted'] for t in reports) == [False, True]
    assert indexes.fingerprint(current) == indexes.fingerprint(out / current.relative_to(root))
    dest = out / home.relative_to(root)
    assert indexes.load(dest / 'manifest.json')['source'] == info['source']
    options = transfer.read_options(dest / 'manifest.json')
    assert options.binding_keys == ['row']
    cold, hot = tmp_path / 'backup.sqlite.zst', tmp_path / 'restored.blobdb'
    transfer.convert(dest / 'store', cold, options=options)
    with pytest.raises(MeanwhileError, match='binding'):
        transfer.convert(cold, hot, options=options.model_copy(update={'binding_keys': ['unknown']}))
    assert not hot.exists()
    transfer.convert(cold, hot, options=options)
    with transfer._opened(hot, options) as db, pytest.raises(MeanwhileError, match='undo'):
        db.manage('store', dict(cmd='undo', branch='main', expected_rev=1))


def test_sparse_copy_and_empty_lock(binary, tmp_path):
    root, out = tmp_path / 'source', tmp_path / 'destination'
    legacy(root, docs=[], name='empty')
    home = legacy(root)
    options = transfer.read_options(home / 'manifest.json')
    with opened(f'sqlite:{home / "store"}', options) as db:
        db.manage('store', dict(cmd='create_branch', name='side', from_branch='main', at=1))
        db.apply('store', workload.request(1, 'skip'))
        db.apply('store', workload.request(2, 'selected', branch='side'))
        db.manage('store', dict(cmd='copy', branch='side', at=4, target_uri=f'sqlite:{tmp_path / "copy"}'))
    (tmp_path / 'copy').replace(home / 'store')
    migrate(binary, root, out)
    assert transfer.read_options(folder(out / 'workspaces', 'empty') / 'manifest.json').roots == []
    dest = out / home.relative_to(root)
    with opened(f'sqlite:{dest / "store"}', transfer.read_options(dest / 'manifest.json')) as db:
        rows = db.manage('store', dict(cmd='timeline', branch='main', limit=10))['entries']
        assert [r['revision'] for r in rows] == [4, 2, 1, 0]


def test_multilock_readiness_and_cold_transfer(binary, tmp_path):
    root, out = tmp_path / 'source', tmp_path / 'new'
    home = legacy(root, docs=[])
    migrate(binary, root, out)
    home = out / home.relative_to(root)
    options = transfer.read_options(home / 'manifest.json')
    with opened(f'sqlite:{home / "store"}', options) as db:
        db.manage('store', dict(cmd='create_branch', name='test', from_branch='main', at=0))
        source_lock = db.blueprint('store', dict(cmd='blueprint_state', branch='test'))['lock_id']
        token = AuthorityToken(**{**workload.TOKEN, 'scope_grants': {'s': {'perms': ['read', 'write', 'author']}}})
        request = dict(branch='test', expected_rev=1, source_lock_id=source_lock, request_id='install',
                       docs=[workload.DOC], roots=['bench'], token=token.model_dump())
        preview = db.blueprint('store', dict(cmd='blueprint_preview', **request))
        db.blueprint('store', dict(cmd='blueprint_apply', **request, result_digest=preview['result_digest'],
                                   target_lock_id=preview['target_lock_id'], request_digest=digest(request),
                                   plan_digest=digest(request), report_digest=digest(preview)))
        db.manage('store', dict(cmd='archive', archive_path=str(folder(home, 'after'))))
    # Manifest still describes the empty genesis. The additional lock only
    # appears on a non-main branch and in its corresponding cold archive.
    before = indexes.fingerprint(out)
    result = indexes.run(indexes.helper(), out, {})
    assert result['ready'] and not result['migration_needed'], result
    history = result['targets'][0]['history']
    assert history['store']['locks'] == history['archives'][folder(home, 'after').name]['locks'] == 2
    assert indexes.fingerprint(out) == before
    archive, restored = tmp_path / 'export.blobdb.zst', tmp_path / 'import.blobdb'
    checksum = transfer.convert(home / 'store', archive, options=options)
    transfer.convert(archive, restored, options=options, expect_digest=checksum)
    with transfer._opened(restored, options) as db:
        for branch, version in [('main', source_lock), ('test', preview['target_lock_id'])]:
            assert db.blueprint('store', dict(cmd='blueprint_state', branch=branch))['lock_id'] == version
        assert db.blueprint('store', dict(cmd='blueprint_receipt', request_id='install'))['revision'] == 2
    with sqlite3.connect(home / 'store') as db:
        assert db.execute('delete from records where substr(k,1,1)=?', (b'd',)).rowcount == 1
    db.close()
    assert not indexes.run(indexes.helper(), out, {})['ready']
    with pytest.raises(MeanwhileError):
        transfer.convert(home / 'store', tmp_path / 'bad.sqlite', options=options)
    assert not (tmp_path / 'bad.sqlite').exists()


def test_cli_only_publishes_confirmed_copy(tmp_path, capsys):
    root, out = tmp_path / 'backup', tmp_path / 'new'
    home = legacy(root, docs=[])
    args = ['--root', str(root)]
    assert upgrade.main(['check', *args]) == 1
    token = json.loads(capsys.readouterr().out)['confirmation']
    assert upgrade.main(['migrate', *args, '--confirm', token, '--output', str(out)]) == 0
    assert json.loads(capsys.readouterr().out)['published'] == str(out)
    assert upgrade.main(['check', '--root', str(out)]) == 0
    assert 'confirmation' not in json.loads(capsys.readouterr().out)
    manifest = home / 'manifest.json'
    manifest.write_bytes(canonical({**indexes.load(manifest), 'docs': ['private-value']}))
    assert upgrade.main(['check', *args]) == 2
    assert 'private-value' not in capsys.readouterr().out


def test_existing_database_with_no_records_cannot_be_reinitialized(binary, tmp_path):
    root, out = tmp_path / 'source', tmp_path / 'out'
    home = legacy(root, docs=[])
    migrate(binary, root, out)
    for directory in (root, out):
        path = directory / home.relative_to(root)
        with sqlite3.connect(path / 'store') as db:
            db.execute('delete from records')
        db.close()
        before = indexes.fingerprint(directory)
        with pytest.raises((ValueError, MeanwhileError)):
            upgrade.run(binary, directory)
        assert not indexes.run(indexes.helper(), directory, {})['ready']
        with pytest.raises(MeanwhileError):
            transfer.convert(path / 'store', tmp_path / 'bad.sqlite',
                             options=transfer.read_options(path / 'manifest.json'))
        assert not (tmp_path / 'bad.sqlite').exists() and indexes.fingerprint(directory) == before


@pytest.mark.parametrize('problem', ['archive', 'docs', 'bridge', 'missing-binding', 'duplicate-key', 'wal',
                                     'link', 'hardlink', 'missing-store', 'legacy-format'])
def test_damaged_input_never_publishes(binary, tmp_path, problem):
    root, output = tmp_path / 'original', tmp_path / 'output'
    home = legacy(root)
    manifest = home / 'manifest.json'
    info = indexes.load(manifest)
    if problem == 'archive':
        folder(home, 'bad').write_bytes(b'corrupt')
    elif problem == 'docs':
        info['docs'][1]['pack']['version'] = 9
    elif problem == 'bridge':
        info['bridges'] = []
    elif problem == 'missing-binding':
        info['binding_keys'] = ['missing']
    elif problem == 'wal':
        (home / 'store-wal').touch()
    elif problem == 'link':
        (home / 'extra').symlink_to(home / 'approval.key')
    elif problem == 'hardlink':
        os.link(home / 'approval.key', tmp_path / 'link')
    elif problem == 'missing-store':
        (home / 'store').unlink()
    elif problem == 'legacy-format':
        with sqlite3.connect(home / 'store') as db:
            db.execute('update records set k=? where k=?', (b'config/2', b'config/3'))
        db.close()
    manifest.write_bytes((b'{"docs":[],' + canonical(info)[1:]) if problem == 'duplicate-key' else canonical(info))
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    with pytest.raises((ValueError, MeanwhileError, OSError)):
        upgrade.run(binary, root)
    with pytest.raises((ValueError, MeanwhileError, OSError)):
        upgrade.run(binary, root, output, 'invalid')
    assert not output.exists() and not list(tmp_path.glob('.blueprint-*'))
    assert before == {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_writer_source_and_output_races(binary, tmp_path, monkeypatch):
    root, out = tmp_path / 'owner', tmp_path / 'dest'
    home = legacy(root)
    with (root / '.writer').open('wb') as writer:
        fcntl.flock(writer, fcntl.LOCK_EX)
        with pytest.raises(ValueError, match='停服'):
            upgrade.run(binary, root)
    token = upgrade.run(binary, root)['confirmation']
    with pytest.raises(ValueError, match='outside'):
        upgrade.run(binary, root, home / 'nested', token)
    with pytest.raises(ValueError, match='confirmation'):
        upgrade.run(binary, root, out, 'wrong')
    original = upgrade._sync
    def change(path):
        original(path)
        (home / 'approval.key').write_bytes(bytes(32))
    monkeypatch.setattr(upgrade, '_sync', change)
    with pytest.raises(ValueError, match='source changed'):
        upgrade.run(binary, root, out, token)
    assert not out.exists()
    monkeypatch.setattr(upgrade, '_sync', original)
    with pytest.raises(ValueError, match='confirmation'):
        upgrade.run(binary, root, out, token)
    publish = upgrade._publish_blob
    def race(staged, final):
        final.mkdir()
        publish(staged, final)
    monkeypatch.setattr(upgrade, '_publish_blob', race)
    with pytest.raises(FileExistsError):
        upgrade.run(binary, root, out, upgrade.run(binary, root)['confirmation'])
    assert not list(out.iterdir())


def test_corrupt_staged_lock_blocks_publication(binary, tmp_path, monkeypatch):
    root, out = tmp_path / 'source', tmp_path / 'dest'
    legacy(root)
    before = indexes.fingerprint(root)
    token = upgrade.run(binary, root)['confirmation']
    inspect = upgrade.inspect_workspace

    def corrupt(home, *args, **kwargs):
        with sqlite3.connect(home / 'store') as db:
            assert db.execute('delete from records where substr(k,1,1)=?', (b'l',)).rowcount == 1
        db.close()
        return inspect(home, *args, **kwargs)

    monkeypatch.setattr(upgrade, 'inspect_workspace', corrupt)
    with pytest.raises(MeanwhileError):
        upgrade.run(binary, root, out, token)
    assert not out.exists() and indexes.fingerprint(root) == before
