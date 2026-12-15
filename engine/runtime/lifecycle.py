"""Absolute deadlines and rooted liveness over caller-supplied dependencies."""

from collections import defaultdict


def deadline(anchor: int, duration: int | None) -> int | None:
    return None if duration is None else anchor + duration


def first_due(*bounds: tuple[str, int, int | None]) -> str | None:
    """Test independent clocks inclusively, in the caller's priority order."""
    for reason, now, end in bounds:
        if end is not None and now >= end:
            return reason
    return None


def protected(candidates, roots, links, require_all):
    """Least live subset of candidates, allowing intermediate non-candidate keys.

    A live source activates each of its links. A conditional source also
    activates once all its at-risk prerequisites survive. Count each prerequisite
    once per sweep, without mutating the policy for a subsequent pass.
    """
    live = set(roots)
    waiting = defaultdict(list)
    remaining = {}
    for target, prerequisites in require_all.items():
        missing = prerequisites & candidates
        if not missing:
            live.add(target)
        else:
            remaining[target] = len(missing)
            for source in missing:
                waiting[source].append(target)

    stack = list(live)
    while stack:
        source = stack.pop()
        for target in waiting.get(source, ()):
            remaining[target] -= 1
            if not remaining[target] and target not in live:
                live.add(target)
                stack.append(target)
        for target in links.get(source, ()):
            if target not in live:
                live.add(target)
                stack.append(target)
    return live & candidates
