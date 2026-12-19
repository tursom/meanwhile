"""Directory packages, private authoring metadata and Studio sidecars on synthetic trees."""
import json
from pathlib import Path
import subprocess

import pytest

from meanwhile.apps.core.studio_assets import presets, read_view, views
from meanwhile.sdk import MwError, compile_blueprint, compile_mw, parse_mw
from meanwhile.sdk.mw import compile_packs, read_documents, read_packs
from meanwhile.sdk.sources import read_document


MANIFEST = '[package]\nname = "demo.read"\nversion = 1\n'
VIEW = 'view Reading() { project { value: twice(3) } }\n'
FUNCTION = 'fn twice(x: int) -> int { return x * 2 }\n'


@pytest.fixture
def package(tmp_path):
    directory = tmp_path / 'demo' / 'reader'
    directory.mkdir(parents=True)
    (directory / 'pack.toml').write_text(MANIFEST, encoding='utf8')
    (directory / 'b.mw').write_text(FUNCTION, encoding='utf8')
    (directory / 'a.mw').write_text(VIEW, encoding='utf8')
    return directory


def test_directory_manifest_and_member_read_the_same_document(package, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    standalone = 'pack demo.read @1\n' + VIEW + FUNCTION
    expected = parse_mw(standalone)
    for path in [package, package / 'pack.toml', package / 'a.mw', package / 'b.mw']:
        doc = read_document(path.relative_to(tmp_path))
        assert json.loads(json.dumps(doc)) == expected
        assert doc.source_files == [str(package / name) for name in ('pack.toml', 'a.mw', 'b.mw')]
        assert doc.locations['views.Reading']['file'] == 1
        assert doc.locations['predicates.twice']['file'] == 2
    assert compile_packs(tmp_path) == compile_mw(standalone)


def test_mixed_batch_and_pack_tree_keep_one_document_per_package(package, tmp_path):
    old = tmp_path / 'demo' / 'old'
    old.mkdir()
    legacy = old / 'blueprint.mw'
    legacy.write_text('pack demo.old @1 use demo.read @1', encoding='utf8')
    (old / 'draft.mw').write_text('not a member', encoding='utf8')
    raw = tmp_path / 'demo' / 'raw' / 'blueprint.yaml'
    raw.parent.mkdir()
    raw.write_text('format: meanwhile.blueprint/2\npack: {id: demo.raw, version: 1}', encoding='utf8')
    docs = read_documents([raw, package / 'a.mw', legacy])
    assert [doc['pack']['id'] for doc in docs] == ['demo.raw', 'demo.read', 'demo.old']
    assert type(docs[0]) is dict
    assert read_packs(tmp_path) == [docs[2], docs[0], docs[1]]
    assert compile_packs(tmp_path) == compile_blueprint(docs)


@pytest.mark.parametrize('other', ['b.mw', 'pack.toml', '.'])
def test_duplicate_package_paths_are_not_silently_coalesced(package, other, monkeypatch):
    monkeypatch.chdir(package)
    with pytest.raises(ValueError, match='only once'):
        read_documents([Path('a.mw'), package / other])


def test_explicit_yaml_cannot_bypass_a_manifest_conflict(package):
    raw = package / 'blueprint.yaml'
    raw.write_text('format: meanwhile.blueprint/2\npack: {id: demo.raw, version: 1}', encoding='utf8')
    with pytest.raises(MwError, match='pack.toml'):
        read_document(raw)


def test_buffers_do_not_load_their_filename_or_its_package(package):
    (package / 'pack.toml').write_text('invalid', encoding='utf8')
    filename = str(package / 'a.mw')
    text = 'pack standalone @1\n' + FUNCTION
    assert parse_mw(text, filename=filename)['pack']['id'] == 'standalone'
    assert compile_mw(text, filename=filename) == compile_mw(text)
    with pytest.raises(MwError) as error:
        parse_mw(VIEW, filename=filename)
    assert error.value.filename == filename


def test_standalone_files_ignore_ancestor_manifest_and_keep_batch_order(package):
    drafts = package / 'drafts'
    drafts.mkdir()
    first = drafts / 'one.mw'
    second = drafts / 'two.mw'
    raw = drafts / 'three.json'
    first.write_text('pack first @1', encoding='utf8')
    second.write_text('pack second @1', encoding='utf8')
    raw.write_text(json.dumps(parse_mw('pack third @1')), encoding='utf8')
    docs = read_documents([second, raw, first])
    assert [doc['pack']['id'] for doc in docs] == ['second', 'third', 'first']
    assert type(docs[1]) is dict


def test_parse_reports_bad_sibling_not_requested_member(package):
    bad = package / 'b.mw'
    bad.write_bytes('// 注释\n\\'.encode())
    with pytest.raises(MwError) as error:
        read_document(package / 'a.mw')
    assert error.value.filename == str(bad)
    assert (error.value.line, error.value.col, error.value.start) == (2, 1, len('// 注释\n'.encode()))


def test_missing_dependency_points_to_manifest_key(package):
    manifest = package / 'pack.toml'
    manifest.write_text(MANIFEST + '[dependencies]\n"demo.missing" = 1\n', encoding='utf8')
    doc = read_document(package / 'a.mw')
    with pytest.raises(MwError, match='demo.missing') as error:
        compile_mw('pack app @1', dependencies=[doc])
    assert (error.value.filename, error.value.line) == (str(manifest), 5)


def test_compile_and_calls_report_the_original_member_from_the_snapshot(package):
    (package / 'pack.toml').write_text(MANIFEST + '[dependencies]\n"demo.base" = 1\n', encoding='utf8')
    member = package / 'a.mw'
    member.write_text('// 调用\n' + VIEW.replace('twice', 'demo.base::plus'), encoding='utf8')
    base = parse_mw('pack demo.base @1 fn plus(x: int, y: int) -> int { return x + y }')
    docs = [base, read_document(package / 'b.mw')]
    member.unlink()
    for check in [lambda: compile_blueprint(docs), lambda: compile_mw('pack app @1', dependencies=docs)]:
        with pytest.raises(MwError, match='plus expects 2') as error:
            check()
        assert error.value.filename == str(member)
        assert error.value.line == 2


def test_private_adapter_round_trips_sources_and_resolves_optional_filename(package, monkeypatch):
    files = [str(package / name) for name in ('pack.toml', 'a.mw', 'b.mw')]
    span = dict(file=1, start=12, end=14, line=2, col=3)
    data = dict(doc=dict(pack=dict(id='demo.read', version=1)), source_files=files,
                locations={'views.Reading': span}, external_calls=[dict(span=span)], validation_actions={})

    def run(args, *, input, capture_output):
        _, flag, op = args
        assert flag == '--sdk'
        batch = [json.loads(line) for line in input.splitlines()]
        if op == 'parse':
            assert batch == [dict(package_path=files[2])]
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(data).encode())
        assert batch[0] == data
        diagnostic = dict(span=span, message='bad call')
        if op == 'compile':
            assert batch[1] == dict(source='pack app @1', format='mw')
            diagnostic['filename'] = files[0]
        else:
            assert op == 'calls'
        return subprocess.CompletedProcess(args, 1, stderr=json.dumps([0, diagnostic]).encode())

    monkeypatch.chdir(package)
    monkeypatch.setattr(subprocess, 'run', run)
    doc = read_document(Path('b.mw'))
    assert json.loads(json.dumps(doc)) == data['doc']
    with pytest.raises(MwError, match='a.mw:2:3: bad call'):
        compile_blueprint([doc])
    with pytest.raises(MwError, match='pack.toml:2:3: bad call'):
        compile_mw('pack app @1', dependencies=[doc])


