"""Branch-local lifetimes. Only explicitly managed facts can be collected."""

from collections import defaultdict
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


Key = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')]
Detail = Annotated[str, Field(pattern=r'^[^\r\n\t]*\S[^\r\n\t]*$', max_length=160)]
DETAIL_LIMIT = 24
Details = Annotated[dict[Key, Detail], Field(max_length=DETAIL_LIMIT)]
Positive = Annotated[int, Field(gt=0)]
Count = Annotated[int, Field(ge=0)]


class DetailEdits(RootModel[dict[Key, Detail | None]]):
    def apply(self, target):
        for key, text in self.root.items():
            if text is None:
                target.pop(key, None)
            else:
                target[key] = text


class Lifecycle(Strict):
    policy: Literal['permanent', 'temporary', 'idle', 'scoped']
    turns: Positive | None = None
    minutes: Positive | None = None
    scope: Key | None = None

    @model_validator(mode='after')
    def check_policy(self):
        if bool(self.turns or self.minutes) != (self.policy in ('temporary', 'idle')):
            raise ValueError('仅 temporary 和 idle 需要 turns 或 minutes')
        if bool(self.scope) != (self.policy == 'scoped'):
            raise ValueError('仅 scoped 需要 scope')
        return self


class EdgeLife(Lifecycle):
    action: Literal['detach', 'delete'] = 'detach'


class Residue(Strict):
    scene: Key
    key: Key
    text: Detail


class EntityLife(Lifecycle):
    action: Literal['delete', 'demote', 'summarize'] = 'delete'
    detail: Residue | None = None

    @model_validator(mode='after')
    def check_detail(self):
        if (self.action != 'delete') != bool(self.detail) or (self.detail and self.policy == 'permanent'):
            raise ValueError('只有可回收实体的 demote/summarize 需指定 detail')
        return self


class Stamp(Strict):
    created_turn: Count
    created_minute: Count
    active_turn: Count
    active_minute: Count
    ended: bool = False


class Tracking(Strict):
    turn: Count = 0
    stamps: dict[str, Stamp] = {}


def extensions(state):
    yield 'world', state['world']['extensions']
    for group, prefix in [('items', 'item'), ('characters', 'character'),
                          ('relationships', 'relationship'), ('scenes', 'scene')]:
        for key, obj in state[group].items():
            yield f'{prefix}:{key}', obj['extensions']
            if group == 'characters' and obj.get('intimacy'):
                yield f'intimacy:{key}', obj['intimacy']['extensions']


def records(state):
    for prefix, entries in [('node', state['graph']['nodes']), ('edge', state['graph']['edges']),
                            ('item', state['items'])]:
        for key, entry in entries.items():
            yield f'{prefix}:{key}', entries, key
    for owner, entries in extensions(state):
        for key in entries:
            yield f'ext:{owner}:{key}', entries, key


def sync(state):
    """Initialize imported/new facts and prune clocks of removed facts, including visitors."""
    clock = state['tracking']
    turn, now = clock['turn'], state['world']['elapsed_minutes']
    stamps = {}
    for ref, entries, key in records(state):
        life = entries[key].get('lifecycle')
        if not life or life['policy'] == 'permanent':
            continue
        if life.get('detail') and life['detail']['scene'] not in state['scenes']:
            raise ValueError(f'{ref} 降级场景不存在')
        stamp = clock['stamps'].get(ref)
        if stamp is None:
            stamp = dict(created_turn=turn, created_minute=now, active_turn=turn, active_minute=now, ended=False)
        if not (stamp['created_turn'] <= stamp['active_turn'] <= turn and
                stamp['created_minute'] <= stamp['active_minute'] <= now):
            raise ValueError(f'{ref} 生命周期时钟无效')
        stamps[ref] = stamp
    clock['stamps'] = stamps


def update(previous, state, request):
    clock = state['tracking']
    if not clock['stamps'] and not request.touch:
        return
    now = state['world']['elapsed_minutes']
    touched = set(request.touch)
    old = {ref: entries[key] for ref, entries, key in records(previous)}
    current = {ref: entries[key] for ref, entries, key in records(state)}
    unknown = touched - current.keys()
    if unknown:
        raise ValueError(f'未知互动对象：{sorted(unknown)}')
    for ref, entry in current.items():
        before = old.get(ref)
        changed = before != entry
        if changed and before and ref.startswith('item:'):
            # Automatic extension countdowns don't constitute interaction with an item.
            edits = request.changes.get('items', {}).get(ref[5:], {})
            changed = 'extensions' in edits or any(before[k] != v for k, v in entry.items() if k != 'extensions')
        if changed:
            touched.add(ref)
            if ref.startswith('edge:') and entry['enabled']:
                touched.update((entry['source'], entry['target']))
        if before and before.get('lifecycle') != entry.get('lifecycle'):
            clock['stamps'].pop(ref, None)
    for who, person in state['characters'].items():
        prior = previous['characters'][who]
        for field in ('inventory', 'hands'):
            a, b = prior[field], person[field]
            if field == 'hands':
                a, b = a.values(), b.values()
            touched.update(f'item:{key}' for key in set(a) ^ set(b) if key is not None)
    sync(state)
    for ref, stamp in clock['stamps'].items():
        if ref in touched:
            stamp.update(active_turn=clock['turn'], active_minute=now)
        if current[ref]['lifecycle']['scope'] in request.end_scopes:
            stamp['ended'] = True


