"""Exercise the actual OS locking primitives in an isolated folder."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import archive
import local_files
import resource_catalog
import story


class LocalStorageTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='中文 path ')))

    def test_cross_process_exclusion_and_release(self):
        script = '''
from pathlib import Path
import local_files, sys
with local_files.directory(Path(sys.argv[1])) as folder:
    print('ready', flush=True)
    with local_files.locked(folder):
        print('acquired', flush=True)
'''
        with local_files.directory(self.root) as folder:
            with local_files.locked(folder):
                proc = subprocess.Popen([sys.executable, '-B', '-c', script, self.root],
                                        cwd=Path(__file__).parent, stdout=subprocess.PIPE, text=True)
                self.addCleanup(proc.stdout.close)
                self.addCleanup(proc.wait, timeout=5)
                self.addCleanup(proc.kill)
                self.assertEqual(proc.stdout.readline(), 'ready\n')
                with self.assertRaises(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.25)
            self.assertEqual(proc.wait(timeout=10), 0)
            self.assertEqual(proc.stdout.read(), 'acquired\n')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_writable_temp_and_replace_inside_unicode_directory(self):
        with local_files.directory(self.root) as folder:
            for text in ('第一版', '第二版'):
                fd = local_files.open_file(folder, 'stage', os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(text.encode())
                local_files.replace(folder, 'stage', '正文')
                with os.fdopen(local_files.open_file(folder, '正文', os.O_RDONLY), 'rb') as stream:
                    self.assertEqual(stream.read(), text.encode())

    def test_powershell_json(self):
        path = self.root / '草稿 1.json'
        path.write_bytes('{"name":"小林"}\r\n'.encode('utf-8-sig'))
        self.assertEqual(story.read_creation_json(path, '答案'), {'name': '小林'})
        self.assertEqual(story.read_draft(path), {'name': '小林'})
        path.write_bytes('{"name":"a","name":"b"}'.encode('utf-8-sig'))
        with self.assertRaisesRegex(ValueError, '重复字段'):
            story.read_creation_json(path, '答案')

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_windows_devices_and_case_alias(self):
        with patch.object(story, 'SLOTS', self.root):
            for name in ('CON', 'prn', 'NUL', 'com1', 'LPT2'):
                with self.assertRaises(ValueError):
                    story.slot(name)
            story.slot('Example').touch()
            if story.slot('example').exists():
                with self.assertRaises(ValueError):
                    archive.stored(story.slot('example'))

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_windows_junction_is_not_a_package_or_save_directory(self):
        outside = self.root / 'outside'
        outside.mkdir()
        link = self.root / 'alias'
        subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', link, outside], check=True, capture_output=True)
        with self.assertRaises(ValueError):
            resource_catalog.load(root=self.root)
        with self.assertRaises((OSError, ValueError)), archive.locked(link):
            self.fail('junction accepted')
