"""Query recorded role generations on a temporary native timeline."""

import unittest

from native_db import temporary
import story
import timeline as tree


class GenerationQuery(unittest.TestCase):
    def test_reused_ref_matches_the_recorded_role_before_limit(self):
        db = temporary()
        self.addCleanup(db.close)
        tree.schema(db)
        tree.start(db, story.initial())
        turn = {'input': '测试', 'narration': '测试', 'minutes': 1}
        tree.play(db, dict(turn, definitions={'nodes': {
            'local.Clock': {'slots': {'dial': {'label': '表盘', 'accepts': ['local.Dial']}}},
            'local.Dial': {'role': 'part'},
        }}, graph={'nodes': {'clock': {'type': 'local.Clock'}}}))
        mount = {'id': 'mount', 'type': 'composition.Attach',
                 'roles': {'parent': 'node:clock', 'part': 'node:dial'},
                 'params': {'slot': 'dial', 'type': 'local.Dial'}}
        remove = {'id': 'remove', 'type': 'composition.Delete', 'roles': {'part': 'node:dial'},
                  'expected_generations': {'part': 1}}
        first = tree.play(db, dict(turn, actions=[mount]))
        deleted = tree.play(db, dict(turn, actions=[remove]))
        second = tree.play(db, dict(turn, actions=[mount]))
        parser = story.command_parser()

        def query(*filters, node=second, ref='node:dial'):
            args = parser.parse_args(['graph', 'outcomes', '--ref', ref, *filters])
            return story.inspect_outcomes(db, node, args)

        db.commit()
        before = db.info()
        db.begin()
        rows = query()
        self.assertEqual([(r['node'], r['generations']['part']) for r in rows],
                         [(second, 2), (deleted, 1), (first, 1)])
        self.assertEqual(query('--generation', '1', '--limit', '1'), rows[1:2])
        self.assertEqual(query('--generation', '1', '--id', 'mount'), rows[2:])
        self.assertEqual(query('--generation', '2', '--role', 'part'), rows[:1])
        self.assertEqual(query('--generation', '2', '--role', 'parent'), [])
        self.assertEqual(query('--generation', '2', ref='node:clock'), [])
        self.assertEqual(query('--generation', '1', node=deleted), rows[1:])
        self.assertEqual(query('--generation', '2', node=deleted), [])
        self.assertEqual(db.info(), before)
