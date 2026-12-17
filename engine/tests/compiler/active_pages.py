"""D29: restrict scoring to pages of the current receiver's projected set."""

import json

from domains import experience
from runtime import recall


MODES = ('late_batch_index', 'late_batch_active_index', 'late_batch_scan')


def frontier(view, root, count, priority, active, *, verified=False):
    if not active:
        return []
    if not verified:
        return None
    selected = set()
    for key in active:
        seq = int(key)
        if not 0 <= seq < count or str(seq) != key:
            raise ValueError('invalid active observation sequence')
        selected.add(seq // recall.WIDTH)

    # Same full-directory limits and count checks as recall._frontier. The
    # optimization applies to computation only, not the shared storage key.
    pages = (view.get(root + 'recall/1') or {}).get(recall.ROWS, {})
    if len(pages) > recall.PAGE_BUDGET or len(pages) != (count + recall.WIDTH - 1) // recall.WIDTH:
        return None
    if len(json.dumps(pages, separators=(',', ':')).encode()) > recall.DIRECTORY_BYTES:
        return None
    result = []
    for number in range(len(pages)):
        page = pages.get(str(number))
        if not page or page['count'] != len(recall._ids(number, count)):
            return None
        if number not in selected:
            continue
        hit = priority(map(tuple, page['cues']))
        if not hit:
            continue
        strength = recall._strength(view, page)
        if strength is None:
            return None
        if strength >= experience._GIST:
            result.append(((hit, strength, *page['latest']), number))
    return sorted(result, reverse=True)
