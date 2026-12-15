"""Run with python -m unittest tools.test_migrate_package_v2."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from uuid import UUID, uuid4

import yaml

if __package__:
    from . import migrate_package_v2 as tool
else:
    import migrate_package_v2 as tool


def package(name, **requires):
    return dict(id=name, version='2.3.4', requires=requires, resources=[
        dict(id=f'{name}.Note', type='core.System', data={'id': 'inner'})])


def put(root, data):
    path = root / data['id'] / 'package.yaml'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data).encode())
    return path


class PackageMigration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / 'old'
        self.dst = self.root / 'new'
        self.namespace = uuid4()
        self.enterContext(redirect_stdout(StringIO()))

    def write(self, **kwargs):
        tool.migrate(self.src, self.dst, write=True, namespace=self.namespace, **kwargs)

    def test_cli_preview_is_read_only_and_namespace_is_per_collection(self):
        ids = set()
        for name in ('one', 'two'):
            source = put(self.root / name, package('demo'))
            original = source.read_bytes()
            target = self.root / (name + '-v2')
            cmd = [sys.executable, tool.__file__, source.parent, target]
            preview = subprocess.check_output(cmd, text=True)
            self.assertFalse(target.exists())
            namespace = re.search(r'--namespace (\S+)', preview)[1]
            subprocess.check_output([*cmd, '--namespace', namespace, '--write'])
            self.assertEqual(source.read_bytes(), original)
            result = json.loads((target / 'demo/package.yaml').read_bytes())
            self.assertIn(result['package_id'], preview)
            ids.update((result['package_id'], result['resources'][0]['resource_id']))
        self.assertEqual(len(ids), 4)
        self.assertNotIn('53870ef2-8ac5-5efd-a1c4-507cbe7aea8a', ids)

    def test_yaml_insertion_preserves_original_bytes(self):
        path = put(self.src, package('demo'))
        original = ('\ufeff# header\r\n---\r\nid: demo  # comment\r\nversion: 2.3.4\r\nresources:\r\n'
                    '  - id: "demo.Note"  # title\r\n    type: core.System\r\n    data:\r\n'
                    '      text: |-\r\n        - id: demo.Fake\r\n        # literal').encode()
        path.write_bytes(original)
        self.write()
        output = (self.dst / 'demo/package.yaml').read_bytes()
        self.assertNotIn(b'\n', output.replace(b'\r\n', b''))
        self.assertNotIn('dependency_ids', yaml.safe_load(output))
        self.assertEqual(original, re.sub(rb'(?m)^ *(format|package_id|resource_id|resource_version): .*?\r\n',
                                          b'', output))

    def test_mixed_flow_and_block_with_obsolete_group(self):
        path = put(self.src, package('test'))
        path.write_bytes(b'group: example.author\nid: test\nversion: 3.2.1\nresources:\n'
                         b'- {type: core.System, data: {id: original}, id: test.A} # end\n')
        self.write()
        output = (self.dst / 'test/package.yaml').read_bytes()
        self.assertIn(b'# group: "example.author"', output)
        self.assertTrue(output.endswith(b'id: test.A} # end\n'))
        data = yaml.safe_load(output)
        self.assertNotIn('group', data)
        self.assertEqual(data['resources'][0]['data'], {'id': 'original'})

    def test_explicit_dependencies_and_existing_identities_are_not_recomputed(self):
        base = package('base')
        base.update(format=tool.FORMAT, package_id=str(uuid4()))
        base['resources'][0].update(resource_id=str(uuid4()), resource_version='4.0.0')
        dep = put(self.root / 'deps', base)
        put(self.src, package('story', base='2.3.4'))
        put(self.src, package('extra', story='2.3.4'))
        self.write(dependencies=dep.parent)
        self.assertFalse((self.dst / 'base').exists())
        story = json.loads((self.dst / 'story/package.yaml').read_bytes())
        extra = json.loads((self.dst / 'extra/package.yaml').read_bytes())
        self.assertEqual(story['requires'], {'base': '2.3.4'})
        self.assertEqual(story['dependency_ids'], {'base': base['package_id']})
        self.assertEqual(extra['dependency_ids'], {'story': story['package_id']})
        self.assertEqual(story['resources'][0]['resource_version'], '1.0.0')
        self.assertEqual(story['version'], '2.3.4')
        put(self.dst, base)
        base.update(id='renamed', version='3.0.0')
        base['resources'][0]['id'] = 'renamed.NewName'
        renamed = put(self.root / 'renamed-root', base)
        for root in (self.dst, renamed.parent.parent):
            copy = self.root / (root.name + '-copy')
            tool.migrate(root, copy, write=True)
            for path in root.glob('*/package.yaml'):
                self.assertEqual((copy / path.relative_to(root)).read_bytes(), path.read_bytes())

    def test_bad_dependencies_abort_before_writing(self):
        put(self.src, package('story', base='2.3.4'))
        for base in (None, dict(package('base'), version='2.3.5'), package('base', story='2.3.4')):
            with self.subTest(base=base):
                if base:
                    put(self.src, base)
                with self.assertRaises(ValueError):
                    self.write()
                self.assertFalse(self.dst.exists())

    def test_identity_and_binding_conflicts(self):
        put(self.src, package('base'))
        put(self.src, package('story', base='2.3.4'))
        self.write()
        base = json.loads((self.dst / 'base/package.yaml').read_bytes())
        story = json.loads((self.dst / 'story/package.yaml').read_bytes())
        for change in ({'package_id': base['package_id']}, {'dependency_ids': {}},
                       {'dependency_ids': {'base': str(uuid4())}}, {'package_id': str(uuid4()).upper()},
                       {'resources': [dict(story['resources'][0], resource_id=base['resources'][0]['resource_id'])]}):
            with self.subTest(change=change):
                put(self.dst, story | change)
                with self.assertRaises(ValueError):
                    tool.migrate(self.dst)

    def test_invalid_legacy_data_is_not_repaired(self):
        path = put(self.src, package('demo'))
        valid = path.read_bytes()
        for bad in (b'id: demo\nid: demo\nversion: 1.0.0\nresources: []',
                    b'id: demo\nversion: 1.0.0\nresources: &a [*a]',
                    valid.replace(b'2.3.4', b'^2.3.4'), valid.replace(b'demo.Note', b'other.Note'),
                    valid.replace(b'"type":', b'"resource_id": "broken", "type":'),
                    json.dumps(package('demo') | {'format': 'other'}).encode(),
                    json.dumps(package('demo') | {'package_id': str(uuid4())}).encode()):
            with self.subTest(bad=bad):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    self.write()
                self.assertFalse(self.dst.exists())

    def test_no_overwrite_or_nested_destination(self):
        path = put(self.src, package('demo'))
        original = path.read_bytes()
        for target in (self.src, self.src / 'out', self.src / 'demo', path):
            with self.assertRaises(ValueError):
                tool.migrate(self.src, target, namespace=self.namespace, write=True)
        with self.assertRaises(ValueError):
            tool.migrate(self.src, self.dst, write=True)
        with self.assertRaises(ValueError):
            tool.migrate(self.src, self.dst, namespace=tool.BUILTIN_NAMESPACE, write=True)
        self.write()
        with self.assertRaises(ValueError):
            self.write()
        self.assertEqual(path.read_bytes(), original)

    def test_linked_sources_and_targets_are_rejected(self):
        path = put(self.src, package('demo'))
        alias = self.root / 'alias'
        alias.symlink_to(self.src, target_is_directory=True)
        with self.assertRaises(ValueError):
            tool.migrate(alias / 'demo')
        with self.assertRaises(ValueError):
            tool.migrate(self.src, alias / 'out', namespace=self.namespace, write=True)
        self.dst.symlink_to(self.root / 'missing')
        with self.assertRaises(ValueError):
            self.write()
        self.dst.unlink()
        outside = path.rename(self.root / 'outside')
        for link in (path.symlink_to, path.hardlink_to):
            link(outside)
            with self.assertRaises(ValueError):
                self.write()
            path.unlink()
        self.assertFalse(self.dst.exists())

    def test_builtin_manifests_are_closed_v2_and_copy_verbatim(self):
        tool.migrate(tool.CONTENT, self.dst, write=True)
        for path in tool.CONTENT.glob('*/package.yaml'):
            self.assertEqual(path.read_bytes(), (self.dst / path.relative_to(tool.CONTENT)).read_bytes())
            data = yaml.safe_load(path.read_bytes())
            self.assertEqual(data['format'], 'meanwhile.package/2')
            self.assertEqual(str(UUID(data['package_id'])), data['package_id'])
            self.assertEqual(bool(data.get('requires')), 'dependency_ids' in data)


if __name__ == '__main__':
    unittest.main()
