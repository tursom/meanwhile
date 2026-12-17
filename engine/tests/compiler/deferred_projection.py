"""D27 single-threaded probe. Keep the real rank closure and delay only its projection."""

from contextlib import contextmanager
from functools import partial
from unittest.mock import patch

from domains import retained
from runtime import recall


def resolve(pages, k, project):
    """Release only candidates strictly ahead of every remaining page."""
    pending = []
    winners = []
    for batch, ceiling in pages:
        if batch is None:
            return None
        pending.extend(batch)
        pending.sort(key=lambda pair: pair[0])
        while pending and (ceiling is None or pending[-1][0] > ceiling):
            score, value = pending.pop()
            item = project(value)
            if item is not None:
                winners.append((score, item))
                if len(winners) == k:
                    return winners
    return winners


def _payload(row, **kwargs):
    # Fail on missing projection inputs even for a losing match. The strength
    # threshold has already been checked by retained.available on /5 and /6.
    for field in ('event', 'role', 'summary'):
        if field not in row:
            raise ValueError('missing projection input')
    if 'epistemic_source' not in row:
        raise KeyError('epistemic_source')
    return row, kwargs


def deferred_top(view, who, root, priority, rank, k, *, active, frontier_fn=None):
    assert active is not None
    count = view.get(root + 'observations/next') or 0
    frontier = (recall._frontier(view, root, count, priority) if frontier_fn is None
                else frontier_fn(view, root, count, priority, active))
    remaining = recall.ROW_BUDGET
    if frontier is None:
        if len(active) > remaining:
            return None
        frontier = [(None, n) for n in sorted({int(i) // recall.WIDTH for i in active})]

    def pages():
        budget = remaining
        batch = []
        for index, (_, number) in enumerate(frontier):
            ids = [i for i in recall._ids(number, count) if str(i) in active]
            if len(ids) > budget:
                yield None, None
                return
            budget -= len(ids)
            for path, row in recall._read(view, who, root + recall.ROWS + '/', ids, active):
                if candidate := rank(path, row):
                    batch.append(candidate)
            # An unbounded scan must consume every page before releasing a row.
            if index + 1 == len(frontier):
                yield batch, None
            elif frontier[index + 1][0] is not None:
                yield batch, frontier[index + 1][0]
                batch = []

    project = retained.project
    with patch.object(retained, 'project', _payload):
        return resolve(pages(), k, lambda payload: project(payload[0], **payload[1]))


@contextmanager
def deferred(frontier_fn=None):
    with patch.object(recall, 'top', partial(deferred_top, frontier_fn=frontier_fn)):
        yield
