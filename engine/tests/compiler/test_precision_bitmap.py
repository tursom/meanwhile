"""D17: shadow a fixed native receipt family. Never write a story through the shadow."""

from contextlib import closing
from dataclasses import dataclass, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from meanwhile_native import ConflictError
from native_db import NativeDB, temporary
from test_recall_pages import turn
import timeline

from .test_precision_provenance import Origin, append, proof_keys, start
from .test_precision_storage import CONTRIBUTIONS, INGRESS, ROOT, ROWS, families, frozen


@dataclass(frozen=True)
class Bitmap:
    width: int = 256
    generation: int = 1
    version: int = 1

    def __post_init__(self):
        if (type(self.width) is not int or self.width not in (64, 256, 1024)
                or any(type(n) is not int or n < 1 for n in (self.generation, self.version))):
            raise ValueError('invalid bitmap binding')

    def location(self, seq):
        if type(seq) is not int or not 0 <= seq < 2**64:
            raise ValueError('invalid receipt')
        page, offset = divmod(seq, self.width)
        # Codec 1 fixes the other fields: self-target, observations, observed, ingest.
        key = (f'@scope/actors/anna/{self.generation}/bitmap/1/local_observation/'
               f'{self.version}/{self.width}/{page:020}')
        return key, 1 << offset

    def bits(self, pages, key):
        if key not in pages:
            return 0
        raw = pages[key]
        if (type(raw) is not str or len(raw) != self.width // 4
                or any(c not in '0123456789abcdef' for c in raw) or not int(raw, 16)):
            raise ValueError('invalid receipt page')
        return int(raw, 16)

    def contains(self, pages, seq):
        key, mask = self.location(seq)
        return bool(self.bits(pages, key) & mask)

    def stage(self, pages, seqs):
        # One write per touched page, even when several receipts share it.
        changes = {}
        for seq in seqs:
            key, mask = self.location(seq)
            bits = changes[key] if key in changes else self.bits(pages, key)
            if bits & mask:
                raise ValueError('receipt collision')
            changes[key] = bits | mask
        return {k: f'{v:0{self.width // 4}x}' for k, v in changes.items()}


def convert(ledger, end, codec):
    """Reject malformed existing keys/values, do not infer missing receipts from next."""
    if codec.generation != 1 or codec.version != 1 or type(end) is not int or end < 0:
        raise ValueError('wrong source binding')
    for key, seq in ledger.items():
        if type(seq) is not int or not 0 <= seq < end or key != proof_keys(ROOT, Origin('', 0, 0, seq))[1]:
            raise ValueError('inconsistent receipt')
    return codec.stage({}, ledger.values())


def decision(private, item, proposed, *, shadow=None):
    """Shadow the membership check only; origin and immutable evidence remain independent."""
    if (item.who != 'anna' or item.generation != 1 or type(item.generation) is not int
            or type(item.seq) is not int):
        return 'unknown origin'
    source, ledger = proof_keys(ROOT, item)
    seq = private.get(source)
    end = private[ROOT + 'observations/next']
    if type(seq) is not int or not 0 <= seq < end or seq != item.seq:
        return 'unknown origin'
    if shadow is None:
        present = type(private.get(ledger)) is int and private[ledger] == seq
    else:
        codec, pages = shadow
        if codec.generation != item.generation or codec.version != 1:
            raise ValueError('wrong source binding')
        present = codec.contains(pages, seq)
    row = private.get(ROWS + f'{seq:020}')
    if not present or not row:
        return 'broken reference'

    def encode(record):
        return json.dumps(frozen(record), sort_keys=True, ensure_ascii=False, allow_nan=False)

    return 'replay' if encode(row) == encode(proposed) else 'conflict'


def new_store(db):
    db._call('start', save_id='trial', state={'step': 0}, private={})


def write_delta(db, changes, branch='main'):
    # Generic copy-on-write container with no story manifest, not a story candidate.
    info = db.info()
    edits = [dict(op='set_private', path=[k], value=v) for k, v in changes.items()]
    result = db._call('commit', turn=dict(branch=branch, expected=info['branches'][branch],
                                          request_id=f"batch{info['next']}", edits=edits, result={}))
    return result['result']['node']


def read(db, node):
    return db._call('read', node=node, section='private')


