"""Branch-local lifetimes. Only explicitly managed facts can be collected."""

import json
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

import composition
from type_system.values import reference_target


def _run(op, **data):
    from meanwhile_native import lifecycle
    return json.loads(lifecycle(json.dumps(dict(op=op, **data), ensure_ascii=False,
                                          allow_nan=False, separators=(',', ':'))))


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
        from domains.evolution import layer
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
    declared = [key for key, edit in edits.items() if edit and 'lifecycle' in edit]
    for key in _run('invalidate', items=_placements(items), moved=list(moved), declared=declared):
        items[key]['lifecycle'] = None


def _placements(items):
    return {key: dict(location=item.get('location'), lifecycle=item.get('lifecycle'), name=item.get('name'))
            for key, item in items.items()}


def _clock(state):
    return dict(turn=state['tracking']['turn'], minute=state['world']['elapsed_minutes'],
                stamps=state['tracking']['stamps'])


def _lives(state):
    return {ref: life for ref, entries, key in records(state) if (life := entries[key].get('lifecycle'))}


def sync(state):
    """Initialize imported/new facts and prune clocks of removed facts, including visitors."""
    lives = _lives(state)
    state['tracking']['stamps'] = _run('sync', **_clock(state), lives=lives, scenes=list(state['scenes'])) if lives else {}


def _holdings(state):
    return {who: {key: person.get(key) for key in ('inventory', 'hands')}
            for who, person in state['characters'].items()}


def update(previous, state, request):
    clock = state['tracking']
    if not clock['stamps'] and not request.touch:
        return
    clock['stamps'] = _run('update', **_clock(state), scenes=list(state['scenes']),
                           old={ref: entries[key] for ref, entries, key in records(previous)},
                           current={ref: entries[key] for ref, entries, key in records(state)},
                           touch=list(request.touch), end_scopes=list(request.end_scopes),
                           edits={key: dict.fromkeys(edit or {}) for key, edit in request.changes.get('items', {}).items()},
                           prior=_holdings(previous), people=_holdings(state))


def deadline(life, stamp, unit):
    return _run('deadline', life=life, stamp=stamp, unit=unit)


def due(state):
    lives = _lives(state)
    reasons = _run('due', **_clock(state), lives=lives)
    for ref in lives:
        if ref in reasons:
            yield ref, reasons[ref]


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


def _pinned(state):
    if 'author' in state:
        from authoring import pinned
        return pinned(state)
    return set()


def _dependencies(state, candidates, positions, relations):
    constraints = None
    if relations is not None:
        deps = relations.deps
        constraints = dict(pinned=list(relations.pinned),
                           parents={k: list(v) for k, v in relations.parents.items()},
                           cascade={k: list(v) for k, v in deps.cascade.items()},
                           restrict={k: list(v) for k, v in deps.restrict.items()},
                           minimum=[(owner, minimum, neighbors)
                                    for (_, _, owner, minimum), neighbors in deps.minimum.items()])
    graph = state['graph']
    return dict(candidates=list(candidates), positions=positions, pinned=list(_pinned(state)),
                relations=constraints, has_part=composition.HAS_PART,
                nodes=list(graph['nodes']), edges=graph['edges'], items=_placements(state['items']),
                references=list(_item_references(state)), sources=[r['source'] for r in graph['rules'].values()],
                tasks=[e['task'] for e in state['pending']],
                inventories=[p.get('inventory', ()) for p in state['characters'].values()],
                brought=[v['brought_items'] for v in state['visitors'].values()])


def protected(state, candidates, positions=None, *, relations=None):
    """Trace dependencies from surviving facts. A dead cycle cannot root itself."""
    if positions is None:
        from scenes import item_rooms
        positions = item_rooms(state)
    return set(_run('protect', **_dependencies(state, candidates, positions, relations)))


def collect(state, *, previous=None, request=None, plan=None):
    """Run on a private, validated snapshot. Never borrow roots from another branch."""
    reasons = dict(due(state)) if state['tracking']['stamps'] else {}
    if not reasons:
        return {'removed': {}, 'protected': {}}
    phase = _run('prepare', reasons=reasons, pinned=list(_pinned(state)),
                 mounts=[('edge:' + key, edge['source'], edge['target'])
                         for key, edge in composition.mounts(state['graph'])])
    removed, kept = phase['removed'], phase['protected']
    if removed:
        for ref, entries, key in list(records(state)):
            if ref in removed:
                del entries[key]
    children = set(phase['children'])
    candidates = children.union(phase['entities'])
    relations = None
    if candidates and state['rewrites'].get('constraints'):
        import relation_constraints
        relations = relation_constraints.gc_dependencies(state, candidates)
        children.update(relations.parents)
        candidates.update(children)
    from scenes import item_rooms
    positions = item_rooms(state)
    building = _building(state)
    if building is not None:
        building = dict(groups=building.get('groups', {}), sources=dict.fromkeys(building.get('sources', {})))
    sweep = _run('collect', **_dependencies(state, candidates, positions, relations),
                 lives=_lives(state), reasons=reasons, children=list(children),
                 entities=phase['entities'], building=building,
                 details={k: room['details'] for k, room in state['scenes'].items()},
                 detail_limit=DETAIL_LIMIT, detail_length=DETAIL_LENGTH)
    for slot in sweep['checked']:
        Group.model_validate(building['groups'][slot])
    dead = set(sweep['dead'])
    if relations and dead and request is not None:
        relation_constraints.check_gc(previous, state, request, plan, relations, dead)
    for key in sweep['detached']:
        state['items'][key]['location'] = dict(scene=positions[key], anchor=None, target=None, relation='at')
    for key in sweep['revoke']:
        state['items'][key]['lifecycle'] = None
    for ref in sweep['removed']:
        kind, key = ref.split(':', 1)
        entries = state['items'] if kind == 'item' else state['graph'][kind + 's']
        del entries[key]
    for detail in sweep['details']:
        room = state['scenes'][detail['scene']]
        room['details'][detail['key']] = detail['text']
        room['last_updated'] = state['world']['elapsed_minutes']
    for scene, name, data in sweep['groups']:
        _write_group(state, scene, name, Group(**data, revision=1), data['count'])
        state['scenes'][scene]['last_updated'] = state['world']['elapsed_minutes']
    removed.update(sweep['removed'])
    kept.update(sweep['protected'])
    # Minute-interval simulations may run several sweeps on the same snapshot.
    from type_modules import remove_orphans
    import timers
    remove_orphans(state)
    timers.prune(state)
    sync(state)
    return {'removed': removed, 'protected': kept}
