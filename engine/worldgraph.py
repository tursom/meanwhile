"""Typed, branch-local graph declarations and transient NetworkX projections."""

from collections import defaultdict
from copy import deepcopy
from functools import cached_property
from heapq import heappop, heappush
from itertools import count
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

import composition
from domains import lifecycle
from domains.lifecycle import EdgeLife, EntityLife, Key
from property_types import Importance, Audience, Label, Unit
from type_system.graph import EDGES, NODES, edge_types, node_types
from type_system.registry import PropertyLife, Qualified
from type_system.values import resolve_value, validate_value, capabilities, adjust_value


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


LocalKind = Annotated[str, Field(pattern=r'^graph\.[A-Z][A-Za-z0-9]{0,47}$')]
Text = Annotated[str, Field(pattern=r'\S', max_length=256)]
Transmission = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Threshold = Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]
Value = Text | int | bool
Values = Annotated[dict[Key, Value], Field(max_length=24)]
PropertyRef = Annotated[str, Field(pattern=r'^(node|edge):[a-z][a-z0-9_-]{0,47}$')]
Delta = Annotated[dict[Literal['increase', 'decrease'], lifecycle.Positive], Field(min_length=1, max_length=1)]
PropertyEdits = Annotated[dict[Key, Value | Delta], Field(
    min_length=1, max_length=24, json_schema_extra={'additionalProperties': False})]


class GraphField(Strict):
    type: Qualified
    lifecycle: PropertyLife | None = Field(default=None, exclude_if=lambda value: value is None)
    label: Label
    importance: Importance
    unit: Unit | None = None


class EdgeField(GraphField):
    audience: Audience = Field(json_schema_extra={'not': {'const': 'self'}})

    @model_validator(mode='after')
    def check_audience(self):
        if self.audience == 'self':
            raise ValueError('图属性不支持 self')
        return self


class NodeField(GraphField):
    audience: Literal['hidden', 'public', 'observable', 'self']


class LocalNodeField(GraphField):
    audience: Literal['hidden', 'public', 'observable']


class NodeType(Strict):
    fields: dict[Key, NodeField] = Field(default_factory=dict, max_length=24)


class LocalNodeType(Strict):
    fields: dict[Key, LocalNodeField] = Field(default_factory=dict, max_length=24)


class EdgeType(Strict):
    fields: dict[Key, EdgeField] = Field(default_factory=dict, max_length=24)
    source: Qualified
    target: Qualified
    unique: bool = True
    allow_self: bool = False


class Fact(Strict):
    type: Qualified
    properties: Values = {}


class Node(Fact):
    lifecycle: EntityLife | None = None


class Edge(Fact):
    lifecycle: EdgeLife | None = None
    strength: Literal['strong', 'weak'] = 'weak'
    source: Text
    target: Text
    cost: int = Field(default=1, ge=1, le=10000)
    enabled: bool = True
    transmittance: Transmission = 1.0


class Projection(Strict):
    edges: list[Qualified] = Field(min_length=1, max_length=32)
    direction: Literal['forward', 'reverse', 'both'] = 'forward'
    passage: Literal['movement', 'sound', 'smell'] = 'movement'
    min_intensity: Threshold = 0.05


class Rule(Strict):
    projection: Key
    source: Text
    target: Qualified
    reach: int = Field(ge=1, le=10000)


class Signal(Rule):
    kind: Literal['signal']
    message: Text


class Adjust(Rule):
    kind: Literal['adjust']
    field: Key
    per_minute: int = Field(ge=-100, le=100)


Effect = Annotated[Signal | Adjust, Field(discriminator='kind')]


EventMember = Annotated[Key, Field(json_schema_extra={'x-target': 'characters'})]


