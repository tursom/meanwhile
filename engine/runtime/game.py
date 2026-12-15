"""Actor-local records in the same immutable CAS tree as the world transaction."""

import cas


MANIFEST = '@scope/manifest'
FORMAT = 'meanwhile.scopes/1'


def _prefix(state, who):
    generation = state['generations'].get('character:' + who)
    if type(generation) is not int or generation < 1:
        raise ValueError('角色作用域代次无效')
    return f'@scope/actors/{who}/{generation}/episodes/'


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


def memories(view, who, limit):
    from domains.experience import project

    if (type(limit) is not int or not 1 <= limit <= 100 or not isinstance(who, str)
            or '/' in who or view.get('characters/' + who) is None):
        raise ValueError('人物或回忆数量无效')
    result = []
    for _, record in _records(view, who):
        item = project(record, turn=view.hot['tracking']['turn'], minute=view.now)
        if item is not None:
            result.append(item)
            if len(result) == limit:
                break
    return result[::-1]


def _records(view, who):
    prefix = _prefix(view.hot, who)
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
        item = strengthen(record, turn=view.hot['tracking']['turn'] + 1,
                          minute=after['world']['elapsed_minutes'])
        if item is None:
            raise ValueError('没有唯一可回忆的经历')
        edits[path] = item
    return edits


def upgrade(db, old_hot, parent_new_hot):
    """Offline import only. Read the actual parent, not the previous node by ID."""
    store = cas.Store(db)
    root = old_hot['$blocks']
    parent = parent_new_hot['$blocks'] if parent_new_hot else None
    edits = {path: None for path, _ in store.items(root, '@memory/')}
    if parent:
        if store.get(parent, MANIFEST) != FORMAT:
            raise ValueError('上级节点尚未迁移')
        edits.update(store.items(parent, '@scope/actors/'))
    edits[MANIFEST] = FORMAT
    for path, key in store.items(root, '@order/'):
        seq, event = store.get(root, 'events/' + key)
        if path != f'@order/{seq:020}':
            raise ValueError('事件序号不一致')
        old = store.get(parent, 'events/' + key) if parent else None
        if old != [seq, event]:
            capture(edits, old_hot, key, seq, event, imported=True,
                    previous=old[1] if old and old[0] == seq else None)
    return {**old_hot, '$blocks': store.update(root, edits)}
