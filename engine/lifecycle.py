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
DETAIL_LENGTH = 160
Detail = Annotated[str, Field(pattern=r'^[^\r\n\t]*\S[^\r\n\t]*$', max_length=DETAIL_LENGTH)]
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


class Group(Strict):
    name: str
    text: Detail
    count: Positive
    revision: Positive

    def render(self):
        return f'{self.text}（剩余{self.count}件）'


def _building(state):
    config = state.get('resources', {}).get('building')
    if not isinstance(config, dict) or config.get('enabled') is not True:
        return None
    if rt := state.get('evolution'):
        from evolution import layer
        if layer(rt)['space'] != 'native':
            return None
    return config


def _write_group(state, scene, key, group, count):
    # Keep the revision high-water mark even after the last member is gone.
    building = state['resources'].setdefault('building', {})
    groups = building.setdefault('groups', {})
    slot = f'{scene}.{key}'
    details = state['scenes'][scene]['details']
    previous = groups.get(slot, {}).get('revision', 0)
    revision = building['group_revision'] = max(building.get('group_revision', 0), previous) + 1
    if count:
        group.count, group.revision = count, revision
        groups[slot] = group.model_dump()
        details[key] = group.render()
    else:
        del groups[slot], details[key]


def take_detail(state, scene, key, revision=None):
    """Consume one public source on the caller's private snapshot; return its base text."""
    room = state['scenes'].get(scene)
    if not room or key not in room['details']:
        raise ValueError('晋升背景不存在或已核销')
    text = room['details'][key]
    slot = f'{scene}.{key}'
    groups = (state.get('resources', {}).get('building') or {}).get('groups', {})
    if slot in groups:
        if _building(state) is None:
            raise ValueError('本档未启用集合晋升')
        group = Group.model_validate(groups[slot])
        if type(revision) is not int or revision != group.revision:
            raise ValueError('集合修订号缺失或过期')
        if text != group.render():
            raise ValueError('集合背景与清单不一致')
        text = group.text
        _write_group(state, scene, key, group, group.count - 1)
    else:
        if revision is not None:
            raise ValueError('没有可核销的集合清单')
        del room['details'][key]
    room['last_updated'] = state['world']['elapsed_minutes']
    return text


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


def public_placement(item, scene):
    # Match ObserverContext: resolving a carrier/parent's room is not visibility.
    loc = item.get('location') or {}
    return (loc.get('scene') == scene and not loc.get('target') and
            loc.get('relation') in ('at', 'on', 'near'))


def invalidate_placements(items, moved, edits):
    """Revoke inherited residues, including those attached to a moved landmark."""
    if not moved:
        return
    children = defaultdict(list)
    for key, item in items.items():
        target = (item.get('location') or {}).get('target')
        if target:
            children[target].append(key)
    stack = list(moved)
    seen = set()
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        item = items[key]
        if (item.get('lifecycle') or {}).get('detail') and 'lifecycle' not in edits.get(key, {}):
            item['lifecycle'] = None  # Dropping just the detail would default to deletion.
        stack.extend(children.get(key, ()))


def sync(state):
    """Initialize imported/new facts and prune clocks of removed facts, including visitors."""
    clock = state['tracking']
    turn, now = clock['turn'], state['world']['elapsed_minutes']
    stamps = {}
    for ref, entries, key in records(state):
        life = entries[key].get('lifecycle')
        if not life or life['policy'] == 'permanent':
            continue
        stamp = clock['stamps'].get(ref)
        if life.get('detail') and life['detail']['scene'] not in state['scenes']:
            # A tracked legacy item can have a stale target. Defer it to the GC diagnostic.
            if stamp is None or not ref.startswith('item:'):
                raise ValueError(f'{ref} 降级场景不存在')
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


