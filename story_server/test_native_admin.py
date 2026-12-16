"""Exercise native admin entry points on temporary slots without starting HTTP."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from story_server import maintenance, save_export
from story_server.service import bridge, story


class NativeAdminTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(story, SLOTS=root, ACTIVE=root / 'CURRENT'))
        bridge.create_new_save('来源', 'old-town', start='春节', seed=1)

    def test_export_origin_survives_archive_but_not_copy(self):
        target = ('来源', 0, 'anna')
        with bridge.slots_lock():
            origin, _, _ = save_export._read(target)
            bridge.archive.pack(story.slot('来源'))
            self.assertEqual(save_export._read(target)[0], origin)
        bridge.copy_save('来源', '副本', 0)
        with bridge.slots_lock():
            copy_origin, _, _ = save_export._read(('副本', 0, 'anna'))
        self.assertEqual(copy_origin[1], origin[1])
        self.assertNotEqual(copy_origin[0], origin[0])
        self.assertFalse(story.slot('来源').exists())

    def test_maintenance_targets_inactive_branch_and_rolls_back_stale_visit(self):
        bridge.create_new_save('目标', 'herbalist', seed=2)
        bridge.fork_branch('目标', 'side')
        path = story.slot('目标')
        with bridge.slots_lock(), story.database(path) as db:
            version = story.version(path, db, 0, story.tree.summary(db, 0), branch='main')
        body = maintenance.Maintenance(confirm=True, version=version)
        maintenance.pack('目标', 'main', body)
        source = maintenance.source('来源', None)
        visit = maintenance.Visit(**body.model_dump(), alias='guest', who='anna',
                                  **{k: v for k, v in source.items() if k.startswith('source')})
        cold = path.with_suffix('.sqlite.zst')
        before = cold.read_bytes()
        with self.assertRaises(story.VersionConflict):
            maintenance.visit('目标', 'main', visit.model_copy(update={'source_version': '0' * 16}))
        self.assertFalse(path.exists())
        self.assertEqual(cold.read_bytes(), before)
        result = maintenance.visit('目标', 'main', visit)
        self.assertIn('guest', bridge.get_save_node('目标', result['node'])['snapshot']['visitors'])
        depart = maintenance.Depart(confirm=True, version=result['version'], alias='guest')
        done = maintenance.depart('目标', 'main', depart)
        self.assertNotIn('guest', bridge.get_save_node('目标', done['node'])['snapshot']['visitors'])
        detail = bridge.get_save_detail('目标')
        self.assertEqual((detail['active_branch'], detail['head_node']), ('side', 0))
        self.assertEqual([(b['name'], b['step']) for b in detail['branches']], [('main', 2), ('side', 0)])
