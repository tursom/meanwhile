"""Actor-local private records for one world snapshot."""

from heapq import merge
import json

from domains import retained

MANIFEST = '@scope/manifest'
FORMAT = 'meanwhile.scopes/1'
SOURCE_FORMAT = 'meanwhile.scopes/2'
CONTRIBUTION_FORMAT = 'meanwhile.scopes/3'
INDEXED_FORMAT = 'meanwhile.scopes/4'
PAGED_FORMATS = (INDEXED_FORMAT, *retained.FORMATS)
READABLE_FORMATS = (FORMAT, SOURCE_FORMAT, CONTRIBUTION_FORMAT, *PAGED_FORMATS)


def check_linked_events(view, after):
    """Mirror the Native journal guard for detached previews without publishing."""
    if view.get(MANIFEST) not in (SOURCE_FORMAT, CONTRIBUTION_FORMAT, *PAGED_FORMATS):
        return
    for key, event in after['turn'].get('graph', {}).get('events', {}).items():
        if not event or not (event['participants'] or event['witnesses'] or event['perspectives']):
            continue
        existing = view.get('events/' + key)
        if existing and view.get(f'@scope/event_sources/{existing[0]:020}') is not None:
            raise ValueError('已关联动作的客观事件不能追加受众或个人视角')


def _root(state, who):
    generation = state['generations'].get('character:' + who)
    if type(generation) is not int or generation < 1:
        raise ValueError('角色作用域代次无效')
    return f'@scope/actors/{who}/{generation}/'


def _prefix(state, who):
    return _root(state, who) + 'episodes/'


def _subjects(event):
    return set(event['participants']).union(event['witnesses'])


def capture(edits, state, key, seq, event, *, imported=False, previous=None):
    from domains.experience import encode

    for who in sorted(_subjects(event)):
        # A correction to another observer's account is not a fresh stimulus.
        if previous and who in _subjects(previous) and (
                (who in previous['participants']) == (who in event['participants']) and
                previous['perspectives'].get(who, previous['summary']) ==
                event['perspectives'].get(who, event['summary'])):
            continue
        edits[_prefix(state, who) + f'{seq:020}'] = encode(
            who, key, event, seq, imported=imported,
            turn=state['tracking']['turn'], minute=state['world']['elapsed_minutes'])


def capture_speech(view, edits, state, utterances):
    from domains.experience import encode_speech

    for audience in utterances.values():
        for who, observation in audience.items():
            if state['generations'].get('character:' + who) != observation['generation']:
                raise ValueError('现场发言接收者代次已变化')
            base = _root(state, who) + 'observations/'
            counter = base + 'next'
            seq = edits[counter] if counter in edits else view.get(counter) or 0
            path = base + f'rows/{seq:020}'
            if view.get(path) is not None:
                raise ValueError('个人经历序号冲突')
            edits[path] = encode_speech(who, observation, seq, state['tracking']['turn'])
            edits[counter] = seq + 1


def _active(view, root, *, minute=None):
    if view.get(MANIFEST) in retained.FORMATS:
        return retained.local(view, root, minute=minute)['active']


def memories(view, who, limit, *, selected=None, indexed=True):
    if (type(limit) is not int or not 1 <= limit <= 100 or not isinstance(who, str)
            or '/' in who or view.get('characters/' + who) is None):
        raise ValueError('人物或回忆数量无效')
    result = []
    active = _active(view, _root(view.hot, who))
    turn = view.hot['tracking']['turn']
    for path, record in _records(view, who, readable=indexed, active=active):
        record = retained.available(record, active, automatic='/observations/rows/' in path, turn=turn, minute=view.now)
        if record is None:
            continue
        item = retained.project(record, layered=active is not None, turn=turn, minute=view.now)
        if item is not None:
            if selected is not None:
                selected.add(path)
            result.append(item)
            if len(result) == limit:
                break
    return result[::-1]


_PRIORITY = {'visual/1': 3, 'item/1': 3, 'topic/1': 2, 'place/1': 1}


def _cue_ids(row):
    for kind, value in row.get('cues', {}).items():
        if kind in _PRIORITY:
            for proxy in value if isinstance(value, list) else [value]:
                yield kind, proxy


def _seeds(view, who, root, features, topic_filter, *, indexed=True):
    from domains.experience import project

    seeds = set()
    for kind, values in features.items():
        proxies = view.get(root + 'recognition/' + kind) or {}
        seeds.update((kind, proxies[value]) for value in values if value in proxies)

    # Only speech actually received this turn can activate a topic. The caller's
    # words may narrow this set but must never create a seed, even in a forecast.
    if view.now == view.hot['world']['elapsed_minutes']:
        turn = view.hot['tracking']['turn']
        topics = view.get(root + 'recognition/topic/1') or {}
        if topics:
            allowed = {proxy for word, proxy in topics.items() if not topic_filter or word in topic_filter}
            active = _active(view, root)
            if indexed and view.get(MANIFEST) in PAGED_FORMATS:
                from . import recall
                records = recall.stream(view, who, root, recall.ROWS, current_turn=True, active=active)
            else:
                records = _stream(view, who, root + 'observations/rows/')
            for _, row in records:
                if row['turn'] != turn:
                    break
                row = retained.available(row, active, automatic=True, turn=turn, minute=view.now)
                if row is not None and project(row, turn=turn, minute=view.now) is not None:
                    seeds.update((kind, n) for kind, n in _cue_ids(row) if kind == 'topic/1' and n in allowed)
    return seeds


