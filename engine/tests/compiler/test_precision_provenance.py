"""D15: bounded identity checks at a pinned story node, without observation text."""

from contextlib import closing
from dataclasses import dataclass, replace
import json
from statistics import median
from time import perf_counter
import unittest
from unittest.mock import patch

from native_db import temporary
from runtime import game
from runtime.reducers import contribution_key
import state
from test_recall_pages import turn
from test_recognition import say
import timeline

from .test_precision_lifetime import WIDTH


@dataclass(frozen=True)
class Origin:
    save_id: str
    node: int
    ordinal: int
    seq: int
    generation: int = 1
    who: str = 'anna'


def proof_keys(root, item):
    origin = json.dumps(dict(node=item.node, ordinal=item.ordinal, save_id=item.save_id), separators=(',', ':'))
    ref = dict(id=item.who, gen=item.generation)
    key = contribution_key(dict(scope=ref, target=ref, slot='observations', source=dict(receipt=f'local{item.seq}'),
                                event='observed', rule=dict(id='local_observation', version=1), site='ingest'))
    return f'@scope/ingress/{item.who}/{item.generation}/{origin}', root + 'contributions/1/' + key


def resolve(db, branch, items):
    """Fixed authorized listener. Resolve occurrence only, never payload or permission to act."""
    if not 1 <= len(items) <= WIDTH:
        raise ValueError('invalid proof batch')
    info = db.info()
    head = info['branches'][branch]['head']
    generation = db.read(head, 'generations', 'character:anna')
    if type(generation) is not int or generation < 1:
        raise ValueError('invalid recipient')
    root = f'@scope/actors/anna/{generation}/'
    for item in items:
        if (item.save_id != info['save_id'] or item.who != 'anna' or item.generation != generation
                or any(type(n) is not int for n in (item.generation, item.node, item.ordinal, item.seq))
                or not 0 < item.node <= head or not 0 <= item.ordinal < 32):
            raise ValueError('foreign origin')
    counter = root + 'observations/next'
    header = db._call('private_batch', node=head, keys=[game.MANIFEST, counter])
    end = header.get(counter)
    if header.get(game.MANIFEST) not in game.PAGED_FORMATS or type(end) is not int or end < 0:
        raise ValueError('invalid channel')
    if any(not max(0, end - WIDTH) <= item.seq < end for item in items):
        raise ValueError('outside delayed channel')
    pairs = [proof_keys(root, item) for item in items]
    keys = list(dict.fromkeys(k for pair in pairs for k in pair))
    values = db._call('private_batch', node=head, keys=keys)
    for item, pair in zip(items, pairs, strict=True):
        if any(type(values.get(k)) is not int or values[k] != item.seq for k in pair):
            raise ValueError('unproven occurrence')
    return head, end, [item.seq for item in items]


def start(db, generation=1):
    facts = state.initial(seed=19)
    facts['generations']['character:anna'] = generation
    timeline.start(db, facts, layered_recall=True)
    return db.info()['save_id']


def append(db, count, branch='main'):
    return timeline.play(db, turn(*(say(i) for i in range(count)), minutes=0), branch=branch)


def measure_history():
    """Opt-in real story experiment. The full-root audit runs outside the query timing."""
    with closing(temporary()) as db:
        save = start(db)
        end = 0
        for target in (32, 512, 4096, 10000):
            while end < target:
                size = min(32, target - end)
                head = append(db, size)
                end += size
            items = [Origin(save, head, size - WIDTH + i, end - WIDTH + i) for i in range(WIDTH)]
            times = []
            for _ in range(7):
                begin = perf_counter()
                result = resolve(db, 'main', items)
                times.append(1000 * (perf_counter() - begin))
            with patch.object(db, '_call', wraps=db._call) as calls:
                assert resolve(db, 'main', items) == result
            assert [c.args[0] for c in calls.call_args_list] == ['info', 'read', 'private_batch', 'private_batch']
            keys = [k for c in calls.call_args_list for k in c.kwargs.get('keys', [])]
            assert len(set(keys)) == len(keys) == 2 + 2 * WIDTH
            begin = perf_counter()
            full = db._call('read', node=head, section='private')
            full_ms = 1000 * (perf_counter() - begin)
            root = '@scope/actors/anna/1/'
            families = ('@scope/ingress/anna/1/', root + 'contributions/1/', root + 'observations/rows/')
            counts = [sum(k.startswith(prefix) for k in full) for prefix in families]
            assert counts == [end] * 3
            assert result == (head, full[root + 'observations/next'], list(range(end - WIDTH, end)))
            for item in items:
                assert all(full[k] == item.seq for k in proof_keys(root, item))
                assert full[root + f'observations/rows/{item.seq:020}']['seq'] == item.seq
            print(dict(head=head, counts=counts, private_keys=len(keys), median_ms=round(median(times), 3),
                       full_ms=round(full_ms, 3)), flush=True)


