"""D16: isolate storage costs and test what an occurrence node can reconstruct."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest
from unittest.mock import patch
from uuid import UUID

from native_db import NativeDB, temporary
from runtime.reducers import contribution_key
from test_recall_pages import turn
from test_recognition import say
import timeline

from .test_precision_provenance import Origin, append, proof_keys, start


ROOT = '@scope/actors/anna/1/'
ROWS = ROOT + 'observations/rows/'
CONTRIBUTIONS = ROOT + 'contributions/1/'
INGRESS = '@scope/ingress/anna/1/'
IMMUTABLE = ('subject', 'minute', 'role', 'summary', 'precision', 'source', 'cues')


def families(private):
    return {prefix: {k: v for k, v in private.items() if k.startswith(prefix)}
            for prefix in (INGRESS, CONTRIBUTIONS, ROWS)}


def rebuild(rows, end):
    """Expected v1 index for a complete, trusted, native speech stream only."""
    if type(end) is not int or len(rows) != end:
        raise ValueError('invalid observation stream length')
    result = {}
    ref = dict(id='anna', gen=1)
    for key, row in rows.items():
        seq = row['seq']
        if (type(seq) is not int or not 0 <= seq < len(rows) or key != ROWS + f'{seq:020}'
                or row['subject'] != ref['id']):
            raise ValueError('invalid observation stream')
        identity = dict(scope=ref, target=ref, slot='observations', source=dict(receipt=f'local{seq}'),
                        event='observed', rule=dict(id='local_observation', version=1), site='ingest')
        result[CONTRIBUTIONS + contribution_key(identity)] = seq
    return result


def frozen(row):
    return {k: row.get(k) for k in IMMUTABLE}


def audit(db, branch, item):
    """Trusted, unbounded history experiment, never a character-facing lookup."""
    info = db.info()
    head = info['branches'][branch]['head']
    if (item.save_id != info['save_id'] or item.who != 'anna' or item.generation != 1
            or any(type(i) is not int for i in (item.generation, item.seq, item.ordinal, item.node))
            or not 0 <= item.ordinal < 32 or not 0 < item.node <= head
            or db.read(head, 'generations', 'character:anna') != 1):
        raise ValueError('foreign occurrence')
    for depth, (node, _) in enumerate(timeline.ancestors(db, head), 1):
        if node <= item.node:
            break
    if node != item.node:
        raise ValueError('not an ancestor')
    origin, ledger = proof_keys(ROOT, item)
    counter = ROOT + 'observations/next'
    keys = [counter, origin, ledger]
    proof = db._call('private_batch', node=node, keys=keys)
    if (any(type(proof.get(k)) is not int for k in keys) or not 0 <= item.seq < proof[counter]
            or proof[origin] != item.seq or proof[ledger] != item.seq):
        raise ValueError('unproven occurrence')
    key = ROWS + f'{item.seq:020}'
    row = db._call('private_batch', node=node, keys=[key]).get(key)
    if not row or row['subject'] != item.who or row['seq'] != item.seq:
        raise ValueError('invalid account')
    return depth, frozen(row)


def isolated_size(private):
    # A fresh one-node SQLite container, without automatic directory generation.
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'sample.sqlite'
        with closing(NativeDB(path, 'rwc')) as db:
            db._call('start', save_id='sample', state={'step': 0}, private=private)
            assert db._call('read', node=0, section='private') == private
        return path.stat().st_size


def measure_storage():
    """Opt-in benchmark on a generated slot. Never edits or inspects existing saves."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'trial.sqlite'
        with closing(NativeDB(path, 'rwc')) as db:
            save = start(db)
            for offset in range(0, 10000, 32):
                head = append(db, min(32, 10000 - offset))
            private = db._call('read', node=head, section='private')
            groups = families(private)
            assert rebuild(groups[ROWS], private[ROOT + 'observations/next']) == groups[CONTRIBUTIONS]
            assert all(len(records) == 10000 for records in groups.values())
            for item in (Origin(save, 1, 0, 0), Origin(save, head, 15, 9999)):
                times = []
                for _ in range(5):
                    begin = perf_counter()
                    depth, row = audit(db, 'main', item)
                    times.append(1000 * (perf_counter() - begin))
                assert frozen(groups[ROWS][ROWS + f'{item.seq:020}']) == row
                print(dict(seq=item.seq, ancestors=depth, median_ms=round(median(times), 3)), flush=True)
            with patch.object(db, '_call', wraps=db._call) as calls:
                timeline.local_reader(db, head).cognition('anna', 5)
            keys = [k for c in calls.call_args_list for k in c.kwargs.get('keys', [])]
            assert not any(c.kwargs.get('section') == 'private' and not c.kwargs.get('path')
                           for c in calls.call_args_list)
            print('recent + relevant', {prefix: sum(k.startswith(prefix) for k in keys) for prefix in groups})
        baseline = isolated_size({})
        print(dict(story_bytes=path.stat().st_size, baseline=baseline))
        for prefix, records in groups.items():
            compact = json.dumps(records, ensure_ascii=False, separators=(',', ':')).encode()
            print(prefix, dict(logical=len(compact), isolated=isolated_size(records) - baseline), flush=True)
        print('combined', isolated_size({k: v for records in groups.values() for k, v in records.items()}) - baseline)


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(temporary()))
        with patch('native_story.uuid.uuid4', return_value=UUID(int=19)):
            self.save = start(self.db)

    def snapshot(self, db, node):
        return families(db._call('read', node=node, section='private'))

    def test_equal_accounts_do_not_determine_occurrence_order(self):
        other = self.enterContext(closing(temporary()))
        with patch('native_story.uuid.uuid4', return_value=UUID(int=19)):
            self.assertEqual(start(other), self.save)
        data = turn(say(0), dict(say(0), id='second'), minutes=0)
        first = timeline.play(self.db, data)
        finish = other._finish

        def reverse(candidate, after, private, result, preview, guard, journal, validate_prefix=None):
            journal['deliveries'].reverse()
            return finish(candidate, after, private, result, preview, guard, journal, validate_prefix)

        with patch.object(other, '_finish', reverse):
            second = timeline.play(other, data)
        left, right = self.snapshot(self.db, first), self.snapshot(other, second)
        self.assertEqual(self.db.read(first, 'turn', 'outcomes'), other.read(second, 'turn', 'outcomes'))
        self.assertEqual(left[ROWS], right[ROWS])
        self.assertEqual(rebuild(left[ROWS], 2), left[CONTRIBUTIONS])
        self.assertEqual(left[CONTRIBUTIONS], right[CONTRIBUTIONS])
        self.assertNotEqual(left[INGRESS], right[INGRESS])
        self.assertEqual(set(left[INGRESS]), set(right[INGRESS]))

    def test_reconstructing_expected_index_does_not_prove_delivery(self):
        groups = self.snapshot(self.db, append(self.db, 2))
        expected = rebuild(groups[ROWS], 2)
        self.assertEqual(groups[CONTRIBUTIONS], expected)
        # Simulated loss of one ingress proof is invisible to the derived index.
        groups[INGRESS].popitem()
        self.assertEqual(rebuild(groups[ROWS], 2), expected)
        rows = groups[ROWS]
        for seq in (0, 1):
            incomplete = rows.copy()
            del incomplete[ROWS + f'{seq:020}']
            with self.assertRaisesRegex(ValueError, 'invalid observation'):
                rebuild(incomplete, 2)

    def test_audit_recovers_only_immutable_fields_after_rehearsal_and_expiry(self):
        node = append(self.db, 1)
        item = Origin(self.save, node, 0, 0)
        old = self.snapshot(self.db, node)
        rehearsed = timeline.play(self.db, turn(graph=dict(recall={'anna': 'spoken_0'})))
        newer = self.snapshot(self.db, rehearsed)
        self.assertNotEqual(old[ROWS], newer[ROWS])
        self.assertEqual(old[INGRESS], newer[INGRESS])
        self.assertEqual(rebuild(newer[ROWS], 1), old[CONTRIBUTIONS])
        expired = timeline.play(self.db, turn(minutes=1500 * 1440))
        self.assertFalse(timeline.local_reader(self.db, expired).memories('anna', 1))
        with patch.object(self.db, '_call', wraps=self.db._call) as calls:
            depth, evidence = audit(self.db, 'main', item)
        self.assertEqual(depth, 3)
        self.assertEqual(evidence, frozen(newer[ROWS][ROWS + '0' * 20]))
        self.assertEqual([c.kwargs['node'] for c in calls.call_args_list if c.args[0] == 'private_batch'], [node, node])
        self.assertFalse(timeline.local_reader(self.db, expired).memories('anna', 1))

    def test_history_lookup_rejects_sibling_and_undone_occurrences(self):
        parent = Origin(self.save, append(self.db, 1), 0, 0)
        self.db.fork('side', parent.node)
        main = Origin(self.save, append(self.db, 1), 0, 1)
        append(self.db, 1, branch='side')
        self.assertEqual(audit(self.db, 'main', parent), audit(self.db, 'side', parent))
        with self.assertRaisesRegex(ValueError, 'not an ancestor'):
            audit(self.db, 'side', main)
        self.db.undo('main', self.db.info()['branches']['main'])
        append(self.db, 1)
        with self.assertRaisesRegex(ValueError, 'not an ancestor'):
            audit(self.db, 'main', main)

    def test_native_redelivery_still_checks_original_content(self):
        saved = []
        finish = self.db._finish

        def capture(candidate, after, private, result, preview, guard, journal, validate_prefix=None):
            saved.extend(deepcopy(journal['deliveries']))
            return finish(candidate, after, private, result, preview, guard, journal, validate_prefix)

        graph = dict(events={'quote': dict(summary='客观记录')}, event_sources={'quote': 'line0'})
        with patch.object(self.db, '_finish', capture):
            node = timeline.play(self.db, turn(say(0), graph=graph))
        event = self.db._call('read', node=node, section='private', path=['events/quote'])[0]
        saved[0]['source'] = dict(event=event)
        timeline.play(self.db, turn(graph=dict(recall={'anna': 'spoken_0'})))
        before = self.db.info()

        def inject(candidate, after, private, result, preview, guard, journal, validate_prefix=None):
            journal['deliveries'].extend(deepcopy(saved))
            if changed:
                journal['deliveries'][-1]['audience']['anna']['words'] = '另一句话'
            return finish(candidate, after, private, result, preview, guard, journal, validate_prefix)

        with patch.object(self.db, '_finish', inject):
            changed = True
            with self.assertRaisesRegex(ValueError, 'conflicting contribution'):
                timeline.play(self.db, turn())
            self.assertEqual(self.db.info(), before)
            changed = False
            after = timeline.play(self.db, turn())
        self.assertEqual(self.snapshot(self.db, after), self.snapshot(self.db, before['branches']['main']['head']))
