"""Visual recognition from local, observable properties, never identity or display labels."""

from collections import Counter
from unicodedata import normalize

from observation import ObserverContext, local_scene


def policy(state):
    import setting

    # A legacy snapshot without a catalog cannot opt in via today's template.
    catalog = state.get('resources', {}).get('catalog')
    if not catalog or not ('casting' in catalog or setting._index('Story', catalog)):
        return None
    return setting.pinned_story(state).recognition


def _key(value):
    return ' '.join(normalize('NFC', value).casefold().split())


def _text(ctx, owner, audience):
    return {p.key: value for p, value in ctx.visible(owner)
            if p.audience == audience and p.type == 'core.Text' and isinstance(value, str)}


def _distinct(ctx, kind, keys):
    values = {}
    for key in keys:
        value = _text(ctx, kind + ':' + key, 'observable').get('visual_mark')
        if value and (feature := _key(value)):
            values[key] = feature
    counts = Counter(values.values())
    return {key: value for key, value in values.items() if counts[value] == 1}


def visible(state, who, surroundings):
    """Only direct local sight. Never include borrowed feeds, hidden contents or other inventories."""
    person = state['characters'][who]
    room = local_scene(person)
    limits = state['components'].get('character:' + who, {}).get('play.SensoryDeprivation', {})
    if not room or 'cognition.Memory' not in person['capabilities'] or limits.get('sight', 'open') != 'open':
        return {}, {}
    ctx = ObserverContext(state, who)
    people = _distinct(ctx, 'character', ctx.people_by_room[room].keys() - {who})
    cues = {}
    if surroundings:
        objects = _distinct(ctx, 'item', ctx.items_by_room[room])
        if objects:
            cues['item/1'] = sorted(objects.values())
        place = _distinct(ctx, 'scene', [room])
        if place:
            cues['place/1'] = [place[room]]
    return people, cues


def marks(state, who):
    return visible(state, who, False)[0]


def handled_item(state, who, item):
    """The receipt grants access to this object at handoff, never to its contents."""
    from properties import properties

    limits = state['components'].get('character:' + who, {}).get('play.SensoryDeprivation', {})
    if limits.get('sight', 'open') != 'open':
        return '一件物品', None
    mark = next((_key(p.value) for p in properties(state, 'item:' + item)
                 if p.key == 'visual_mark' and p.type == 'core.Text' and p.audience == 'observable'
                 and p.importance != 'none'), None)
    return state['items'][item]['name'], mark


def topics(config, words):
    if not config or not words:
        return []
    text = _key(words)
    return sorted({term for word in config.topics if (term := _key(word)) and term in text})


def address(state, who, feature):
    """A self-only pair of structured observations, not an alias lookup by world ID."""
    ctx = ObserverContext(state, who)
    values = _text(ctx, ctx.me, 'self')
    names = {values.get('address_name_' + key.removeprefix('address_mark_'))
             for key, value in values.items() if key.startswith('address_mark_') and _key(value) == feature}
    return names.pop() if len(names) == 1 else None
