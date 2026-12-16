"""Read the Native recall/1 directory within one authorized actor generation."""

import json

from domains import experience, retained


WIDTH = 64  # Part of recall/1, shared with native/src/recall.rs.
ROWS = 'observations/rows'
ROW_BUDGET = 512
PAGE_BUDGET = 1024
DIRECTORY_BYTES = 1024 * 1024


def _strength(view, page):
    # The current decay policy is monotone in each maximum only after the anchor.
    if page['last_strengthened'] > view.now:
        return None
    envelope = {key: page[key] for key in ('base', 'stability', 'last_strengthened', 'turn')}
    return experience._retention(envelope, view.hot['tracking']['turn'], view.now)


def _read(view, who, prefix, ids, active=None):
    paths = [prefix + f'{i:020}' for i in ids]
    stubs = {seq: retained.stub(who, seq, active[str(seq)]) for seq in ids} if active is not None else {}
    view.prefetch([path for seq, path in zip(ids, paths) if not stubs.get(seq)])
    for seq, path in zip(ids, paths):
        record = stubs.get(seq) or view.get(path)
        if not record or record['subject'] != who or record['seq'] != seq:
            raise ValueError('主体经历索引归属或序号错误')
        yield path, record


def _ids(page, count):
    start = page * WIDTH
    return range(min(start + WIDTH, count) - 1, start - 1, -1)


def stream(view, who, root, name, *, current_turn=False, active=None):
    """Reverse sequence order. Only skip unreadable pages for the recent list."""
    prefix = root + name + '/'
    if active is not None:
        ids = sorted(map(int, active), reverse=True)
        for start in range(0, len(ids), WIDTH):
            yield from _read(view, who, prefix, ids[start:start + WIDTH], active)
        return
    directory = (view.get(root + 'recall/1') or {}).get(name, {})
    if name == ROWS:
        count = view.get(root + 'observations/next') or 0
        pages = range((count - 1) // WIDTH, -1, -1)
    else:
        pages = sorted(map(int, directory), reverse=True)
    for number in pages:
        page = directory.get(str(number))
        # A corrected manual event keeps its old sequence but can have a newer
        # clock. Preserve the exact merge order, including expired manual heads.
        if name == ROWS and page and not current_turn:
            strength = _strength(view, page)
            if strength is not None and strength < experience._GIST:
                continue
        ids = _ids(number, count) if name == ROWS else page['ids'][::-1]
        yield from _read(view, who, prefix, ids)


def _frontier(view, root, count, priority):
    pages = (view.get(root + 'recall/1') or {}).get(ROWS, {})
    if len(pages) > PAGE_BUDGET or len(pages) != (count + WIDTH - 1) // WIDTH:
        return None
    if len(json.dumps(pages, separators=(',', ':')).encode()) > DIRECTORY_BYTES:
        return None
    frontier = []
    for number in range(len(pages)):
        page = pages.get(str(number))
        if not page or page['count'] != len(_ids(number, count)):
            return None
        hit = priority(map(tuple, page['cues']))
        if not hit:
            continue
        strength = _strength(view, page)
        if strength is None:
            return None
        if strength >= experience._GIST:
            frontier.append(((hit, strength, *page['latest']), number))
    return sorted(frontier, reverse=True)


def top(view, who, root, priority, rank, k, *, active=None):
    """Return exact ranked items or None. Charge whole pages even on cache hits."""
    count = view.get(root + 'observations/next') or 0
    frontier = _frontier(view, root, count, priority)
    if frontier is None:
        if (count if active is None else len(active)) > ROW_BUDGET:
            return None
        pages = range((count + WIDTH - 1) // WIDTH) if active is None else sorted({int(i) // WIDTH for i in active})
        frontier = [(None, n) for n in pages]
    best = []
    remaining = ROW_BUDGET
    for ceiling, number in frontier:
        if ceiling is not None and len(best) == k and ceiling < best[-1][0]:
            break
        ids = _ids(number, count)
        if active is not None:
            ids = [seq for seq in ids if str(seq) in active]
        if len(ids) > remaining:
            return None
        remaining -= len(ids)
        for path, row in _read(view, who, root + ROWS + '/', ids, active):
            if item := rank(path, row):
                best.append(item)
        best = sorted(best, reverse=True)[:k]
    return best
