"""Casting storage and real Admin HTTP requests, always with disposable slots."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote

from story_server.test_http import IsolatedHTTP
import casting_presets as presets


FRIEND = {'add': {'friend': {'card': 'shared.anna'}}}
TEACHER = {'replace': {'teacher': {'card': 'shared.anna'}}}
PRESETS = '/api/v1/casting-presets'
OPTIONS = '/api/v1/stories/daycare/casting'
PREVIEW = OPTIONS + '/preview'
NEW = '/api/v1/saves/new'


class PresetStorage(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.slots = self.base / 'saves'
        self.path = self.slots / presets.FILE

    def test_validation_and_isolation(self):
        self.assertEqual(presets.list_presets(self.slots), {})
        self.assertFalse(self.slots.exists())
        for name in ('', '..', 'a/b', 'a\\b', ' a', 'a ', 'a\n', 'a' * 49, None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                presets.save(self.slots, name, FRIEND)
        with self.assertRaises(ValueError):
            presets.save(self.slots, '无效', [])
        with self.assertRaises(ValueError):
            presets.save(self.slots, '朋友', FRIEND, overwrite='false')
        self.assertFalse(self.path.exists())
        raw = {'add': {'friend': {'card': 'shared.anna', 'arrival': 'immediate'}}}
        saved = presets.save(self.slots, '朋友 A', raw)
        self.assertEqual(saved, {'朋友 A': FRIEND})
        self.assertEqual(json.loads(self.path.read_text()), saved)
        if os.name != 'nt':
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        self.assertEqual(presets.list_presets(self.base / 'other'), {})
        self.assertEqual(presets.delete(self.slots, '朋友 A'), {})
        self.assertEqual(presets.list_presets(self.slots), {})

    def test_concurrent_writers_do_not_lose_updates(self):
        def create(name):
            try:
                presets.save(self.slots, name, FRIEND)
                return True
            except presets.PresetConflict:
                return False

        names = [f'朋友 {n}' for n in range(12)]
        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(sum(pool.map(create, names * 2)), len(names))
        self.assertCountEqual(presets.list_presets(self.slots), names)

    def test_concurrent_lock_creation_returns_enoent(self):
        open_file = presets.files.open_file

        def race(folder, name, flags):
            if name == presets.LOCK and flags & os.O_CREAT:
                # Another writer created the lock while macOS reported ENOENT.
                (self.slots / name).touch(exist_ok=False)
                raise FileNotFoundError(name)
            return open_file(folder, name, flags)

        with patch.object(presets.files, 'open_file', side_effect=race):
            presets.save(self.slots, '朋友', FRIEND)
        self.assertEqual(presets.list_presets(self.slots), {'朋友': FRIEND})

    def test_failed_replace_preserves_file_and_removes_temp(self):
        saved = presets.save(self.slots, '原版', FRIEND)
        before = set(self.slots.iterdir())
        with patch.object(os, 'replace', side_effect=OSError('failed')), self.assertRaises(OSError):
            presets.save(self.slots, '新版', TEACHER)
        self.assertEqual(set(self.slots.iterdir()), before)
        self.assertEqual(presets.list_presets(self.slots), saved)

    def test_bad_files_are_not_overwritten(self):
        self.slots.mkdir()
        for raw in ('{', '[]', '{"a":{},"a":{}}', '{"../a":{}}', '{"a":null}', '{"a":{"add":42}}'):
            self.path.write_text(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                presets.save(self.slots, '新版', FRIEND, overwrite=True)
            self.assertEqual(self.path.read_text(), raw)
        with patch.object(presets, 'MAX_BYTES', 4), self.assertRaises(ValueError):
            presets.list_presets(self.slots)
        self.path.write_text('{}')
        with patch.object(presets, 'MAX_BYTES', 4), self.assertRaises(ValueError):
            presets.save(self.slots, '新版', FRIEND)
        self.assertEqual(self.path.read_text(), '{}')

    def test_rejects_links_and_special_files(self):
        self.slots.mkdir()
        target = self.base / 'private'
        target.write_text('{}')
        for name in (presets.LOCK, presets.FILE):
            path = self.slots / name
            for link in (path.symlink_to, path.hardlink_to):
                link(target)
                with self.subTest(name=name, link=link), self.assertRaises(ValueError):
                    presets.save(self.slots, '新版', FRIEND)
                path.unlink()
        if hasattr(os, 'mkfifo'):
            os.mkfifo(self.path)
            with self.assertRaises(ValueError):
                presets.list_presets(self.slots)
        alias = self.base / 'alias'
        alias.symlink_to(self.slots, target_is_directory=True)
        with self.assertRaises(ValueError):
            presets.list_presets(alias)
        self.assertEqual(target.read_text(), '{}')


class CastingHTTP(IsolatedHTTP):
    def test_requires_admin(self):
        for path, body in ((OPTIONS, None), (PREVIEW, {}), (PRESETS, None), (PRESETS, {}), (NEW, {})):
            self.call(path, body, expected=403)
        self.call(PREVIEW, {'inspect': True}, expected=403)
        self.call(PREVIEW, {'inspect': True}, token=None, expected=401)
        self.call(PRESETS + '/test', method='DELETE', expected=403)
        self.assertEqual(list(self.slots.iterdir()), [])

    def test_inspect_is_strict_and_preview_only(self):
        for value in ('true', 'false', 1, None):
            with self.subTest(value=value):
                self.call(PREVIEW, {'inspect': value}, 'admin', 422)
        self.call(NEW, {'name': '测试', 'story_id': 'daycare', 'inspect': True}, 'admin', 422)
        self.call(PRESETS, {'name': '测试', 'casting': FRIEND, 'inspect': True}, 'admin', 422)
        self.assertEqual(list(self.slots.iterdir()), [])

    def test_inspect_initial_is_request_scoped_and_preset_is_reusable(self):
        profile = {'identity': {'name': '木木'}, 'supplement': 'private-preview-note'}
        plan = {'initial': {'characters': {'child': {'profile': profile}}}}
        self.call(PRESETS, {'name': '改名', 'casting': plan}, 'admin')
        args = {'preset': '改名', 'seed': 42}
        inspected = self.call(PREVIEW, dict(args, inspect=True), 'admin')
        initial = inspected.pop('initial')
        digest = inspected.pop('preset_digest')
        child = initial['characters']['child']
        self.assertEqual(child['profile']['identity']['name'], '木木')
        self.assertEqual(child['profile']['supplement'], profile['supplement'])
        self.assertNotIn('id', child['profile'])
        self.assertIn('teacher', initial['characters'])
        self.assertIn('scenes', initial)
        for body in (args, {'casting': plan, 'seed': 42, 'inspect': False}):
            preview = self.call(PREVIEW, body, 'admin')
            if 'preset' in body:
                self.assertEqual(preview.pop('preset_digest'), digest)
            self.assertEqual(preview, inspected)
            self.assertNotIn(profile['supplement'], json.dumps(preview))
            self.assertEqual(preview['cast']['child']['name'], '木木')
        self.assertEqual(self.call(PRESETS, token='admin')['presets']['改名'], plan)
        create = dict(args, name='测试', story_id='daycare', revision=inspected['revision'])
        self.call(NEW, create, 'admin', 400)
        saved = self.call(NEW, dict(create, preset_digest=digest), 'admin')
        person = saved['head_detail']['snapshot']['characters']['child']
        self.assertEqual(person['profile']['identity']['name'], '木木')

    def test_initial_cannot_override_system_fields(self):
        plan = {'initial': {'characters': {'child': {'profile': {'id': 'shared.anna'}}}}}
        self.call(PREVIEW, {'casting': plan, 'inspect': True}, 'admin', 400)
        self.call(PRESETS, {'name': '违规', 'casting': plan}, 'admin', 400)
        self.call(NEW, {'name': '违规', 'story_id': 'daycare', 'casting': plan}, 'admin', 400)
        self.assertEqual(self.call(PRESETS, token='admin')['presets'], {})
        self.assertEqual(self.call('/api/v1/saves')['saves'], [])

    def test_preset_crud_shared_with_cli(self):
        body = {'name': '朋友 A', 'casting': FRIEND}
        path = PRESETS + '/' + quote(body['name'])
        empty = {'presets': {}}
        self.assertEqual(self.call(PRESETS, token='admin'), empty)
        first = self.call(PRESETS, body, 'admin')
        self.assertEqual(first['presets'], presets.list_presets(self.slots))
        replacement = dict(body, casting=TEACHER)
        self.call(PRESETS, replacement, 'admin', 409)
        self.call(PRESETS, dict(replacement, overwrite='false'), 'admin', 422)
        self.call(PRESETS, dict(body, name='../outside'), 'admin', 400)
        self.call(PRESETS, dict(body, casting={'add': 42}, overwrite=True), 'admin', 400)
        self.assertEqual(self.call(PRESETS, token='admin'), first)
        updated = self.call(PRESETS, dict(replacement, overwrite=True), 'admin')
        self.assertNotEqual(first, updated)
        self.assertEqual(updated, self.call(PRESETS, token='admin'))
        self.assertEqual(self.call(path, token='admin', method='DELETE'), empty)
        self.call(path, token='admin', method='DELETE', expected=404)
        self.assertEqual(presets.list_presets(self.slots), {})

    def test_options_preview_and_creation(self):
        import casting
        import resource_library

        start = '雨天晚接'
        options = self.call(OPTIONS + '?start=' + quote(start), token='admin')
        revision = options.pop('revision')
        with resource_library.scoped_manifests(revision):
            self.assertEqual(options, casting.options('daycare', start=start))
        args = {'start': start, 'player': 'daycare.Child', 'answers': {'name': '小林'}, 'seed': 42}
        presets.save(self.slots, '换老师', TEACHER)
        result = self.call(PREVIEW, dict(args, preset='换老师'), 'admin')
        digest = result.pop('preset_digest')
        self.assertEqual(result['revision'], revision)
        self.assertEqual(result, self.call(PREVIEW, dict(args, casting=TEACHER), 'admin'))
        self.assertEqual(result['seed'], 42)
        self.assertIsInstance(result['warnings'], list)
        self.assertEqual(result['cast']['child']['name'], '小林')
        teacher = result['cast']['teacher']
        self.assertTrue({'card', 'name', 'occupation', 'scene', 'age_years'} <= teacher.keys())
        self.assertEqual(teacher['card'], 'shared.anna')
        self.assertEqual(self.call('/api/v1/saves'), {'active_slot': None, 'saves': []})
        for name, source in (('预设', {'preset': '换老师', 'preset_digest': digest}), ('直接', {'casting': TEACHER})):
            body = dict(args, name=name, story_id='daycare', switch_to=False, revision=revision, **source)
            detail = self.call(NEW, body, 'admin')
            snapshot = detail['head_detail']['snapshot']
            self.assertFalse(detail['active'])
            self.assertEqual(snapshot['characters']['teacher']['profile']['id'], teacher['card'])
            self.assertEqual(snapshot['resources']['seed'], result['seed'])
        presets.delete(self.slots, '换老师')
        saved = self.call('/api/v1/saves/' + quote('预设'), token='admin')
        self.assertEqual(saved['head_detail']['snapshot']['characters']['teacher']['profile']['id'], 'shared.anna')

    def test_cross_story_reuse_and_invalid_requests(self):
        presets.save(self.slots, '朋友', FRIEND)
        for story_id in ('daycare', 'herbalist'):
            preview = self.call(f'/api/v1/stories/{story_id}/casting/preview', {'preset': '朋友'}, 'admin')
            self.assertEqual(preview['cast']['friend']['card'], 'shared.anna')
        for path, args in ((PREVIEW, {}), (NEW, {'name': '无效', 'story_id': 'daycare'})):
            if path == NEW:
                args['preset_digest'] = preview['preset_digest']
            self.call(path, dict(args, casting={}, preset='朋友'), 'admin', 400)
            self.call(path, dict(args, preset='不存在'), 'admin', 404)
            self.call(path, dict(args, preset=''), 'admin', 400)
            args.pop('preset_digest', None)
            self.call(path, dict(args, casting={'add': 42}), 'admin', 400)
        self.assertEqual(self.call('/api/v1/saves'), {'active_slot': None, 'saves': []})