def deadline(life, stamp, unit):
    duration = life[unit + 's']
    if duration is not None:
        base = 'active' if life['policy'] == 'idle' else 'created'
        return stamp[f'{base}_{unit}'] + duration


def due(state):
    clock = state['tracking']
    for ref, entries, key in records(state):
        stamp = clock['stamps'].get(ref)
        if not stamp:
            continue
        life = entries[key]['lifecycle']
        if stamp['ended']:
            yield ref, 'scope'
            continue
        for unit, value in [('turn', clock['turn']), ('minute', state['world']['elapsed_minutes'])]:
            end = deadline(life, stamp, unit)
            if end is not None and value >= end:
                yield ref, unit + 's'
                break


def protected(state, candidates):
    """Trace dependencies from surviving facts. A dead cycle cannot root itself."""
    live = set()
    links = defaultdict(set)
    graph = state['graph']
    for prefix, group in [('item', state['items']), ('node', graph['nodes'])]:
        live.update(f'{prefix}:{key}' for key in group if f'{prefix}:{key}' not in candidates)
    for person in state['characters'].values():
        live.update('item:' + key for key in person['inventory'])
    for visitor in state['visitors'].values():
        live.update('item:' + key for key in visitor['brought_items'])
    for entry in state['pending']:
        task = entry['task']
        if task['kind'] == 'temperature':
            live.add('item:' + task['target'])
    live.update(rule['source'] for rule in graph['rules'].values())
    for key, item in state['items'].items():
        loc = item['location']
        if loc and loc['target'] and loc['relation'] != 'near':
            child, parent = 'item:' + key, 'item:' + loc['target']
            links[child].add(parent)
            if loc['relation'] == 'inside':
                links[parent].add(child)
    for owner, entries in extensions(state):
        for entry in entries.values():
            if entry.get('type') == 'core.ItemRef':
                links[owner].add('item:' + entry['value'])
    for edge in graph['edges'].values():
        if edge['enabled'] and edge['strength'] == 'strong':
            links[edge['source']].add(edge['target'])
    live.update(links.keys() - candidates)
    stack = list(live)
    while stack:
        for dest in links.get(stack.pop(), ()):
            if dest not in live:
                live.add(dest)
                stack.append(dest)
    return live & candidates


def collect(state):
    """Run on a private, validated snapshot. Never borrow roots from another branch."""
    reasons = dict(due(state)) if state['tracking']['stamps'] else {}
    removed, kept = {}, {}
    if not reasons:
        return {'removed': removed, 'protected': kept}
    entities = {}
    for ref, entries, key in list(records(state)):
        if ref not in reasons:
            continue
        if ref.startswith(('edge:', 'ext:')):
            del entries[key]
            removed[ref] = reasons[ref]
        else:
            entities[ref] = entries, key
    candidates = set(entities)
    kept.update(dict.fromkeys(protected(state, candidates), 'reference'))
    # Reserve bounded detail slots before deleting anything. Refuse to overwrite
    # a newer observation, and keep dependencies of deferred objects alive.
    reserved = {}
    for ref in sorted(candidates - kept.keys()):
        entries, key = entities[ref]
        detail = entries[key]['lifecycle']['detail']
        if not detail:
            continue
        room, name, text = detail['scene'], detail['key'], detail['text']
        if room not in reserved:
            reserved[room] = state['scenes'][room]['details'].copy()
        slots = reserved[room]
        if (name in slots and slots[name] != text) or (name not in slots and len(slots) >= DETAIL_LIMIT):
            kept[ref] = 'detail_conflict'
        else:
            slots[name] = text
    if 'detail_conflict' in kept.values():
        kept.update(dict.fromkeys(protected(state, candidates - kept.keys()), 'reference'))
    dead = candidates - kept.keys()
    # 'near' is descriptive, not containment. Losing the landmark leaves the
    # surviving item in the same room, without a dangling placement reference.
    if any(ref.startswith('item:') for ref in dead):
        from scenes import item_rooms
        positions = item_rooms(state)
        for key, item in state['items'].items():
            loc = item['location']
            if loc and loc['relation'] == 'near' and loc['target'] and 'item:' + loc['target'] in dead:
                item['location'] = {'scene': positions[key], 'anchor': None, 'target': None, 'relation': 'at'}
    for ref in sorted(dead):
        entries, key = entities[ref]
        life = entries.pop(key)['lifecycle']
        detail = life['detail']
        if detail:
            room = state['scenes'][detail['scene']]
            room['details'][detail['key']] = detail['text']
            room['last_updated'] = state['world']['elapsed_minutes']
        removed[ref] = reasons[ref] + ':' + life['action']
    edges = state['graph']['edges']
    for key, edge in list(edges.items()):
        if edge['source'] in dead or edge['target'] in dead:
            del edges[key]
            removed['edge:' + key] = 'endpoint'
    sync(state)
    return {'removed': removed, 'protected': kept}