def _reserve_member(building, slot, pending, current, name, text):
    if slot in building.get('sources', {}):
        return None
    group = pending.get(slot)
    groups = building.get('groups', {})
    if group is None and slot in groups:
        group = Group.model_validate(groups[slot])
        if current != group.render():
            return None
    if group is None:
        # Never infer a balance from legacy text, even an exact match.
        if current is not None:
            return None
        group = Group(name=name, text=text, count=1, revision=1)
    elif (group.name, group.text) == (name, text):
        group = group.model_copy(update={'count': group.count + 1})
    else:
        return None
    rendered = group.render()
    if len(rendered) > DETAIL_LENGTH:
        return None
    pending[slot] = group
    return rendered


def _reserve_details(state, entities, kept):
    """Reserve space optimistically. A second protection pass may still save members."""
    building = _building(state)
    groups = building.get('groups', {}) if building else {}
    reserved, additions = {}, {}
    for ref in sorted(entities.keys() - kept.keys()):
        entries, key = entities[ref]
        entry = entries[key]
        life = entry['lifecycle']
        detail = life['detail']
        if not detail:
            continue
        scene, name, text = detail['scene'], detail['key'], detail['text']
        slot = f'{scene}.{name}'
        if scene not in reserved:
            reserved[scene] = state['scenes'][scene]['details'].copy()
        slots = reserved[scene]
        if name not in slots and len(slots) >= DETAIL_LIMIT:
            text = None
        elif building is not None and ref.startswith('item:') and life['action'] == 'summarize':
            text = _reserve_member(building, slot, additions, slots.get(name), entry['name'], text)
        elif slot in groups or slot in additions or (name in slots and slots[name] != text):
            text = None
        if text is None:
            kept[ref] = 'detail_conflict'
        else:
            slots[name] = text
    return additions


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
    for ref, (entries, key) in entities.items():
        detail = entries[key]['lifecycle']['detail']
        if ref.startswith('item:') and detail and (positions[key] != detail['scene'] or
                                                   not public_placement(entries[key], detail['scene'])):
            kept[ref] = 'detail_location'
    kept.update(dict.fromkeys(protected(state, candidates - kept.keys(), positions, relations=relations), 'reference'))
    additions = _reserve_details(state, entities, kept)
    if 'detail_conflict' in kept.values():
        remaining = candidates - kept.keys()
        kept.update(dict.fromkeys(protected(state, remaining, positions, relations=relations), 'reference'))
    dead = candidates - kept.keys()
    if relations and dead and request is not None:
        relation_constraints.check_gc(previous, state, request, plan, relations, dead)
    # 'near' is descriptive, not containment. Losing the landmark leaves the
    # surviving item in the same room, without a dangling placement reference.
    if any(ref.startswith('item:') for ref in dead):
        detached = set()
        for key, item in state['items'].items():
            loc = item['location']
            if loc and loc['relation'] == 'near' and loc['target'] and 'item:' + loc['target'] in dead:
                item['location'] = {'scene': positions[key], 'anchor': None, 'target': None, 'relation': 'at'}
                detached.add(key)
        invalidate_placements(state['items'], detached, {})
    counts = defaultdict(int)
    for ref in sorted(dead):
        if ref in children:
            del state['graph']['nodes'][ref[5:]]
            removed[ref] = 'cascade'
            continue
        entries, key = entities[ref]
        life = entries.pop(key)['lifecycle']
        detail = life['detail']
        if detail:
            scene, name = detail['scene'], detail['key']
            room = state['scenes'][scene]
            if f'{scene}.{name}' in additions:
                counts[scene, name] += 1
            else:
                room['details'][name] = detail['text']
            room['last_updated'] = state['world']['elapsed_minutes']
        removed[ref] = reasons[ref] + ':' + life['action']
    for (scene, name), count in counts.items():
        slot = f'{scene}.{name}'
        prior = state['resources']['building'].get('groups', {}).get(slot, {})
        _write_group(state, scene, name, additions[slot], prior.get('count', 0) + count)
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
