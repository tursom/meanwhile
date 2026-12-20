"""Library pack protection, detail retrieval, and MW authoring persistence."""
from pathlib import Path

from meanwhile.server.testing import ephemeral_server


LIB = '/api/v2/library/packs'


def _fork_sample_mw(pkg='my.note_demo', title='我的笔记小样'):
    return f'''pack {pkg} @1
use std.spatial @1

guide {{
    title: "{title}"
    role: "带领玩家体验一段简短探索。"
    rules: [
        "先描述环境，再等待玩家回应。",
    ]
}}

component NoteCard on node requires std.spatial::Spatial {{
    title: str = "",
    pinned: bool = false,
}}
'''


def test_builtin_packs_are_read_only_and_expose_source():
    with ephemeral_server() as s:
        catalog = s.call(LIB, token='manage')
        by_id = {p['id']: p for p in catalog['packs']}
        assert by_id['std.inventory']['origin'] == 'builtin'
        assert by_id['std.inventory']['editable'] is False
        assert by_id['std.inventory']['has_mw_source'] is True
        assert by_id['km.api']['has_mw_source'] is False
        assert by_id['story.nightbus']['origin'] == 'builtin'
        assert by_id['story.nightbus']['has_mw_source'] is True
        assert by_id['story.nightbus']['title'] == '劳驾，开一下门'

        detail = s.call(LIB + '/story.nightbus', token='manage')
        assert detail['origin'] == 'builtin'
        assert detail['editable'] is False
        assert detail['has_mw_source'] is True
        assert 'pack story.nightbus @1' in detail['mw_source']
        assert detail['studio_yaml'] is not None
        assert detail['document']['pack']['id'] == 'story.nightbus'

        rev = catalog['revision']
        err = s.call(LIB + '/story.nightbus',
                     dict(document=detail['document'], expected_revision=rev),
                     'manage', 403, method='PUT')['error']
        assert err['context']['reason'] == 'builtin_read_only'

        err = s.call(LIB + '/story.nightbus',
                     dict(expected_revision=rev),
                     'manage', 403, method='DELETE')['error']
        assert err['context']['reason'] == 'builtin_read_only'

        for reserved in ('std.custom_pack', 'rpg.custom_pack', 'km.custom_pack',
                         'rules.custom_pack', 'story.custom_pack'):
            err = s.call(LIB + '/' + reserved,
                         dict(mw_source=_fork_sample_mw(reserved), expected_revision=rev),
                         'manage', 403, method='PUT')['error']
            assert err['context']['reason'] == 'protected_namespace'


def test_user_mw_pack_compile_save_update_and_delete():
    with ephemeral_server() as s:
        rev = s.call(LIB, token='manage')['revision']
        source = _fork_sample_mw('my.note_demo', '旅人笔记')
        studio = 'format: meanwhile.studio/1\nid: my.note_demo\nmatch_packs: [my.note_demo]\n'

        saved = s.call(LIB + '/my.note_demo',
                       dict(mw_source=source, studio_yaml=studio, expected_revision=rev),
                       'manage', method='PUT')
        entry = next(p for p in saved['packs'] if p['id'] == 'my.note_demo')
        assert entry['origin'] == 'user'
        assert entry['editable'] is True
        assert entry['has_mw_source'] is True
        assert entry['title'] == '旅人笔记'

        detail = s.call(LIB + '/my.note_demo', token='manage')
        assert detail['mw_source'] == source
        assert detail['studio_yaml'] == studio
        assert detail['document']['pack'] == {'id': 'my.note_demo', 'version': 1}
        assert 'NoteCard' in detail['document']['components']

        # Invalid MW source is rejected without changing the catalog revision.
        bad = s.call(LIB + '/my.note_demo',
                     dict(mw_source='pack my.note_demo @1\ncomponent Bad on nope {}',
                          expected_revision=saved['revision']),
                     'manage', 422, method='PUT')['error']
        assert bad['code'] == 'COMPILE_ERROR'
        assert s.call(LIB, token='manage')['revision'] == saved['revision']

        # Package id mismatch between URL and MW header is rejected.
        mismatch = s.call(LIB + '/my.other_name',
                          dict(mw_source=source, expected_revision=saved['revision']),
                          'manage', 422, method='PUT')['error']
        assert mismatch['code'] == 'SCHEMA_INVALID'

        # Deleting removes both catalog entry and persisted sidecar.
        after_delete = s.call(LIB + '/my.note_demo',
                              dict(expected_revision=saved['revision']),
                              'manage', method='DELETE')
        assert all(p['id'] != 'my.note_demo' for p in after_delete['packs'])
        assert s.call(LIB + '/my.note_demo', token='manage', expected=404)['error']['code'] == 'NOT_FOUND'

        uid = s.call('/api/v2/me', token='session')['principal']
        source_dir = s.app.state.deployment.tenant(uid).host._source_dir()
        assert not list(Path(source_dir).glob('*.json'))


def test_raw_document_overwrite_clears_stale_mw_sidecar():
    with ephemeral_server() as s:
        rev = s.call(LIB, token='manage')['revision']
        saved = s.call(LIB + '/my.mixed',
                       dict(mw_source=_fork_sample_mw('my.mixed', '初始版'), expected_revision=rev),
                       'manage', method='PUT')
        assert s.call(LIB + '/my.mixed', token='manage')['has_mw_source'] is True

        doc = {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'my.mixed', 'version': 1}}
        updated = s.call(LIB + '/my.mixed',
                         dict(document=doc, expected_revision=saved['revision']),
                         'manage', method='PUT')
        detail = s.call(LIB + '/my.mixed', token='manage')
        assert updated['revision'] != saved['revision']
        assert detail['has_mw_source'] is False
        assert detail['mw_source'] is None


def test_legacy_user_pack_with_reserved_prefix_remains_editable():
    with ephemeral_server() as s:
        uid = s.call('/api/v2/me', token='session')['principal']
        host = s.app.state.deployment.tenant(uid).host
        # Seed a legacy user pack named story.legacy_user directly in library.json.
        import json
        lib = host.library()
        legacy = {'format': 'meanwhile.blueprint/2', 'pack': {'id': 'story.legacy_user', 'version': 1}}
        host.root.mkdir(parents=True, exist_ok=True)
        (host.root / 'library.json').write_bytes(
            json.dumps({'active': [*lib.packs.values(), legacy], 'history': []}).encode()
        )
        rev = s.call(LIB, token='manage')['revision']
        entry = next(p for p in s.call(LIB, token='manage')['packs'] if p['id'] == 'story.legacy_user')
        assert entry['origin'] == 'user'
        assert entry['editable'] is True

        updated_doc = {
            'format': 'meanwhile.blueprint/2',
            'pack': {'id': 'story.legacy_user', 'version': 1},
            'components': {'Note': {'target': 'node'}},
        }
        after_put = s.call(LIB + '/story.legacy_user',
                           dict(document=updated_doc, expected_revision=rev),
                           'manage', method='PUT')
        assert any(p['id'] == 'story.legacy_user' for p in after_put['packs'])

        # Still blocks creating a brand-new pack with a reserved prefix.
        err = s.call(LIB + '/story.brand_new',
                     dict(document={'format': 'meanwhile.blueprint/2',
                                    'pack': {'id': 'story.brand_new', 'version': 1}},
                          expected_revision=after_put['revision']),
                     'manage', 403, method='PUT')['error']
        assert err['context']['reason'] == 'protected_namespace'

