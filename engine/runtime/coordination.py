"""Branch-local wait sets. Never include these host records in a subject's input."""

from observation import local_scene, sense_level
from worldgraph import WorldGraph
from . import tasks


def evaluate(scope, gen, at, seq, *, causes=(), dependency=None):
    """Only a concrete pending result reserves slots and fixes a waterline."""
    if dependency:
        return [tasks.cognitive_task(scope, gen, mode='must_complete', at=at, seq=seq,
                                    reads=['perception', 'subjective', 'activity'],
                                    writes=['judgment', 'subjective', dependency['result']],
                                    cause=dependency['cause'])]
    return [tasks.cognitive_task(scope, gen, mode='deferred' if cause == 'unprocessed' else 'ready',
                                 at=at, seq=seq, reads=[], writes=[], cause=cause)
            for cause in dict.fromkeys(causes)]


def windows(record):
    if record.get('window'):
        yield record['window']
    yield from record.get('parallel', {}).values()


def find(record, key):
    return next((w for w in windows(record) if w['id'] == key), None)


def bump(record):
    for window in windows(record):
        window['serial'] += 1


def drop(record, window):
    if window is record['window']:
        others = record.get('parallel', {})
        record['window'] = others.pop(next(iter(others))) if others else None
    else:
        del record['parallel'][window['id']]
    for wait in record.get('parked', []):
        wait['on'] = [i for i in wait['on'] if i != window['id']]


def intersects(pending, cone):
    return (not set(pending['writes']).isdisjoint(cone['reads'] + cone['writes'])
            or not set(pending['reads']).isdisjoint(cone['writes']))


def blockers(record, cone):
    result = []
    for w in windows(record):
        pending = w.get('cone')
        if not pending or intersects(pending, cone):
            result.append(w['id'])
    return sorted(result)


def admit(record, window):
    blocked = blockers(record, window['cone'])
    if blocked:
        raise tasks.BarrierPending(blocked)
    if record['window']:
        record.setdefault('parallel', {})[window['id']] = window
    else:
        record['window'] = window


def accesses(state, *, actors=(), actions=(), book=None, listeners=(), broadcast=False):
    """Reserve actual channels and spatial resources, never social neighbours."""
    actors = set(actors)
    reads, writes, rooms = set(), set(), set()
    writes.update('receiver:' + who for who in listeners)
    for action in actions:
        roles, params = action.get('roles', {}), action.get('params', {})
        writes.update(roles.values())
        if 'actor' in roles:
            actors.add(roles['actor'].removeprefix('character:'))
        if 'passage' in params:
            writes.add('passage:' + params['passage'])
            edge = state['passages'][params['passage']]
            rooms.update((edge['a'], edge['b']))
        rooms.update(params.get('route', ()))
    for who in actors:
        writes.update(('character:' + who, 'receiver:' + who))
        room = local_scene(state['characters'][who])
        if room:
            rooms.add(room)
        if book:
            for a in book['entities'].values():
                if a['actor'] == who and a['status'] in ('active', 'paused'):
                    writes.update(a['plan']['locks'])
    for room in rooms:
        writes.add('scene:' + room)
        for key, edge in state['passages'].items():
            if room in (edge['a'], edge['b']):
                reads.add('passage:' + key)
    if broadcast:
        graph = WorldGraph._from_validated(state)
        reached = {key for room in rooms for key, _, power, _ in graph._search('sound', 'scene:' + room, 2) if power}
        for who, person in state['characters'].items():
            if (local_scene(person) and 'scene:' + local_scene(person) in reached
                    and sense_level(state, who, 'sound') != 'blocked'):
                writes.add('receiver:' + who)
    return dict(reads=sorted(reads - writes), writes=sorted(writes))


def activity_access(frame, previous, selected=None):
    actors = {a['actor'] for key, a in previous['entities'].items() if a['status'] == 'active'
              and (selected is None or selected == key)}
    actors.update(e['actor'] for e in previous['events'] if e['at'] == frame.at and 'actor' in e)
    listeners = [key.split('/')[1] for key, rows in frame.book['signals'].items()
                 if len(rows) > len(previous['signals'].get(key, []))]
    cone = accesses(frame.state, actors=actors, actions=frame.actions, book=previous, listeners=listeners)
    for group, rows in frame.changes.items():
        if group not in ('characters', 'scenes', 'items', 'passages'):
            raise tasks.Blocked('unscoped activity effect')
        cone['writes'].extend(group[:-1] + ':' + k for k in rows)
    cone['writes'] = sorted(set(cone['writes']))
    return cone
