"""D6: vary publication boundaries, not the logical evidence window."""

from dataclasses import dataclass, replace
from itertools import product
import unittest

from domains import retained
from runtime import game, recall
from runtime.reducers import reduce_values
from test_local_matters import TAG, evidence, promise
from test_recognition import say
import timeline

from .test_decision_evidence import HEARD, MARKS, OFFER, marks, request_mark, resolve
from .test_deliberation import DecisionFixture, conditions
from .test_intention_binding import WHO, bound_frames, winner


LIMIT = 4  # Trial only: at most four local observations within the opening minute.
CODE = {mark: i for i, mark in enumerate(MARKS, 1)}
EMPTY_LOW = max(CODE.values()) + 1


def sample(view):
    root = game._root(view.hot, WHO)
    _, group = winner(bound_frames(view))
    book = view.get(root + 'matters/1')
    if len(group) != 2 or any(book[k]['due'] is not None or book[k]['expires'] is not None for k in group):
        raise ValueError('activity no longer eligible')
    entries = {k: book[k] for k in group}
    proxy, = {e['proxy'] for e in entries.values()}
    original, _ = marks(view, root, entries, request=False)
    # Order only joins the two samples; it never breaks a tie.
    binding = tuple(sorted((k, e['revision'], e['seq']) for k, e in entries.items()))
    return root, proxy, binding, tuple(CODE.get(original[k], 0) for k, _, _ in binding)


def identify(binding, codes, low, high):
    if not all(codes) or not low or low != high or codes.count(low) != 1:
        return None
    return binding[codes.index(low)][0]


def accumulate(low, high, votes):
    # Empty = (3, 0), unknown = (0, 0). Keep each reduction's own identity.
    return (reduce_values('min', [low, *votes], fallback=EMPTY_LOW),
            reduce_values('max', [high, *votes], fallback=0))


@dataclass(frozen=True)
class Activity:
    """Test host input carried across adjacent commits. Not a story or action grant."""

    save: str
    node: int
    minute: int
    start: int
    cursor: int
    root: str
    proxy: int
    binding: tuple
    opened: tuple
    low: int = EMPTY_LOW
    high: int = 0

    @classmethod
    def begin(cls, db):
        node = timeline.active(db)[1]
        view = timeline.local_reader(db, node)
        root, proxy, binding, codes = sample(view)
        start = view.get(root + 'observations/next')
        return cls(db.info()['save_id'], node, view.now, start, start, root, proxy, binding, codes)

    def step(self, db):
        node = timeline.active(db)[1]
        if self.save != db.info()['save_id'] or timeline.parent(db, node) != self.node:
            raise ValueError('wrong predecessor')
        view = timeline.local_reader(db, node)
        if view.now != self.minute:
            raise ValueError('activity elapsed')
        root, proxy, binding, current = sample(view)
        if (root, proxy, binding) != (self.root, self.proxy, self.binding):
            raise ValueError('activity binding changed')
        end = view.get(root + 'observations/next')
        if not self.cursor <= end <= self.start + LIMIT:
            raise ValueError('activity budget exceeded')
        turn = view.hot['tracking']['turn']
        active = retained.local(view, root)['active']
        ids = range(self.cursor, end)
        if any(not active.get(str(i), {}).get('detail') for i in ids):
            raise ValueError('incomplete activity')
        votes = []
        for _, row in recall._read(view, WHO, root + recall.ROWS + '/', ids, active):
            row = retained.available(row, active, automatic=True, turn=turn, minute=view.now)
            if not row or row['turn'] != turn:
                raise ValueError('incomplete activity')
            if row.get('precision') != 'clear' or row.get('cues', {}).get('visual/1') != proxy:
                continue
            item = retained.project(row, layered=True, turn=turn, minute=view.now)
            if not item or item['fidelity'] != 'verbatim' or item['source'] != 'perceived':
                raise ValueError('incomplete activity')
            votes.append(CODE.get(HEARD.get(item['summary']), 0))
        low, high = accumulate(self.low, self.high, votes)
        updated = replace(self, node=node, cursor=end, low=low, high=high)
        immediate = identify(binding, current, low, high)
        window = identify(binding, self.opened, low, high)
        return updated, (immediate, window)


def partitions(actions):
    for cuts in product((False, True), repeat=len(actions) - 1):
        points = [0, *(i for i, cut in enumerate(cuts, 1) if cut), len(actions)]
        yield [actions[a:b] for a, b in zip(points, points[1:])]