def replay_size(batches, codec, mixed):
    """Same node count, step, receipts, source order and optional evidence across layouts."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'shadow.sqlite'
        current = {}
        expected = {}
        with closing(NativeDB(path, 'rwc')) as db:
            new_store(db)
            for step, (legacy, evidence) in enumerate(batches, 1):
                if codec is None:
                    delta = legacy
                elif codec == 'empty':
                    delta = {}
                else:
                    delta = codec.stage(current, legacy.values())
                current.update(delta)
                changes = delta | evidence if mixed else delta
                expected.update(changes)
                head = write_delta(db, changes)
                assert head == step
                actual = db._call('private_batch', node=head, keys=list(changes)) if changes else {}
                assert actual == changes
        with closing(NativeDB(path, 'ro')) as db:
            assert read(db, head) == expected
        logical = len(json.dumps(current, ensure_ascii=False, separators=(',', ':')).encode())
        return dict(keys=len(current), logical=logical, file=path.stat().st_size)


def measure_bitmap():
    """Extract one actual actor stream, then project only the three D16 families."""
    batches = []
    with closing(temporary()) as db:
        with patch('native_story.uuid.uuid4', return_value=UUID('05e554fd-c657-4c07-8497-269880951bd4')):
            save = start(db)
        for offset in range(0, 10000, 32):
            count = min(32, 10000 - offset)
            head = append(db, count)
            keys = []
            for ordinal in range(count):
                seq = offset + ordinal
                keys.extend(proof_keys(ROOT, Origin(save, head, ordinal, seq)))
                keys.append(ROWS + f'{seq:020}')
            data = db._call('private_batch', node=head, keys=keys)
            assert len(data) == count * 3
            legacy, evidence = {}, {}
            for i in range(count):
                source, key, path = keys[i * 3:i * 3 + 3]
                assert data[source] == data[key] == data[path]['seq'] == offset + i
                legacy[key] = data[key]
                evidence[source], evidence[path] = data[source], data[path]
            batches.append((legacy, evidence))
        expected = families(read(db, head))
        assert expected[CONTRIBUTIONS] == {k: v for legacy, _ in batches for k, v in legacy.items()}
        assert expected[INGRESS] | expected[ROWS] == {k: v for _, records in batches for k, v in records.items()}
    for codec in ('empty', None, Bitmap(64), Bitmap(256), Bitmap(1024)):
        if isinstance(codec, Bitmap):
            pages = convert(expected[CONTRIBUTIONS], 10000, codec)
            assert all(codec.contains(pages, seq) for seq in range(10000))
            assert not codec.contains(pages, 10000)
        print(codec, replay_size(batches, codec, False), replay_size(batches, codec, True), flush=True)


class BitmapTest(unittest.TestCase):
    def test_boundaries_holes_and_incompatible_groups(self):
        for width in (64, 256, 1024):
            codec = Bitmap(width)
            selected = [0, width - 1, width, width * 2 + 1, 2**64 - 1]
            pages = codec.stage({}, selected)
            self.assertEqual(len(pages), 4)
            for seq in range(width * 3):
                self.assertEqual(codec.contains(pages, seq), seq in selected)
            self.assertTrue(codec.contains(pages, selected[-1]))
            for other in (replace(codec, version=2), replace(codec, generation=2)):
                self.assertFalse(other.contains(pages, 0))
            before = pages.copy()
            for seqs in ([1, 0], [1, 1], [1, True], [-1], [2**64]):
                with self.assertRaises(ValueError):
                    codec.stage(pages, seqs)
                self.assertEqual(pages, before)

    def test_malformed_pages_and_long_keys_fail_closed(self):
        codec = Bitmap(64)
        key, _ = codec.location(1)
        for raw in ('', '0' * 16, 'F' * 16, '1' * 17, '1' * 15, 1, None, 'z' * 16):
            with self.assertRaisesRegex(ValueError, 'invalid receipt page'):
                codec.contains({key: raw}, 1)
        _, long = proof_keys(ROOT, Origin('test', 1, 0, 0))
        for bad in ({long: False}, {long: 1}, {long: 2}, {long + 'x': 0}):
            with self.assertRaisesRegex(ValueError, 'inconsistent receipt'):
                convert(bad, 2, codec)
        with self.assertRaisesRegex(ValueError, 'wrong source'):
            convert({long: 0}, 1, replace(codec, version=2))

    def test_real_story_replay_conflict_and_missing_evidence(self):
        db = self.enterContext(closing(temporary()))
        save = start(db)
        first = append(db, 32)
        append(db, 32)
        append(db, 1)
        head = timeline.play(db, turn(graph=dict(recall={'anna': 'spoken_0'})))
        private = read(db, head)
        original = read(db, first)[ROWS + '0' * 20]
        item = Origin(save, first, 0, 0)
        source, ledger = proof_keys(ROOT, item)
        codec = Bitmap(64)

        def compare(expected, proposed=original):
            pages = convert(families(private)[CONTRIBUTIONS], 65, codec)
            self.assertEqual(decision(private, item, proposed), expected)
            self.assertEqual(decision(private, item, proposed, shadow=(codec, pages)), expected)

        compare('replay')
        compare('conflict', dict(original, minute=False))
        for field in ('summary', 'role', 'precision', 'minute', 'subject', 'source', 'cues'):
            compare('conflict', dict(original, **{field: 'changed'}))
        for key, reason in ((source, 'unknown origin'), (ledger, 'broken reference'),
                            (ROWS + '0' * 20, 'broken reference')):
            old = private.pop(key)
            compare(reason)
            private[key] = old

    def test_every_increment_matches_long_keys_including_page_crossings(self):
        db = self.enterContext(closing(temporary()))
        start(db)
        codec = Bitmap(64)
        pages = {}
        end = 0
        for size in (1, 30, 32, 3, 32, 31):
            head = append(db, size)
            legacy = families(read(db, head))[CONTRIBUTIONS]
            pages.update(codec.stage(pages, range(end, end + size)))
            end += size
            self.assertEqual(pages, convert(legacy, end, codec))
            self.assertFalse(codec.contains(pages, end))
            self.assertTrue(all(codec.contains(pages, seq) for seq in range(end)))

    def test_same_bit_in_two_story_branches_cannot_authenticate_origin(self):
        db = self.enterContext(closing(temporary()))
        save = start(db)
        db.fork('side', 0)
        item = Origin(save, append(db, 1), 0, 0)
        side = append(db, 1, 'side')
        db.undo('main', db.info()['branches']['main'])
        replacement = append(db, 1)
        codec = Bitmap()
        for node in (item.node, side, replacement):
            private = read(db, node)
            pages = convert(families(private)[CONTRIBUTIONS], 1, codec)
            self.assertTrue(codec.contains(pages, 0))
            expected = 'replay' if node == item.node else 'unknown origin'
            row = private[ROWS + '0' * 20]
            self.assertEqual(decision(private, item, row), expected)
            self.assertEqual(decision(private, item, row, shadow=(codec, pages)), expected)

    def test_stale_page_must_be_recomputed_after_a_competing_write(self):
        db = self.enterContext(closing(temporary()))
        new_store(db)
        codec = Bitmap()
        base = codec.stage({}, [0])
        write_delta(db, base)
        pos = db.info()['branches']['main']
        stale = codec.stage(base, [2])
        winner = write_delta(db, codec.stage(base, [1]))
        edits = [dict(op='set_private', path=[k], value=v) for k, v in stale.items()]
        with self.assertRaises(ConflictError):
            db._call('commit', turn=dict(branch='main', expected=pos, request_id='stale', edits=edits))
        self.assertIsNone(db.receipt('stale'))
        current = read(db, winner)
        self.assertEqual(current, codec.stage({}, [0, 1]))
        head = write_delta(db, codec.stage(current, [2]))
        self.assertEqual(read(db, head), codec.stage({}, [0, 1, 2]))

    def test_page_updates_are_branch_local_after_reopen_and_undo(self):
        codec = Bitmap()
        path = Path(self.enterContext(TemporaryDirectory())) / 'pages.sqlite'
        with closing(NativeDB(path, 'rwc')) as db:
            new_store(db)
            common = codec.stage({}, [0, 2])
            parent = write_delta(db, common)
            db.fork('side', parent)
            main = write_delta(db, codec.stage(common, [1]))
            side = write_delta(db, codec.stage(common, [3]), 'side')
            db.undo('main', db.info()['branches']['main'])
        with closing(NativeDB(path, 'rw')) as db:
            self.assertEqual(db.info()['branches']['main']['head'], parent)
            for node, present in ((parent, {0, 2}), (main, {0, 1, 2}), (side, {0, 2, 3})):
                pages = read(db, node)
                self.assertEqual({i for i in range(4) if codec.contains(pages, i)}, present)