class ProvenanceTest(unittest.TestCase):
    def opening(self, generation=1):
        self.db = self.enterContext(closing(temporary()))
        self.save = start(self.db, generation)

    def test_reads_only_live_proofs_and_deduplicates_keys(self):
        self.opening()
        end = 0
        for size in (8, 32, 32):
            head = append(self.db, size)
            end += size
            items = [Origin(self.save, head, size - i, end - i) for i in range(1, WIDTH + 1)]
            with patch.object(self.db, '_call', wraps=self.db._call) as calls:
                self.assertEqual(resolve(self.db, 'main', items), (head, end, [i.seq for i in items]))
            self.assertEqual([c.args[0] for c in calls.call_args_list], ['info', 'read', 'private_batch', 'private_batch'])
            self.assertEqual(calls.call_args_list[1].kwargs['path'], ('generations', 'character:anna'))
            header, proofs = (c.kwargs['keys'] for c in calls.call_args_list[2:])
            self.assertEqual(header, [game.MANIFEST, '@scope/actors/anna/1/observations/next'])
            self.assertEqual(len(set(proofs)), 2 * WIDTH)
            self.assertTrue(all(k.startswith(('@scope/ingress/anna/1/', '@scope/actors/anna/1/contributions/1/'))
                                for k in proofs))
            with patch.object(self.db, '_call', wraps=self.db._call) as calls:
                self.assertEqual(resolve(self.db, 'main', [items[0]] * WIDTH)[2], [end - 1] * WIDTH)
            self.assertEqual(len(calls.call_args.kwargs['keys']), 2)

    def test_expiry_invalid_batch_and_forged_sequence(self):
        self.opening()
        old = Origin(self.save, append(self.db, 1), 0, 0)
        head = append(self.db, WIDTH)
        live = Origin(self.save, head, 0, 1)
        for items in ([], [live] * (WIDTH + 1), [live, old], [replace(live, seq=WIDTH + 1)],
                      [replace(live, who='tursom')], [replace(live, generation=True)],
                      [replace(live, seq=True)], [replace(live, save_id='another')]):
            with patch.object(self.db, '_call', wraps=self.db._call) as calls, self.assertRaises(ValueError):
                resolve(self.db, 'main', items)
            self.assertFalse(any('ingress' in k for c in calls.call_args_list for k in c.kwargs.get('keys', [])))
        for bad in (replace(old, seq=1), replace(live, ordinal=1), replace(live, seq=2)):
            with self.assertRaisesRegex(ValueError, 'unproven'):
                resolve(self.db, 'main', [live, bad])

    def test_generation_and_integrity(self):
        self.opening(generation=2)
        item = Origin(self.save, append(self.db, 1), 0, 0, generation=2)
        self.assertEqual(resolve(self.db, 'main', [item]), (1, 1, [0]))
        with self.assertRaisesRegex(ValueError, 'foreign'):
            resolve(self.db, 'main', [replace(item, generation=1)])
        call = self.db._call

        def damaged(op, **kwargs):
            result = call(op, **kwargs)
            if op == 'private_batch' and game.MANIFEST not in kwargs['keys']:
                key = kwargs['keys'][index]
                if value is None:
                    del result[key]
                else:
                    result[key] = value
            return result

        for index in (0, 1):
            for value in (None, False, 1):
                with patch.object(self.db, '_call', damaged), self.assertRaisesRegex(ValueError, 'unproven'):
                    resolve(self.db, 'main', [item])

    def test_shared_ancestor_but_not_sibling_or_undone_node(self):
        self.opening()
        parent = Origin(self.save, append(self.db, 1), 0, 0)
        self.db.fork('side', parent.node)
        main = Origin(self.save, append(self.db, 1), 0, 1)
        side = Origin(self.save, append(self.db, 1, 'side'), 0, 1)
        self.assertEqual(resolve(self.db, 'side', [parent, side]), (side.node, 2, [0, 1]))
        with self.assertRaisesRegex(ValueError, 'unproven'):
            resolve(self.db, 'side', [main])
        self.db.undo('main', self.db.info()['branches']['main'])
        replacement = Origin(self.save, append(self.db, 1), 0, 1)
        self.assertEqual(resolve(self.db, 'main', [replacement]), (replacement.node, 2, [1]))
        with self.assertRaisesRegex(ValueError, 'unproven'):
            resolve(self.db, 'main', [main])

    def test_query_is_pinned_but_cannot_certify_a_later_head(self):
        self.opening()
        item = Origin(self.save, append(self.db, 1), 0, 0)
        call = self.db._call

        def advance(op, **kwargs):
            result = call(op, **kwargs)
            if op == 'private_batch' and game.MANIFEST in kwargs['keys']:
                self.db.undo('main', self.db.info()['branches']['main'])
                append(self.db, 1)
            return result

        with patch.object(self.db, '_call', advance):
            self.assertEqual(resolve(self.db, 'main', [item]), (item.node, 1, [0]))
        with self.assertRaisesRegex(ValueError, 'unproven'):
            resolve(self.db, 'main', [item])

    def test_identity_survives_loss_of_detail_without_authorizing_recall(self):
        self.opening()
        item = Origin(self.save, append(self.db, 1), 0, 0)
        head = timeline.play(self.db, turn(minutes=568 * 1440))
        self.assertEqual(resolve(self.db, 'main', [item]), (head, 1, [0]))
        self.assertEqual(timeline.local_reader(self.db, head).memories('anna', 1), [])