class Event(Strict):
    summary: Text
    participants: list[EventMember] = []
    witnesses: list[EventMember] = []
    perspectives: dict[Key, Text] = Field(default={}, json_schema_extra={'x-key-target': 'characters'})

    @model_validator(mode='after')
    def check_audience(self):
        people = self.participants + self.witnesses
        if len(people) != len(set(people)) or not self.perspectives.keys() <= set(people):
            raise ValueError('事件成员不能重复，主观摘要只能属于参与者或目击者')
        if self.summary in self.perspectives.values():
            raise ValueError('与客观摘要相同时无需主观覆盖')
        return self


NODE_LIMIT, EDGE_LIMIT = 2048, 8192


class GraphData(Strict):
    events: dict[Key, Event] = Field(default_factory=dict)
    node_types: dict[Qualified, NodeType] = Field(default_factory=dict, max_length=64,
                                                  json_schema_extra={'additionalProperties': False})
    edge_types: dict[Qualified, EdgeType] = Field(default_factory=dict, max_length=64,
                                                  json_schema_extra={'additionalProperties': False})
    nodes: dict[Key, Node] = Field(default_factory=dict, max_length=NODE_LIMIT)
    edges: dict[Key, Edge] = Field(default_factory=dict, max_length=EDGE_LIMIT)
    projections: dict[Key, Projection] = Field(default_factory=dict, max_length=32)
    rules: dict[Key, Effect] = Field(default_factory=dict, max_length=32)


class GraphEdits(Strict):
    # Replace one declaration at a time. The merged graph must be valid as a whole.
    events: dict[Key, Event | None] = Field(default={}, json_schema_extra={'x-key-target': ['graph', 'events']})
    recall: dict[Key, Annotated[Key, Field(json_schema_extra={'x-target': ['graph', 'events']})]] = Field(
        default_factory=dict, max_length=32, json_schema_extra={'x-key-target': 'characters'})
    # Only graph.* is editable here; the registry owns all other namespaces.
    node_types: dict[LocalKind, LocalNodeType | None] = Field(
        default_factory=dict, json_schema_extra={'additionalProperties': False})
    edge_types: dict[LocalKind, EdgeType | None] = Field(
        default_factory=dict, json_schema_extra={'additionalProperties': False})
    nodes: dict[Key, Node | None] = Field(default={}, json_schema_extra={'x-key-target': ['graph', 'nodes']})
    edges: dict[Key, Edge | None] = Field(default={}, json_schema_extra={'x-key-target': ['graph', 'edges']})
    projections: dict[Key, Projection | None] = {}
    rules: dict[Key, Effect | None] = {}
    property_edits: dict[PropertyRef, PropertyEdits] = Field(
        default_factory=dict, max_length=NODE_LIMIT + EDGE_LIMIT, json_schema_extra={'additionalProperties': False})

    @model_validator(mode='after')
    def check_conflicts(self):
        check(not set(self.recall.values()).intersection(self.events), '不能同时修改事件并回忆它')
        for ref in self.property_edits:
            prefix, key = ref.split(':')
            check(key not in getattr(self, prefix + 's'), f'{ref} 不能同时整体声明和修改属性')
        return self

    def _apply(self, data, definitions):
        composition.check_edits(data, definitions, self)
        # Resolve against existing facts after settlement, before replacing any declarations.
        for ref, edits in self.property_edits.items():
            obj, types = _fact(data, ref)
            props = obj['properties']
            for field, value in edits.items():
                check(field in props, f'{ref} 没有属性 {field}')
                spec = resolve_value(definitions, types[obj['type']]['fields'][field]['type'])
                if isinstance(value, dict):
                    delta = value.get('increase', 0) - value.get('decrease', 0)
                    value = adjust_value(spec, props[field], delta, clamp=False)
                else:
                    check('set' in capabilities(spec), f'{ref}.{field} 不允许直接赋值')
                    validate_value(spec, value)
                props[field] = value
        # Replacing a fact to change its links or lifecycle must not bypass write permissions.
        for group in ('node', 'edge'):
            for key, replacement in getattr(self, group + 's').items():
                old = data[group + 's'].get(key)
                if old is None or replacement is None or old['type'] != replacement.type:
                    continue
                fields = data[group + '_types'][old['type']]['fields']
                for field, value in replacement.properties.items():
                    if field in fields and value != old['properties'][field]:
                        spec = resolve_value(definitions, fields[field]['type'])
                        check('set' in capabilities(spec), f'{group}:{key}.{field} 不允许直接赋值')
        for group in self.model_fields_set - {'property_edits', 'recall'}:
            entries = data[group]
            for key, value in getattr(self, group).items():
                if value is None:
                    check(key in entries, f'图中不存在 {group}.{key}')
                    del entries[key]
                else:
                    entries[key] = value.model_dump()


