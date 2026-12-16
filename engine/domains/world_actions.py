"""Host snapshots and occurrence witnesses for the native action boundary."""

from copy import deepcopy

import scenes

from .world import Turn


def _placement(state, changes):
    # scenes.finish needs post-action ownership, containers, doors and rooms.
    # It replaces fields; only the recursive manual patch can edit them in place.
    baseline = {}
    for group in ('characters', 'items', 'passages', 'scenes'):
        edits = changes.get(group, {})
        baseline[group] = {key: deepcopy(obj) if key in edits else obj.copy()
                           for key, obj in state[group].items()}
    return baseline


def record_schedule(turn: Turn, pending):
    # Scene tasks have no public ID. Preserve queue order for ties.
    def identity(event):
        return event['due'], scenes.SceneTasks.slot(event['task'])

    current = turn.state['pending']
    old, new = set(map(identity, pending)), set(map(identity, current))
    turn.recorder.record('apply_edits', 'schedule', {
        'pruned': [identity(e) for e in pending if identity(e) not in new],
        'added': [deepcopy(e) for e in current if identity(e) not in old]})


def record_timers(turn: Turn, pending):
    timers = turn.state['timers']
    turn.recorder.record('bind', 'timers', {
        'pruned': sorted(pending - timers.keys()),
        'added': {k: deepcopy(timers[k]) for k, v in turn.request.timers.items() if v is not None}})
