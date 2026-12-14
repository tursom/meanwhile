"""CAS contract and I/O bounds, exclusively on private in-memory databases."""

import json
import random
import sqlite3
import unittest
from unittest.mock import patch

if __package__:
    from . import cas
else:
    import cas


class CasTest(unittest.TestCase):
    def database(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        cas.schema(db)
        return db

    def setUp(self):
        self.db = self.database()
        self.store = cas.Store(self.db)

    def test_transactions_and_empty_root(self):
        db = self.db
        db.execute('BEGIN')
        db.execute('CREATE TABLE unrelated (n INTEGER)')
        cas.schema(db)
        self.assertIsNone(self.store.get('', ''))
        self.assertEqual(list(self.store.items('')), [])
        self.assertEqual(self.store.update('', {'x': None}), '')
        self.assertEqual(self.store.reads, 0)
        root = self.store.update('', {'': False})
        self.assertRegex(root, '^[0-9a-f]{64}$')
        self.assertIs(self.store.get(root, ''), False)
        self.assertEqual(self.store.update(root, {'': None}), '')
        db.rollback()
        self.assertEqual(db.execute('SELECT name FROM sqlite_master').fetchall(), [('cas_objects',)])
        with self.assertRaisesRegex(ValueError, 'Missing'):
            cas.Store(db).get(root, '')

    def test_exact_json_and_independent_results(self):
        obj = {'z': [None, {'last': True, 'first': 1}], 'a': -0.0}
        expected = json.dumps(obj)
        root = self.store.update('', {'k': obj, 'other': obj})
        obj['z'].clear()
        self.store.get(root, 'k')['z'][1].clear()
        next(self.store.items(root))[1].clear()
        reads = self.store.reads
        self.assertEqual(json.dumps(self.store.get(root, 'k')), expected)
        self.assertEqual(self.store.reads, reads)
        self.assertEqual(json.dumps(self.store.get(root, 'other')), expected)
        reordered = json.loads(expected)
        reordered['z'][1] = {'first': 1, 'last': True}
        self.assertNotEqual(self.store.update(root, {'k': reordered}), root)
        for value in [False, 0, 0.0, '', [], {}, {'z': None}]:
            changed = self.store.update(root, {'k': value})
            self.assertEqual(json.dumps(self.store.get(changed, 'k')), json.dumps(value))
        with self.assertRaises(ValueError):
            self.store.update(root, {'x': [float('nan')]})

    def test_unicode_prefix_in_both_directions(self):
        keys = ['', '\0', 'a', 'a\0', 'a\n', 'a\U0010ffff', 'a\U0010ffffb', 'b',
                '雪', '雪/1', '雪/2', '雪人', '\U0010ffff', '\U0010ffff\U0010ffff']
        data = {k: i for i, k in enumerate(reversed(keys))}
        root = self.store.update('', data)
        for prefix in [*keys, '雪/', 'missing', 'a\0x']:
            for reverse in [True, False]:
                expected = [(k, data[k]) for k in sorted(keys, reverse=reverse) if k.startswith(prefix)]
                self.assertEqual(list(self.store.items(root, prefix, reverse)), expected)

    def test_random_versions_match_fresh_builds(self):
        rng = random.Random(251)
        versions = [('', {})]
        for i in range(100):
            parent, before = rng.choice(versions) if i % 5 == 0 else versions[-1]
            edits = {str(rng.randrange(125)): rng.choice([None, None, i, [i]])
                     for _ in range(rng.randrange(1, 50))}
            after = {k: v for k, v in (before | edits).items() if v is not None}
            root = self.store.update(parent, edits)
            self.assertEqual(root, self.store.update('', dict(reversed(after.items()))))
            versions.append((root, after))
        for root, data in versions:
            self.assertEqual(list(self.store.items(root)), sorted(data.items()))

    def test_bulk_writes_share_structure_and_skip_noops(self):
        data = {f'key{i:05}': i for i in range(10000)}
        root = self.store.update('', data)
        self.assertEqual(self.store.reads, 0)
        self.assertEqual(self.db.total_changes, 2 * len(data))
        self.assertEqual(self.store.update(root, {}), root)
        self.assertEqual(self.store.update(root, {'key00001': 1, 'missing': None}), root)
        self.assertEqual(self.db.total_changes, 2 * len(data))
        reader = cas.Store(self.db)
        changed = reader.update(root, {'key05000': -1})
        self.assertLess(reader.reads, 100)
        self.assertLess(self.db.total_changes - 2 * len(data), 60)
        self.assertEqual(reader.get(root, 'key05000'), 5000)
        self.assertEqual(reader.get(changed, 'key05000'), -1)
        edits = {f'key{i:05}': -i for i in range(2000, 5000)}
        reader = cas.Store(self.db)
        prior = self.db.total_changes
        new = reader.update(root, edits)
        self.assertLess(reader.reads, len(edits) + 100)
        self.assertLess(self.db.total_changes - prior, 2 * len(edits) + 100)
        self.assertEqual(new, reader.update('', data | edits))

    def test_mixed_batch_writes_no_intermediate_nodes(self):
        root = self.store.update('', {str(i): i for i in range(0, 2000, 2)})
        edits = {str(i): None if i % 4 == 0 else -i for i in range(200, 1800)}
        child = self.store.update(root, edits)
        dest = self.database()
        self.store.copy_to(root, dest)
        self.store.copy_to(child, dest)
        # The destination contains precisely the union reachable from both versions.
        self.assertEqual(dest.total_changes, self.db.total_changes)

    def test_prefix_is_lazy_and_only_reads_matching_values(self):
        root = self.store.update('', {f'k{i:04}': i for i in range(5000)})
        # Damage every value outside the prefix. Even the first matching row
        # must be available without reading the other end of the range.
        self.db.execute('UPDATE cas_objects SET data=? WHERE length(data)<10 AND data!=?',
                        (b'null', b'2999'))
        reader = cas.Store(self.db)
        rows = reader.items(root, 'k2', reverse=True)
        self.assertEqual(reader.reads, 0)
        self.assertEqual(next(rows), ('k2999', 2999))
        self.assertLess(reader.reads, 60)
        self.assertIsNone(reader.get(root, 'k2999a'))
        self.assertEqual(list(reader.items(root, 'k2999')), [('k2999', 2999)])
        self.assertEqual(list(reader.items(root, 'k2999a')), [])
        self.assertLess(reader.reads, 100)
        with self.assertRaisesRegex(ValueError, 'hash'):
            next(rows)
        changed = reader.update(root, {'k1000': 'fixed'})
        self.assertEqual(reader.get(changed, 'k1000'), 'fixed')

    def test_copy_only_reachable_incremental_and_rollback(self):
        dest = self.database()
        data = {str(i): i // 2 for i in range(1000)}
        root = self.store.update('', data)
        self.store.update(root, {'unrelated': 11111})
        child = self.store.update(root, {'50': None, '51': 22222})
        self.store.copy_to('', dest)
        self.store.copy_to(root, dest)
        self.assertEqual(dest.total_changes, 1500)
        self.assertEqual(dict(cas.Store(dest).items(root)), data)
        reads = self.store.reads
        self.store.copy_to(root, dest)
        self.assertEqual(self.store.reads, reads)
        self.store.copy_to(child, dest)
        self.assertLess(self.store.reads - reads, 60)
        del data['50']
        data['51'] = 22222
        self.assertEqual(dict(cas.Store(dest).items(child)), data)
        dest.rollback()
        self.assertEqual(dest.execute('SELECT count(*) FROM cas_objects').fetchone()[0], 0)

    def test_hashes_compression_and_bounded_cache(self):
        text = '大对象' * 10000
        root = self.store.update('', {'a': text, 'b': text})
        self.assertEqual(self.db.total_changes, 3)
        self.assertLess(self.db.execute('SELECT length(data) FROM cas_objects WHERE codec=1').fetchone()[0], 1024)
        with patch.object(cas, '_CACHE_BYTES', 2048):
            self.assertEqual(self.store.get(root, 'a'), text)
            reads = self.store.reads
            self.assertEqual(self.store.get(root, 'a'), text)
            self.assertEqual(self.store.reads, reads + 1)
        dest = self.database()
        self.store.copy_to(root, dest)
        self.assertEqual(cas.Store(dest).get(root, 'b'), text)
        self.db.execute('UPDATE cas_objects SET data=substr(data,1,length(data)-1) WHERE codec=1')
        with self.assertRaises(ValueError):
            cas.Store(self.db).get(root, 'b')
        with self.assertRaises(ValueError):
            self.store.copy_to(root, self.database())
        self.db.execute('UPDATE cas_objects SET data=zeroblob(100) WHERE digest=?', (bytes.fromhex(root),))
        with self.assertRaisesRegex(ValueError, 'hash'):
            cas.Store(self.db).get(root, 'a')


if __name__ == '__main__':
    unittest.main()