def test_studio_discovers_manifest_sidecars_and_isolates_warnings(package, tmp_path):
    packs = {'demo.read'}
    config = dict(format='meanwhile.studio/1', id='reader', match_packs=list(packs),
                  workspace=dict(pages={}, default_tabs=[]))
    sidecar = package / 'studio.yaml'
    sidecar.write_text(json.dumps(config), encoding='utf8')
    view = package / 'views' / 'panel'
    view.mkdir(parents=True)
    manifest = dict(format='meanwhile.studio.view/1', id='panel', title='Read', match_packs=list(packs))
    (view / 'manifest.json').write_text(json.dumps(manifest), encoding='utf8')
    (view / 'index.html').write_text('<p>OK</p>', encoding='utf8')
    warnings = []
    assert presets(tmp_path, packs, warnings) == [config]
    assert [v.id for v in views(tmp_path, packs, warnings)] == ['panel']
    assert read_view(tmp_path, packs, 'panel').html == '<p>OK</p>'
    assert not presets(tmp_path, set(), warnings) and not views(tmp_path, set(), warnings)
    assert not warnings

    sidecar.write_text('id: bad', encoding='utf8')
    assert not presets(tmp_path, packs, warnings)
    assert read_view(tmp_path, packs, 'panel') is not None
    (view / 'index.html').unlink()
    assert not views(tmp_path, packs, warnings)
    assert len(warnings) == 2 and 'studio.yaml' in warnings[0] and 'manifest.json' in warnings[1]

    # Loose .mw files do not mark a package. Invalid assets should no longer be visited.
    (package / 'pack.toml').unlink()
    assert not presets(tmp_path, packs, warnings) and not views(tmp_path, packs, warnings)
    assert len(warnings) == 2


def test_symlinks_do_not_mark_a_package_or_load_a_standalone_source(package, tmp_path):
    manifest = package / 'pack.toml'
    target = manifest.rename(tmp_path / 'other.toml')
    try:
        manifest.symlink_to(target)
    except OSError as exc:
        pytest.skip(f'cannot create symlinks: {exc}')
    (package / 'studio.yaml').write_text('invalid', encoding='utf8')
    warnings = []
    assert not presets(tmp_path, {'demo.read'}, warnings) and not warnings
    alias = tmp_path / 'alias.mw'
    alias.symlink_to(package / 'a.mw')
    with pytest.raises(ValueError, match='regular file'):
        read_document(alias)
