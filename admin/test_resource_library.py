"""Exercise the management endpoints against private packages, without a server."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError
import yaml

import story_server  # noqa: F401  (sets up the engine and admin import paths)
from admin import routes
import resource_catalog
import resource_library as library
import resource_runtime


BASE = '''id: base
version: 1.0.0
resources:
  - id: base.Note
    type: core.ResourceType
    data:
      fields:
        title: {type: text, required: true}
        cost: {type: integer, default: 0, min: 0}
        source: {type: ref, target: base.Note}
      editor: [{title: 内容, fields: [title]}]
  - {id: base.Parent, type: base.Note, data: {title: 父项}}
  - {id: base.System, type: core.System, data: {}}
'''

LIFE = '''id: life
version: 1.0.0
requires: {base: 1.0.0}
resources:
  - {id: life.Child, type: base.Note, extends: base.Parent, data: {}}
  - id: life.Start
    type: core.Action
    data: {system: base.System, effects: [{emit: life.Started}]}
'''


class ResourceLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.tmp / 'content'
        self.enterContext(patch.object(library, 'CONTENT', self.root))
        self.base = self.root / 'base/package.yaml'
        self.life = self.root / 'life/package.yaml'
        for path, raw in [(self.base, BASE), (self.life, LIFE)]:
            path.parent.mkdir(parents=True)
            path.write_text(raw, encoding='utf-8', newline='\n')
        self.view = routes.api_resources()
        self.assertTrue(self.view['validation']['valid'], self.view['validation'])

    def body(self, **kwargs):
        return routes.PackageEditBody(revision=self.view['revision'], **kwargs)

    def test_catalog_source_and_reverse_index(self):
        self.assertEqual(self.view['packages']['life']['requires'], {'base': '1.0.0'})
        self.assertEqual(self.view['referenced_by']['base.System'], ['life.Start'])
        self.assertEqual(self.view['referenced_by']['base.Parent'], ['life.Child'])
        self.assertEqual(self.view['resources']['life.Child']['data'], {'title': '父项', 'cost': 0})
        self.assertEqual(self.view['manifests']['life']['data']['resources'][0]['data'], {})
        self.assertEqual(self.view['manifests']['life']['raw'], LIFE)

    def test_raw_preview_save_and_stale_write(self):
        raw = json.dumps(yaml.safe_load(LIFE))
        body = self.body(raw=raw)
        self.assertTrue(routes.api_validate_package('life', body)['valid'])
        self.assertEqual(self.life.read_text(), LIFE)
        result = routes.api_save_package('life', body)
        self.assertEqual(self.life.read_text(), raw)
        self.assertEqual(result, routes.api_resources())
        self.assertNotEqual(result['revision'], body.revision)
        with self.assertRaises(HTTPException) as caught:
            routes.api_save_package('life', self.body(raw=LIFE))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.life.read_text(), raw)
        with self.assertRaises(ValidationError):
            routes.PackageEditBody(raw=LIFE)

    def test_form_update_and_create(self):
        child = self.view['manifests']['life']['data']['resources'][0]
        result = routes.api_save_package('life', self.body(resource={**child, 'metadata': {'name': '甲'}}))
        self.assertEqual(result['manifests']['life']['data']['resources'][0]['data'], {})
        self.view = result
        note = {'id': 'life.New', 'type': 'base.Note', 'data': {'title': '乙', 'source': 'life.Child'}}
        self.view = routes.api_save_package('life', self.body(resource=note, create=True))
        self.assertEqual(self.view['referenced_by']['life.Child'], ['life.New'])
        self.assertEqual(resource_catalog.load(root=self.root)['resources'], self.view['resources'])
        for edit in [dict(resource=note, create=True), dict(resource={**note, 'id': 'base.Parent'}),
                     dict(resource={**note, 'id': 'life.Unknown'}), dict(raw=LIFE, resource=note),
                     dict(resource={**note, 'data': {'title': '乙', 'cost': -1}})]:
            with self.subTest(edit=edit), self.assertRaises(HTTPException):
                routes.api_save_package('life', self.body(**edit))
        self.assertEqual(self.view, routes.api_resources())

    def test_reject_invalid_catalog_and_runtime_before_write(self):
        for raw in [LIFE.replace('id: life\n', 'id: other\n'), LIFE + 'id: life\n',
                    LIFE.replace('1.0.0', '2.0.0'), LIFE.replace('base.System', 'base.Unknown'),
                    LIFE.replace('base.Parent', 'life.Child'), LIFE.replace('life.Started', 'base.Event'),
                    LIFE.replace('id: life\n', 'id: !!str life\n'), 'id: life\nresources: &a [*a]',
                    LIFE.replace('id: life\n', '<<: {id: life}\n')]:
            for method in (routes.api_validate_package, routes.api_save_package):
                with self.subTest(raw=raw, method=method), self.assertRaises(HTTPException) as caught:
                    method('life', self.body(raw=raw))
                self.assertEqual(caught.exception.status_code, 400)
            self.assertEqual(self.life.read_text(), LIFE)
        with self.assertRaises(HTTPException):
            routes.api_save_package('base', self.body(raw=BASE.replace('1.0.0', '2.0.0')))
        self.assertEqual(self.base.read_text(), BASE)

    def test_repair_invalid_source(self):
        self.life.write_text('id: [')
        self.view = routes.api_resources()
        self.assertFalse(self.view['validation']['valid'])
        self.assertEqual(self.view['manifests']['life']['raw'], 'id: [')
        result = routes.api_save_package('life', self.body(raw=LIFE))
        self.assertTrue(result['validation']['valid'])

    def test_dependency_changed_during_validation(self):
        with patch.object(resource_runtime, 'validate', side_effect=lambda _: self.base.write_text(BASE + '# 变更')):
            with self.assertRaises(HTTPException) as caught:
                routes.api_save_package('life', self.body(raw=LIFE + '# 草稿'))
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.life.read_text(), LIFE)
        self.assertEqual(list(self.life.parent.iterdir()), [self.life])

    def test_reject_traversal_and_symlinks_at_every_level(self):
        for name in ('', '.', '..', '../life', 'a/b', 'a\\b', '/tmp', 'core', 'life\x00'):
            with self.subTest(name=name), self.assertRaises(HTTPException) as caught:
                routes.api_save_package(name, self.body(raw=LIFE))
            self.assertEqual(caught.exception.status_code, 400)
        for path in (self.life, self.life.parent, self.root):
            outside = self.tmp / 'outside'
            path.rename(outside)
            path.symlink_to(outside, target_is_directory=outside.is_dir())
            with self.subTest(path=path), self.assertRaises(HTTPException):
                routes.api_resources()
            with self.assertRaises(HTTPException):
                routes.api_save_package('life', self.body(raw=LIFE + '# 草稿'))
            path.unlink()
            outside.rename(path)
            self.assertEqual(self.life.read_text(), LIFE)

    def test_package_swapped_for_symlink_during_validation(self):
        outside = self.tmp / 'outside'

        def swap(_):
            self.life.parent.rename(outside)
            self.life.parent.symlink_to(outside, target_is_directory=True)

        with patch.object(resource_runtime, 'validate', side_effect=swap), self.assertRaises(HTTPException):
            routes.api_save_package('life', self.body(raw=LIFE + '# 草稿'))
        self.assertEqual((outside / 'package.yaml').read_text(), LIFE)
        self.assertEqual(len(list(outside.iterdir())), 1)
