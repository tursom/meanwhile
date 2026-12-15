"""Run with engine/.venv/bin/python -B -m unittest tools.test_compile_building."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from . import compile_building as tool
else:
    import compile_building as tool

import resource_catalog


EXAMPLE = '''
preset: reality.Basic
places:
  kitchen: {name: 普通的现代家庭厨房, completion: commonsense}
  living_room: {name: 客厅, completion: listed, catalog: [lamp]}
passages:
  kitchen_living: {a: kitchen, b: living_room, door: open}
'''


class CompileBuilding(unittest.TestCase):
    def test_document_example(self):
        result = tool.preview(EXAMPLE)
        manifest, b = result['manifest'], result['building']
        self.assertEqual(b['policies'], dict(kitchen='commonsense', living_room='listed'))
        self.assertEqual(b['catalog']['living_room'], ['lamp'])
        self.assertFalse(b['sources'])
        catalog = resource_catalog.load(['home'], overrides={'home': manifest})
        for name, version in manifest['requires'].items():
            self.assertEqual(version, catalog['packages'][name]['version'])
            self.assertEqual(manifest['dependency_ids'][name], catalog['packages'][name]['package_id'])
        layout = catalog['resources']['home.Map']['data']
        self.assertEqual(layout['scenes']['kitchen'], {'name': '普通的现代家庭厨房'})
        self.assertEqual(layout['passages'], {'kitchen_living': dict(a='kitchen', b='living_room', door='open')})

    def test_no_inference_from_names(self):
        source = 'preset: reality.Basic\nplaces: {hall: {name: 直通客厅的走廊}, room: {name: 客厅有灯}}'
        result = tool.preview(source)
        layout = next(r['data'] for r in result['manifest']['resources'] if r['type'] == 'narrative.Map')
        self.assertEqual(layout['passages'], {})
        self.assertEqual(result['building']['policies'], dict(hall='forbidden', room='forbidden'))
        self.assertEqual(result['building']['catalog'], dict(hall=[], room=[]))

    def test_example_is_reproducible(self):
        folder = resource_catalog.ROOT / 'kitchen'
        actual = tool.preview((folder / 'story.yaml').read_text(encoding='utf-8'))['manifest']
        expected = resource_catalog.parse_manifest((folder / 'package.yaml').read_text(encoding='utf-8'))
        self.assertEqual(actual, expected)

    def test_fail_closed(self):
        for source in [EXAMPLE + 'places: {}', EXAMPLE + 'execute: true', EXAMPLE + 'start: !!str kitchen',
                       EXAMPLE.replace('客厅', '&x 客厅') + 'name: *x', EXAMPLE.replace('reality.Basic', 'reality.Types'),
                       EXAMPLE.replace('listed', 'forbidden'), EXAMPLE.replace('lamp', 'lamp, lamp'),
                       EXAMPLE.replace('lamp', 'unknown'), EXAMPLE.replace('open', 'broken'),
                       EXAMPLE.replace('b: living_room', 'b: missing'),
                       EXAMPLE + '  back: {a: living_room, b: kitchen, door: open}',
                       EXAMPLE + 'items: {thing: {name: 物品, carried: true, scene: kitchen}}']:
            with self.subTest(source=source), self.assertRaises(ValueError):
                tool.preview(source)

    def test_cli_only_writes_valid_new_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'home.yaml'
            target = Path(tmp) / 'home' / 'package.yaml'

            def run(*args):
                return subprocess.run([sys.executable, '-B', tool.__file__, source, *args],
                                      capture_output=True, text=True, cwd=tmp)

            source.write_text(EXAMPLE.replace('lamp', 'unknown'), encoding='utf-8')
            self.assertNotEqual(run('-o', target).returncode, 0)
            self.assertFalse(target.parent.exists())
            source.write_text(EXAMPLE, encoding='utf-8')
            preview = run('--preview')
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertIn('building:', preview.stdout)
            self.assertFalse(target.parent.exists())
            result = run('-o', target)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = target.read_text(encoding='utf-8')
            self.assertEqual(resource_catalog.parse_manifest(text)['id'], 'home')
            self.assertNotEqual(run('-o', target).returncode, 0)
            self.assertEqual(text, target.read_text(encoding='utf-8'))