SPATIAL = {'movement', 'sound', 'smell'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def _fact(data, ref):
    prefix, key = ref.split(':')
    obj = data[prefix + 's'].get(key)
    check(obj is not None, f'图中不存在 {ref}')
    return obj, data[prefix + '_types']


def _field_specs(definitions, types):
    resolved = {}
    for kind, declaration in types.items():
        fields = resolved[kind] = {}
        for field, meta in declaration['fields'].items():
            spec = resolve_value(definitions, meta['type'])
            if meta.get('lifecycle'):
                PropertyLife.model_validate(meta['lifecycle']).check_type(spec, binding='required')
            check(spec['type'] in ('Integer', 'Bounded', 'Boolean', 'Text', 'Decimal', 'Enum', 'Reference'),
                  f'{kind}.{field} 图属性只支持标量类型')
            check(spec['type'] != 'Enum' or spec.get('values'), f'{kind}.{field} 枚举必须声明选项')
            fields[field] = spec
    return resolved


def validate_fields(key, obj, types, state):
    kind, props = obj['type'], obj['properties']
    check(kind in types, f'{key} 未声明类型 {kind}')
    fields = types[kind]
    check(fields.keys() == props.keys(), f'{key} 的属性与 {kind} 定义不符')
    for field, spec in fields.items():
        try:
            validate_value(spec, props[field], state=state)
        except ValueError as exc:
            raise ValueError(f'{key}.{field}: {exc}') from exc


def _changed(before, after):
    for group in ('characters', 'scenes', 'passages', 'relationships', 'items', 'visitors', 'components'):
        left, right = before[group], after[group]
        for key in left.keys() | right.keys():
            if left.get(key) != right.get(key):
                yield (group, key)
    for group in before['graph']:
        left, right = before['graph'][group], after['graph'][group]
        for key in left.keys() | right.keys():
            if left.get(key) != right.get(key):
                yield ('graph', group, key)
    for name in ('world', 'pending', 'memory', 'controlled_id', 'evolution'):
        if before[name] != after[name]:
            yield (name,)
    left, right = before['tracking']['expiry'], after['tracking']['expiry']
    for path in left.keys() | right.keys():
        if left.get(path) != right.get(path):
            yield tuple(path.split('/', 2 if path.startswith('graph/') else 1))
    if before['tracking']['stamps'] != after['tracking']['stamps']:
        yield ('tracking',)


def _vertices(state):
    for group, prefix, kind in [('characters', 'character', 'core.Character'), ('scenes', 'scene', 'core.Scene'),
                                ('items', 'item', 'core.Item')]:
        for key in state[group]:
            yield f'{prefix}:{key}', kind, [group, key]
    for key, room in state['scenes'].items():
        for fixture in room['facilities'] or {}:
            yield f'facility:{key}:{fixture}', 'core.Facility', ['scenes', key, 'facilities', fixture]
    for key in state['graph']['events']:
        yield 'event:' + key, 'core.Event', ['graph', 'events', key]
    for key, node in state['graph']['nodes'].items():
        yield 'node:' + key, node['type'], ['graph', 'nodes', key]


def _edge_object(kind, key):
    if kind == 'core.Passage':
        return {'ref': 'passage:' + key, 'type': kind, 'path': ['passages', key]}
    if kind == 'core.Feelings':
        return {'ref': 'relationship:' + key, 'type': kind, 'path': ['relationships', key]}
    return {'ref': 'edge:' + key, 'type': kind, 'path': ['graph', 'edges', key]}


def graph_objects(state):
    """Snapshot identities, once per object, without constructing the multigraph."""
    for ref, kind, path in _vertices(state):
        yield {'ref': ref, 'type': kind, 'path': path}
    for key in state['passages']:
        yield _edge_object('core.Passage', key)
    for key in state['relationships']:
        yield _edge_object('core.Feelings', key)
    for key, edge in state['graph']['edges'].items():
        yield _edge_object(edge['type'], key)


class WorldGraph:
    """One validated snapshot per instance. No public mutable handles to the index."""

    def __init__(self, state):
        from state import _validated
        self._load(_validated(state))

    @classmethod
    def _from_validated(cls, state):
        world = cls.__new__(cls)
        world._load(state)
        return world

    def _load(self, state):
        self._facts = state
        self._data = state['graph']
        self.dirty = frozenset()
        if any(self._data.values()):
            self._index  # Validate all cross-references before publishing the state.

    @property
    def snapshot(self):
        return deepcopy(self._facts)

    def commit(self, mutation, *, local=False, count_turn=True, recorder=None):
        from runtime.turn import execute
        return execute(self, mutation, local=local, count_turn=count_turn, recorder=recorder)

    @cached_property
    def _index(self):
        import networkx as nx
        index = nx.MultiDiGraph()
        for ref, kind, _ in _vertices(self._facts):
            index.add_node(ref, type=kind)
        self._native(index, self._facts)
        self._custom(index)
        return nx.freeze(index)

    def _native(self, g, state):
        from observation import position
        for key, person in state['characters'].items():
            who = f'character:{key}'
            room = position(person)
            if room is not None:
                g.add_edge(who, 'scene:' + room, type='core.LocatedIn')
            for item in person.get('inventory', ()):
                g.add_edge(who, 'item:' + item, type='core.Carries')
            gaze = person.get('gaze')
            if gaze and room is not None and position(state['characters'][gaze]) == room:
                g.add_edge(who, 'character:' + gaze, type='core.Gaze')
        for key, obj in state['items'].items():
            loc = obj['location']
            if loc:
                dest = 'item:' + loc['target'] if loc['target'] else 'scene:' + loc['scene']
                g.add_edge('item:' + key, dest, type='core.Placed' if loc['target'] else 'core.LocatedIn',
                           relation=loc['relation'])
        for key, room in state['scenes'].items():
            if room['parent']:
                g.add_edge('scene:' + key, 'scene:' + room['parent'], type='core.PartOf')
            for fixture in room['facilities'] or {}:
                ref = f'facility:{key}:{fixture}'
                g.add_edge(ref, 'scene:' + key, type='core.LocatedIn')
        for key, passage in state['passages'].items():
            a, b = 'scene:' + passage['a'], 'scene:' + passage['b']
            for left, right in ((a, b), (b, a)):
                g.add_edge(left, right, type='core.Passage', id=key)
        for key in state['relationships']:
            a, b = key.split('->')
            g.add_edge('character:' + a, 'character:' + b, type='core.Feelings', id=key)
        for key, event in self._data['events'].items():
            for group, kind in [('participants', 'core.Participated'), ('witnesses', 'core.Witnessed')]:
                for who in event[group]:
                    check(who in state['characters'], f'事件 {key} 引用未知人物 {who}')
                    g.add_edge('character:' + who, 'event:' + key, type=kind)

    def _custom(self, g):
        data = self._data
        nodes, edges = data['node_types'], data['edge_types']
        check(not ((nodes.keys() | edges.keys()) & (NODES | EDGES) or nodes.keys() & edges.keys()),
              '节点和关系类型不得重名或占用内置名称')
        definitions = self._facts['definitions']
        kinds = node_types(definitions['stdlib']) | nodes.keys()
        relations = edge_types(definitions['stdlib']) | edges.keys() | {composition.HAS_PART}
        for key, spec in edges.items():
            check({spec['source'], spec['target']} <= kinds, f'{key} 的端点类型未声明')
        node_fields = _field_specs(definitions, nodes)
        edge_fields = _field_specs(definitions, edges)
        for key, node in data['nodes'].items():
            validate_fields(key, node, node_fields, self._facts)
        seen = set()
        for key, edge in data['edges'].items():
            a, b, kind = edge['source'], edge['target'], edge['type']
            if kind == composition.HAS_PART:
                # The registry cannot encode a polymorphic parent as an exact edge signature.
                check(a in g and b in g, f'{key} 有悬空端点')
                g.add_edge(a, b, id=key, type=kind, cost=1, transmittance=1.0)
                continue
            validate_fields(key, edge, edge_fields, self._facts)
            spec = edges[kind]
            check(a in g and b in g, f'{key} 有悬空端点')
            check(g.nodes[a]['type'] == spec['source'] and g.nodes[b]['type'] == spec['target'],
                  f'{key} 端点类型不匹配')
            check(a != b or spec['allow_self'], f'{key} 不能指向自身')
            check(not spec['unique'] or (kind, a, b) not in seen, f'{key} 重复关系')
            seen.add((kind, a, b))
            g.add_edge(a, b, id=key, type=kind, cost=edge['cost'], transmittance=edge['transmittance'])
        for key, spec in data['projections'].items():
            selected = set(spec['edges'])
            check(key not in SPATIAL | {'all'} and selected <= relations
                  and len(selected) == len(spec['edges']), f'投影 {key} 名称保留或关系无效')
        for key, rule in data['rules'].items():
            target = rule['target']
            check(rule['source'] in g, f'{key} 的来源无效')
            check(rule['projection'] in SPATIAL | data['projections'].keys(), f'{key} 未指定有效投影')
            if rule['kind'] == 'adjust':
                fields = node_fields.get(target, edge_fields.get(target, {}))
                spec = fields.get(rule['field'])
                check(spec and 'additive' in capabilities(spec) and rule['per_minute'],
                      f'{key} 只能以非零速率修改自定义节点或边的可增减数值字段')
            else:
                check(target in kinds, f'{key} 的目标节点类型无效')

    def _projection(self, name):
        if name in SPATIAL:
            return {'edges': ('core.Passage',), 'direction': 'forward', 'passage': name, 'min_intensity': 0.05}
        spec = self._data['projections'].get(name)
        check(spec, f'未知投影：{name}')
        return spec

    def _links(self, source, spec, incoming=False):
        direction = spec['direction'] if spec else 'forward'
        backward = (direction == 'reverse') != incoming
        for reverse in ([False, True] if direction == 'both' else [backward]):
            edges = self._index.in_edges if reverse else self._index.out_edges
            for a, b, edge in edges(source, data=True):
                dest = a if reverse else b
                kind = edge['type']
                if spec is None:
                    yield dest, edge
                    continue
                if kind not in spec['edges']:
                    continue
                if kind == 'core.Passage':
                    if direction == 'both' and reverse:
                        continue  # Native passages already have two arcs.
                    door = self._facts['passages'][edge['id']]
                    sense = spec['passage']
                    closed = door['door'] != 'open'
                    if closed and sense != 'sound':
                        continue
                    factor = door.get(sense + '_transmission')
                    if factor is None:
                        factor = 1.0 if sense == 'movement' else 0.35 if closed else 0.8
                    edge = {**edge, 'cost': 2 if closed else 1, 'transmittance': factor}
                elif kind not in EDGES and not self._data['edges'][edge['id']]['enabled']:
                    continue
                yield dest, edge

    def _search(self, name, source, reach, paths=False, target_type=None, excluded=()):
        """Cost-ordered labels: keep a longer route only if it improves intensity."""
        spec = self._projection(name)
        check(source in self._index, f'未知实体：{source}')
        if source in excluded:
            return
        serial = count()
        queue = [(0, -1.0, next(serial), source, None)]
        best = {}
        hits = {}
        while queue:
            cost, negative, _, node, parent = heappop(queue)
            intensity = -negative
            if intensity <= best.get(node, 0):
                continue
            if node not in best and (target_type is None or (cost and self._index.nodes[node]['type'] == target_type)):
                yield node, cost, intensity, parent
            best[node] = intensity
            if cost >= reach:
                continue
            for dest, edge in self._links(node, spec):
                if dest in excluded:
                    continue
                distance = cost + edge.get('cost', 1)
                power = intensity * edge.get('transmittance', 1.0)
                if distance > reach or power < spec['min_intensity']:
                    continue
                # A parallel or returning edge can qualify even if its destination is already settled.
                if edge['type'] == target_type:
                    key = edge['id']
                    candidate = (distance, -power)
                    if key not in hits or candidate < hits[key]:
                        hits[key] = candidate
                if power <= best.get(dest, 0):
                    continue
                heappush(queue, (distance, -power, next(serial), dest, (node, parent) if paths else None))
        for key, (cost, negative) in sorted(hits.items(), key=lambda item: item[1]):
            yield 'edge:' + key, cost, -negative, None

    def distances(self, name, source, reach):
        return {node: cost for node, cost, _, _ in self._search(name, source, reach)}

    def path(self, name, source, target):
        check(target in self._index, f'未知实体：{target}')
        for node, cost, intensity, parent in self._search(name, source, float('inf'), paths=True):
            if node == target:
                path = [node]
                while parent:
                    node, parent = parent
                    path.append(node)
                return {'path': path[::-1], 'cost': cost, 'intensity': intensity}
        return {'path': [], 'cost': None, 'intensity': 0.0}

    def neighbors(self, name, source):
        check(source in self._index, f'未知实体：{source}')
        spec = None if name == 'all' else self._projection(name)
        def describe(edge):
            kind, key = edge['type'], edge.get('id')
            if kind == 'core.Feelings':
                return {**edge, 'properties': deepcopy(self._facts['relationships'][key])}
            if kind == 'core.Passage':
                return {**edge, 'door': self._facts['passages'][key]['door']}
            if kind not in EDGES:
                obj = self._data['edges'][key]
                return {**edge, 'properties': obj['properties'].copy(), 'enabled': obj['enabled'],
                        'strength': obj['strength'], 'lifecycle': deepcopy(obj['lifecycle'])}
            return edge.copy()
        result = {'id': source, **self._index.nodes[source],
                  'outgoing': [dict(describe(e), target=b) for b, e in self._links(source, spec)],
                  'incoming': [dict(describe(e), source=a) for a, e in self._links(source, spec, True)]}
        if source.startswith('node:'):
            result['properties'] = self._data['nodes'][source[5:]]['properties'].copy()
            result['lifecycle'] = deepcopy(self._data['nodes'][source[5:]]['lifecycle'])
        elif source.startswith('item:'):
            result['lifecycle'] = deepcopy(self._facts['items'][source[5:]]['lifecycle'])
        return result

    def topology(self):
        """Detached identities and directed arcs, including disabled and parallel edges."""
        paths = {ref: path for ref, _, path in _vertices(self._facts)}
        vertices = [{'ref': ref, 'type': data['type'], 'path': paths[ref]}
                    for ref, data in self._index.nodes(data=True)]
        links = []
        for source, target, edge in self._index.edges(data=True):
            kind = edge['type']
            link = {'source': source, 'target': target, 'type': kind, 'enabled': True}
            if 'id' in edge:
                key = edge['id']
                link.update(_edge_object(kind, key))
                if kind == 'core.Passage':
                    # Movement availability, not a sound or smell projection.
                    link['enabled'] = self._facts['passages'][key]['door'] == 'open'
                elif kind not in EDGES:
                    link['enabled'] = self._data['edges'][key]['enabled']
            links.append(link)
        return {'vertices': vertices, 'links': links}

    def stats(self):
        rooms = self._facts['scenes']
        counts = {name: len(self._data[name]) for name in ('nodes', 'edges')}
        limits = {'nodes': NODE_LIMIT, 'edges': EDGE_LIMIT}
        warnings = [name for name, limit in limits.items() if counts[name] * 5 >= limit * 4]
        warnings.extend('details:' + key for key, room in rooms.items()
                        if len(room['details']) * 5 >= lifecycle.DETAIL_LIMIT * 4)
        return {**counts, 'items': len(self._facts['items']), 'limits': limits,
                'tracked': len(self._facts['tracking']['stamps']), 'warnings': sorted(warnings)}

    def memories(self, who, limit=10, *, scope):
        """Project authorized newest-first records. World events are not memory."""
        from domains.experience import project

        check(who in self._facts['characters'] and 1 <= limit <= 100, '人物或回忆数量无效')
        clock = lifecycle.Clock.read(self._facts)
        records = []
        for record in scope:
            if record['subject'] != who:
                continue
            if (view := project(record, turn=clock.turn, minute=clock.minute)) is not None:
                records.append(view)
                if len(records) == limit:
                    break
        return records[::-1]

    @cached_property
    def _signals(self):
        result = defaultdict(list)
        for effect in self.effects('signal'):
            result[effect['target']].append(effect)
        return result

    def perceive(self, who, here):
        from observation import ObserverContext, local_scene, observation_sources
        people = self._facts['characters']
        check(who in people, f'未知人物：{who}')
        signals = self._signals
        if signals and any(composition.mounts(self._data)):
            hidden = ObserverContext(self._facts, who).hidden_parts
            if hidden:
                # A hidden shortcut must not alter even the cost or intensity of a visible route.
                signals = defaultdict(list)
                for effect in self.effects('signal', excluded=hidden):
                    signals[effect['target']].append(effect)
        result = signals.get('character:' + who, [])
        # A sensor grants access to its room, not signals addressed to the sensor.
        if here is not None and (here == local_scene(people[who]) or
                                 here in observation_sources(self._facts, who).values()):
            result = result + signals.get('scene:' + here, [])
        return deepcopy(result)

    def effects(self, kind=None, *, excluded=()):
        for key, rule in sorted(self._data['rules'].items()):
            if kind and rule['kind'] != kind:
                continue
            details = {k: v for k, v in rule.items() if k in ('kind', 'message', 'field', 'per_minute')}
            for target, cost, power, _ in self._search(rule['projection'], rule['source'], rule['reach'],
                                                       target_type=rule['target'], excluded=excluded):
                yield {'rule': key, 'target': target, 'cost': cost,
                       'strength': rule['reach'] - cost + 1, 'intensity': power, **details}


def settle(graph, state, minutes):
    """Integrate the pre-turn graph simultaneously. Newly created links have no retroactive effect."""
    if not minutes or not any(rule['kind'] == 'adjust' for rule in state['graph']['rules'].values()):
        return set()
    deltas = defaultdict(int)
    for active, duration in intervals(graph, minutes):
        for effect in active.effects('adjust'):
            deltas[effect['target'], effect['field']] += duration * effect['per_minute']
    for (ref, field), delta in deltas.items():
        obj, types = _fact(state['graph'], ref)
        spec = resolve_value(state['definitions'], types[obj['type']]['fields'][field]['type'])
        props = obj['properties']
        props[field] = adjust_value(spec, props[field], delta, clamp=True)
    return set(deltas)


def intervals(graph, minutes):
    """Split only at minute deadlines; no per-minute walk for long jumps."""
    before = graph._facts
    start = before['world']['elapsed_minutes']
    stop = start + minutes
    cuts = set()
    for ref, entries, key in lifecycle.records(before):
        stamp = before['tracking']['stamps'].get(ref)
        if stamp:
            end = lifecycle.deadline(entries[key]['lifecycle'], stamp, 'minute')
            if end is not None and start < end < stop:
                cuts.add(end)
    for end in sorted(cuts):
        yield graph, end - start
        active = graph.snapshot
        active['world']['elapsed_minutes'] = start = end
        lifecycle.collect(active)
        graph = WorldGraph._from_validated(active)
    yield graph, stop - start