class WindowTest(DecisionFixture, unittest.TestCase):
    def test_all_short_sequences_against_whole_set(self):
        binding = (('first',), ('second',))
        for size in range(1, LIMIT + 1):
            for sequence in product((None, 0, 1, 2), repeat=size):
                evidence_set = set(sequence) - {None}
                expected = 'first' if evidence_set == {1} else 'second' if evidence_set == {2} else None
                for batches in partitions(sequence):
                    summary = (EMPTY_LOW, 0)
                    for batch in batches:
                        summary = accumulate(*summary, [v for v in batch if v is not None])
                    self.assertEqual(identify(binding, (1, 2), *summary), expected, batches)

    def prepare(self, total, *, labels=MARKS):
        self.start(*(promise(i, words=OFFER.format(mark)) for i, mark in enumerate(labels)),
                   changes=conditions(), links=[evidence(WHO), evidence(WHO, key='second', source='line1')])
        for base in range(2, total, 32):
            self.play(*(say(i) for i in range(min(32, total - base))))
        return Activity.begin(self.db)

    def compare(self, initial, actions, expected):
        reference = None
        for i, batches in enumerate(partitions(actions)):
            timeline.mark(self.db, f'order{i}', initial.node, branch=True)
            cursor = initial
            for batch in batches:
                view = self.play(*batch)
                cursor, decision = cursor.step(self.db)
                n = cursor.cursor - cursor.start
                self.assertEqual(decision, expected[n - 1], (i, n))
            # Turn metadata differs by construction. Compare durable personal content,
            # capacity, next loss and occurrence counts independently of the decisions.
            local = retained.local(view, initial.root)
            slots = {i: {k: v for k, v in slot.items() if k != 'turn'} for i, slot in local['active'].items()}
            result = (dict(local, active=slots), view.memories(WHO, 100), cursor.low, cursor.high, decision)
            if reference is None:
                reference = result
            self.assertEqual(result, reference)

    def test_capacity_grid_all_three_utterance_partitions(self):
        for total in (125, 126, 127, 128, 129):
            with self.subTest(total=total):
                initial = self.prepare(total)
                actions = [request_mark('红线', i) for i in range(3)]
                expected = [(TAG if total + i <= 128 else None, TAG if total <= 128 else None)
                            for i in (1, 2, 3)]
                self.compare(initial, actions, expected)

    def test_earliest_or_later_loss_cannot_imply_a_unique_alternative(self):
        for total in (128, 129):
            initial = self.prepare(total)
            answer = 'second' if total == 128 else None
            self.compare(initial, [request_mark('蓝线', i) for i in range(3)], [(None, answer)] * 3)
        initial = self.prepare(2, labels=('蓝线', '蓝线'))
        self.compare(initial, [request_mark('蓝线', i) for i in range(3)], [(None, None)] * 3)

    def test_conflict_survives_partition_and_repetition(self):
        initial = self.prepare(128)
        actions = [request_mark(mark, i) for i, mark in enumerate(('红线', '蓝线', '红线'))]
        self.compare(initial, actions, [(None, TAG), (None, None), (None, None)])

    def test_unrecognized_input_is_not_an_empty_sample(self):
        actions = [request_mark(mark, i) for i, mark in enumerate(('绿线', '红线', '红线'))]
        self.compare(self.prepare(2), actions, [(None, None)] * 3)

    def test_no_request_and_only_one_request(self):
        self.compare(self.prepare(2), [say(0), request_mark('蓝线', 1), say(2)],
                     [(None, None), ('second', 'second'), ('second', 'second')])

    def test_activity_boundary_is_not_a_turn_boundary(self):
        initial = self.prepare(128)
        view = self.play(request_mark('红线'))
        cursor, decision = initial.step(self.db)
        self.assertEqual(decision, (None, TAG))
        self.assertEqual(resolve(view, request=True), ('check', None))
        reopened = Activity.begin(self.db)
        self.play(request_mark('红线'))
        self.assertEqual(cursor.step(self.db)[1], (None, TAG))
        self.assertEqual(reopened.step(self.db)[1], (None, None))

    def test_deadline_and_budget_are_not_renewed_by_splitting(self):
        initial = self.prepare(2)
        cursor = initial
        for _ in range(LIMIT):
            self.play(request_mark('红线'))
            cursor, decision = cursor.step(self.db)
            self.assertEqual(decision, (TAG, TAG))
        self.play(request_mark('红线'))
        with self.assertRaisesRegex(ValueError, 'budget exceeded'):
            cursor.step(self.db)
        timeline.mark(self.db, 'whole', initial.node, branch=True)
        self.play(*(request_mark('红线', i) for i in range(LIMIT + 1)))
        with self.assertRaisesRegex(ValueError, 'budget exceeded'):
            initial.step(self.db)
        timeline.mark(self.db, 'later', initial.node, branch=True)
        self.play(request_mark('红线'), minutes=1)
        with self.assertRaisesRegex(ValueError, 'elapsed'):
            initial.step(self.db)

    def test_branch_isolation_and_loss_of_eligibility(self):
        initial = self.prepare(2)
        self.play(request_mark('红线'))
        red, _ = initial.step(self.db)
        timeline.mark(self.db, 'other', initial.node, branch=True)
        self.play(request_mark('蓝线'))
        blue, decision = initial.step(self.db)
        self.assertEqual(decision, ('second', 'second'))
        self.play(promise(), links=[evidence(WHO, 'cancel')])
        with self.assertRaisesRegex(ValueError, 'wrong predecessor'):
            red.step(self.db)
        with self.assertRaisesRegex(ValueError, 'no longer eligible'):
            blue.step(self.db)
        timeline.mark(self.db, 'apart', red.node, branch=True)
        self.play(routes={'tursom': ['cafe']})
        with self.assertRaisesRegex(ValueError, 'no longer eligible'):
            red.step(self.db)