def _matching(view, who, root, seeds, indexed):
    prefix = root + 'observations/rows/'
    index = root + 'cues/1/'
    count = view.get(root + 'observations/next')
    if indexed and count and view.get(index + 'next') == count:
        postings = [view.get(f'{index}{kind}/{proxy}') for kind, proxy in sorted(seeds)]
        if all(isinstance(ids, list) and ids for ids in postings):
            previous = None
            for seq in merge(*(reversed(ids) for ids in postings), reverse=True):
                if seq == previous:
                    continue
                previous = seq
                path = prefix + f'{seq:020}'
                row = view.get(path)
                if not row or row['subject'] != who or row['seq'] != seq:
                    raise ValueError('主体经历索引归属或序号错误')
                yield path, row
            return
    # Older branches and nodes missing any posting retain read-only scan semantics.
    yield from _stream(view, who, prefix)


def relevant(view, who, features, recent, *, topic_filter=(), indexed=True):
    """Read the same authorized graph with postings or a reference scan."""
    from domains.experience import _retention

    empty = dict(relevant_memories=[], relevant_complete=True)
    incomplete = dict(relevant_memories=[], relevant_complete=False)
    root = _root(view.hot, who)
    seeds = _seeds(view, who, root, features, topic_filter, indexed=indexed)
    if len(seeds) > 16:
        return incomplete
    if not seeds:
        return empty
    turn = view.hot['tracking']['turn']
    active = _active(view, root)

    def priority(cues):
        return max((_PRIORITY[kind] for kind, _ in seeds.intersection(cues)), default=0)

    def rank(path, row):
        if path in recent:
            return None
        row = retained.available(row, active, automatic=True, turn=turn, minute=view.now)
        if row is None or not (hit := priority(_cue_ids(row))):
            return None
        item = retained.project(row, layered=active is not None, turn=turn, minute=view.now)
        if item is None:
            return None
        return (hit, _retention(row, turn, view.now), row['minute'], row['turn'], row['seq']), item

    paged = view.get(MANIFEST) in PAGED_FORMATS
    if indexed and paged:
        from . import recall
        candidates = recall.top(view, who, root, priority, rank, 3, active=active)
        if candidates is None:
            return incomplete
    else:
        candidates = []
        for path, row in _matching(view, who, root, seeds, indexed):
            if item := rank(path, row):
                if not paged and len(candidates) >= 512:
                    return incomplete
                candidates.append(item)
    result = []
    for _, item in sorted(candidates, reverse=True)[:3]:
        payload = dict(relevant_memories=[*result, item], relevant_complete=True)
        if len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()) > 4096:
            break
        result.append(item)
    return dict(relevant_memories=result, relevant_complete=True)


def _records(view, who, *, readable=False, active=None):
    root = _root(view.hot, who)
    if readable and view.get(MANIFEST) in PAGED_FORMATS:
        from . import recall
        manual = recall.stream(view, who, root, 'episodes')
        automatic = recall.stream(view, who, root, recall.ROWS, active=active)
    else:
        manual = _stream(view, who, root + 'episodes/')
        automatic = _stream(view, who, root + 'observations/rows/')
    yield from merge(manual, automatic, key=lambda item: (item[1]['turn'], item[1]['minute']), reverse=True)


def _stream(view, who, prefix):
    for path, record in view.items(prefix, True):
        if record['subject'] != who or path != prefix + f"{record['seq']:020}":
            raise ValueError('主体经历归属或序号错误')
        yield path, record


def rehearsal(view, after):
    """Resolve against the subject's own baseline, even after objective GC."""
    from domains.experience import strengthen

    edits = {}
    for who, key in after['turn'].get('graph', {}).get('recall', {}).items():
        if who not in after['characters'] or _prefix(view.hot, who) != _prefix(after, who):
            raise ValueError('回忆主体无效')
        # Reused labels must not silently select the wrong incarnation.
        matches = [(path, record) for path, record in _records(view, who) if record['event'] == key]
        if len(matches) != 1:
            raise ValueError('没有唯一可回忆的经历')
        path, record = matches[0]
        active = _active(view, _root(view.hot, who), minute=after['world']['elapsed_minutes'])
        if retained.available(record, active, automatic='/observations/rows/' in path,
                              turn=view.hot['tracking']['turn'] + 1, minute=after['world']['elapsed_minutes']) is None:
            raise ValueError('没有唯一可回忆的经历')
        item = strengthen(record, turn=view.hot['tracking']['turn'] + 1,
                          minute=after['world']['elapsed_minutes'])
        if item is None:
            raise ValueError('没有唯一可回忆的经历')
        edits[path] = item
    return edits
