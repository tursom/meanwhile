"""Branch-local lifetimes. Only explicitly managed facts can be collected."""

from collections import defaultdict
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

import composition
from type_system.values import reference_target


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
    expiry: dict[str, dict[str, Positive]] = {}


@dataclass(frozen=True)
class Clock:
    turn: int
    minute: int

    @classmethod
    def read(cls, state):
        return cls(state['tracking']['turn'], state['world']['elapsed_minutes'])

    def reached(self, unit, end):
        return end is not None and getattr(self, unit) >= end


def extensions(state):
    yield 'world', state['world']['extensions']
    for group, prefix in [('items', 'item'), ('characters', 'character'),
                          ('relationships', 'relationship'), ('scenes', 'scene')]:
        for key, obj in state[group].items():
            yield f'{prefix}:{key}', obj['extensions']
            if group == 'characters' and obj.get('intimacy') and 'extensions' in obj['intimacy']:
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
            a, b = prior.get(field, {}), person.get(field, {})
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
    now = Clock.read(state)
    for ref, entries, key in records(state):
        stamp = clock['stamps'].get(ref)
        if not stamp:
            continue
        life = entries[key]['lifecycle']
        if stamp['ended']:
            yield ref, 'scope'
            continue
        for unit in ('turn', 'minute'):
            if now.reached(unit, deadline(life, stamp, unit)):
                yield ref, unit + 's'
                break


def _item_references(state):
    definitions, graph = state['definitions'], state['graph']
    properties = definitions['properties']
    for owner, entries in extensions(state):
        for entry in entries.values():
            field = properties[entry['property']] if 'property' in entry else entry
            if reference_target(definitions, field['type']) == 'items':
                yield owner, entry['value']
    for owner, attached in state['components'].items():
        for name, values in attached.items():
            for alias, prop in definitions['components'][name]['properties'].items():
                if reference_target(definitions, properties[prop]['type']) == 'items':
                    yield owner, values[alias]
    for kind in ('node', 'edge'):
        for key, obj in graph[kind + 's'].items():
            if kind == 'edge' and obj['type'] == composition.HAS_PART:
                continue
            fields = graph[kind + '_types'][obj['type']]['fields']
            for alias, field in fields.items():
                if reference_target(definitions, field['type']) == 'items':
                    yield f'{kind}:{key}', obj['properties'][alias]


def protected(state, candidates, positions=None, *, relations=None):
    """Trace dependencies from surviving facts. A dead cycle cannot root itself."""
    if positions is None:
        from scenes import item_rooms
        positions = item_rooms(state)
    live = set()
    if 'author' in state:
        from authoring import pinned
        live.update(pinned(state))
    links = defaultdict(set)
    waiting = defaultdict(list)
    if relations is not None:
        live.update(relations.pinned)
        relations.deps.protect(candidates, links)
        # Implicit descendants have no independent deadline. Restore each
        # when all the potential causes of its deletion have been retained.
        for child, causes in relations.parents.items():
            missing = causes & candidates
            if not missing:
                live.add(child)
            for cause in missing:
                waiting[cause].append((child, missing))
    graph = state['graph']
    for prefix, group in [('item', state['items']), ('node', graph['nodes'])]:
        live.update(f'{prefix}:{key}' for key in group if f'{prefix}:{key}' not in candidates)
    for person in state['characters'].values():
        live.update('item:' + key for key in person.get('inventory', ()))
    for visitor in state['visitors'].values():
        live.update('item:' + key for key in visitor['brought_items'])
    for entry in state['pending']:
        task = entry['task']
        if task['kind'] == 'temperature':
            live.add('item:' + task['target'])
    live.update(rule['source'] for rule in graph['rules'].values())
    for key, item in state['items'].items():
        loc = item['location']
        # A 'near' landmark can only be detached if there is a room to fall back to.
        if loc and loc['target'] and (loc['relation'] != 'near' or positions[key] is None):
            child, parent = 'item:' + key, 'item:' + loc['target']
            links[child].add(parent)
            if loc['relation'] == 'inside':
                links[parent].add(child)
    for owner, item in _item_references(state):
        links[owner].add('item:' + item)
    # Edge properties (including attached components) survive only if both
    # endpoints survive. A weak edge must not root its own expired endpoint.
    for key, edge in graph['edges'].items():
        if edge['type'] == composition.HAS_PART:
            # Either surviving endpoint keeps the whole tree. An unrooted tree
            # cannot protect itself, even through strong interior references.
            links[edge['source']].add(edge['target'])
            links[edge['target']].add(edge['source'])
            continue
        if edge['enabled'] and edge['strength'] == 'strong':
            links[edge['source']].add(edge['target'])
        ref = 'edge:' + key
        if ref in links:
            missing = {edge['source'], edge['target']} & candidates
            if not missing:
                live.add(ref)
            for endpoint in missing:
                waiting[endpoint].append((ref, missing))
    live.update(ref for ref in links if ref not in candidates and not ref.startswith('edge:'))
    stack = list(live)
    while stack:
        source = stack.pop()
        for ref, missing in waiting.get(source, ()):
            missing.remove(source)
            if not missing and ref not in live:
                live.add(ref)
                stack.append(ref)
        for dest in links.get(source, ()):
            if dest not in live:
                live.add(dest)
                stack.append(dest)
    return live & candidates


def collect(state, *, previous=None, request=None, plan=None):
    """Run on a private, validated snapshot. Never borrow roots from another branch."""
    reasons = dict(due(state)) if state['tracking']['stamps'] else {}
    removed, kept = {}, {}
    if not reasons:
        return {'removed': removed, 'protected': kept}
    if 'author' in state:
        from authoring import pinned
        for ref in reasons.keys() & pinned(state):
            kept[ref] = 'author'
            del reasons[ref]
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
    children = set(composition.descendants(state['graph'], candidates))
    candidates.update(children)
    relations = None
    if candidates and state['rewrites'].get('constraints'):
        import relation_constraints
        relations = relation_constraints.gc_dependencies(state, candidates)
        children.update(relations.parents)
        candidates.update(children)
    from scenes import item_rooms
    positions = item_rooms(state)
    kept.update(dict.fromkeys(protected(state, candidates, positions, relations=relations), 'reference'))
    # Reserve bounded detail slots before deleting anything. Refuse to overwrite
    # a newer observation, and keep dependencies of deferred objects alive.
    reserved = {}
    for ref in sorted(entities.keys() - kept.keys()):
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
        remaining = candidates - kept.keys()
        kept.update(dict.fromkeys(protected(state, remaining, positions, relations=relations), 'reference'))
    dead = candidates - kept.keys()
    if relations and dead and request is not None:
        relation_constraints.check_gc(previous, state, request, plan, relations, dead)
    # 'near' is descriptive, not containment. Losing the landmark leaves the
    # surviving item in the same room, without a dangling placement reference.
    if any(ref.startswith('item:') for ref in dead):
        for key, item in state['items'].items():
            loc = item['location']
            if loc and loc['relation'] == 'near' and loc['target'] and 'item:' + loc['target'] in dead:
                item['location'] = {'scene': positions[key], 'anchor': None, 'target': None, 'relation': 'at'}
    for ref in sorted(dead):
        if ref in children:
            del state['graph']['nodes'][ref[5:]]
            removed[ref] = 'cascade'
            continue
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
    # Minute-interval simulations may run several sweeps on the same snapshot.
    from type_modules import remove_orphans
    import timers
    remove_orphans(state)
    timers.prune(state)
    sync(state)
    return {'removed': removed, 'protected': kept}
