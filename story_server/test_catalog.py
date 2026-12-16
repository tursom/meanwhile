"""Check the host's native commands on an isolated, multi-branch save."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import meanwhile_native

from .service import Gameplay, SQLiteRepository, bridge, story
from .test_http import ScopedUser, TURN


class CatalogTest(ScopedUser, unittest.TestCase):
    def test_context_commit_and_ref_operations_do_not_request_full_info(self):
        self.fresh_user()
        bridge.create_new_save('trial', 'herbalist', seed=1, switch_to=False)
        game = Gameplay(SQLiteRepository())
        tree = story.tree
        native = story.NativeDB._call
        split = getattr(meanwhile_native, 'SPLIT_REFS', False)
        writes = []

        def checked(db, op, **fields):
            self.assertNotEqual(op, 'info')
            if op in ('fork', 'tag', 'checkout', 'move_head', 'undo', 'preference'):
                writes.append(op)
                self.assertIs(fields.get('compact'), True)
                if not split:
                    del fields['compact']
            if op == 'catalog' and not split:
                # Emulate only the wire reply on pre-split builds.
                full = native(db, 'info')
                branch = fields['branch'] if fields['branch'] is not None else full['active']
                return dict(full, branch_count=len(full['branches']), tag_count=len(full['tags']),
                            branches={k: v for k, v in full['branches'].items() if k == branch},
                            tags={k: v for k, v in full['tags'].items() if k == fields['tag']})
            return native(db, op, **fields)

        with patch.object(meanwhile_native, 'SPLIT_REFS', True, create=True), \
                patch.object(story.NativeDB, '_call', checked):
            path = story.slot('trial')
            with story.database(path, 'rw') as db, db:
                db.begin(write=True)
                tree.init_narration_length(db, 'medium')
                tree.mark(db, 'root', 0, branch=False)
                tree.mark(db, 'side', 0, branch=True)
                version = db.version('main')
                self.assertEqual(tree.context_scope(db, None, 0)[0:2], ('side', 'local'))
            self.assertEqual(bridge.list_saves()['saves'][0]['branch_count'], 2)
            ctx = game.context('trial', 'main', '', False)
            args = ('trial', 'main', ctx['version'], TURN, 'turn-1', None)
            result, replayed = game.commit(*args)
            self.assertFalse(replayed)
            self.assertEqual(game.commit(*args), (result, True))
            self.assertEqual(game.context('trial', 'main', '', False)['version'], result['version'])
            with story.database(path, 'rw') as db, db:
                db.begin(write=True)
                self.assertNotEqual(db.version('main'), version)
                self.assertEqual(tree.active(db)[:2], ('side', 0))
                with patch.object(db, 'catalog', wraps=db.catalog) as select:
                    self.assertEqual(tree.resolve(db, SimpleNamespace(tag='root'), branch='main'), 0)
                    select.assert_called_once_with('main', tag='root')
                with self.assertRaises(FileNotFoundError):
                    tree.resolve(db, SimpleNamespace(tag='root'), branch='missing')
                tree.move(db, 0, branch='main')
            self.assertEqual(writes, ['preference', 'tag', 'fork', 'checkout', 'move_head'])
