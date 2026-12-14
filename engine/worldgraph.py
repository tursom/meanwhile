"""Typed, branch-local graph declarations and transient NetworkX projections."""

from collections import defaultdict
from copy import deepcopy
from functools import cached_property
from heapq import heappop, heappush
from itertools import count
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

import lifecycle
from lifecycle import EdgeLife, EntityLife, Key


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', hide_input_in_errors=True)


Kind = Annotated[str, Field(pattern=r'^[A-Z][A-Za-z0-9]{0,47}$')]
Text = Annotated[str, Field(pattern=r'\S', max_length=256)]
Transmission = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Threshold = Annotated[float, Field(gt=0, le=1, allow_inf_nan=False)]
Fields = Annotated[dict[Key, Literal['Text', 'Integer', 'Percentage', 'Boolean']], Field(max_length=24)]
Values = Annotated[dict[Key, Text | int | bool], Field(max_length=24)]


class NodeType(Strict):
    fields: Fields = {}


class EdgeType(NodeType):
    source: Kind
    target: Kind
    unique: bool = True
    allow_self: bool = False


class Fact(Strict):
    type: Kind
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
    edges: list[Kind] = Field(min_length=1, max_length=32)
    direction: Literal['forward', 'reverse', 'both'] = 'forward'
    passage: Literal['movement', 'sound', 'smell'] = 'movement'
    min_intensity: Threshold = 0.05


class Rule(Strict):
    projection: Key
    source: Text
    target: Kind
    reach: int = Field(ge=1, le=10000)


class Signal(Rule):
    kind: Literal['signal']
    message: Text


class Adjust(Rule):
    kind: Literal['adjust']
    field: Key
    per_minute: int = Field(ge=-100, le=100)


Effect = Annotated[Signal | Adjust, Field(discriminator='kind')]


class Event(Strict):
    summary: Text
    participants: list[Key] = []
    witnesses: list[Key] = []
    perspectives: dict[Key, Text] = {}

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
    node_types: dict[Kind, NodeType] = Field(default_factory=dict, max_length=64)
    edge_types: dict[Kind, EdgeType] = Field(default_factory=dict, max_length=64)
    nodes: dict[Key, Node] = Field(default_factory=dict, max_length=NODE_LIMIT)
    edges: dict[Key, Edge] = Field(default_factory=dict, max_length=EDGE_LIMIT)
    projections: dict[Key, Projection] = Field(default_factory=dict, max_length=32)
    rules: dict[Key, Effect] = Field(default_factory=dict, max_length=32)


class GraphEdits(Strict):
    # Replace one declaration at a time. The merged graph must be valid as a whole.
    events: dict[Key, Event | None] = {}
    node_types: dict[Kind, NodeType | None] = {}
    edge_types: dict[Kind, EdgeType | None] = {}
    nodes: dict[Key, Node | None] = {}
    edges: dict[Key, Edge | None] = {}
    projections: dict[Key, Projection | None] = {}
    rules: dict[Key, Effect | None] = {}

    def _apply(self, data):
        for group in self.model_fields_set:
            entries = data[group]
            for key, value in getattr(self, group).items():
                if value is None:
                    check(key in entries, f'图中不存在 {group}.{key}')
                    del entries[key]
                else:
                    entries[key] = value.model_dump()


NODES = {'Character', 'Item', 'Scene', 'Facility', 'Event'}
EDGES = {'LocatedIn', 'PartOf', 'Passage', 'Carries', 'Placed', 'Feelings', 'Gaze', 'Participated', 'Witnessed'}
SPATIAL = {'movement', 'sound', 'smell'}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def validate_fields(key, obj, types):
    kind, props = obj['type'], obj['properties']
    check(kind in types, f'{key} 未声明类型 {kind}')
    fields = types[kind]['fields']
    check(fields.keys() == props.keys(), f'{key} 的属性与 {kind} 定义不符')
    for field, datatype in fields.items():
        value = props[field]
        expected = {'Text': str, 'Integer': int, 'Percentage': int, 'Boolean': bool}[datatype]
        check(type(value) is expected and (datatype != 'Percentage' or 0 <= value <= 100),
              f'{key}.{field} 不是有效的 {datatype}')


def _changed(before, after):
    for group in ('characters', 'scenes', 'passages', 'relationships', 'items', 'visitors'):
        left, right = before[group], after[group]
        for key in left.keys() | right.keys():
            if left.get(key) != right.get(key):
                yield (group, key)
    for group in before['graph']:
        left, right = before['graph'][group], after['graph'][group]
        for key in left.keys() | right.keys():
            if left.get(key) != right.get(key):
                yield ('graph', group, key)
    for name in ('world', 'pending', 'memory', 'controlled_id'):
        if before[name] != after[name]:
            yield (name,)
    if before['tracking']['stamps'] != after['tracking']['stamps']:
        yield ('tracking',)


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

    def commit(self, mutation, *, local=False, count_turn=True):
        from state import _advance
        state, report, effects = _advance(self, mutation, local=local, count_turn=count_turn)
        new = self._from_validated(state)
        new.gc_report = report
        new.rule_effects = effects
        new.dirty = frozenset(_changed(self._facts, new._facts))
        return new

    @cached_property
    def _index(self):
        import networkx as nx
        index = nx.MultiDiGraph()
        self._native(index, self._facts)
        self._custom(index)
        return nx.freeze(index)

    def _native(self, g, state):
        for group, kind in [('characters', 'Character'), ('scenes', 'Scene'), ('items', 'Item')]:
            for key in state[group]:
                g.add_node(f'{kind.lower()}:{key}', type=kind)
        for key, person in state['characters'].items():
            who = f'character:{key}'
            g.add_edge(who, 'scene:' + person['spatial']['scene'], type='LocatedIn')
            for item in person['inventory']:
                g.add_edge(who, 'item:' + item, type='Carries')
            if person['gaze']:
                g.add_edge(who, 'character:' + person['gaze'], type='Gaze')
        for key, obj in state['items'].items():
            loc = obj['location']
            if loc:
                dest = 'item:' + loc['target'] if loc['target'] else 'scene:' + loc['scene']
                g.add_edge('item:' + key, dest, type='Placed' if loc['target'] else 'LocatedIn',
                           relation=loc['relation'])
        for key, room in state['scenes'].items():
            if room['parent']:
                g.add_edge('scene:' + key, 'scene:' + room['parent'], type='PartOf')
            for fixture in room['facilities'] or {}:
                ref = f'facility:{key}:{fixture}'
                g.add_node(ref, type='Facility')
                g.add_edge(ref, 'scene:' + key, type='LocatedIn')
        for key, passage in state['passages'].items():
            a, b = 'scene:' + passage['a'], 'scene:' + passage['b']
            for left, right in ((a, b), (b, a)):
                g.add_edge(left, right, type='Passage', id=key)
        for key in state['relationships']:
            a, b = key.split('->')
            g.add_edge('character:' + a, 'character:' + b, type='Feelings', id=key)
        for key, event in self._data['events'].items():
            g.add_node('event:' + key, type='Event')
            for group, kind in [('participants', 'Participated'), ('witnesses', 'Witnessed')]:
                for who in event[group]:
                    check(who in state['characters'], f'事件 {key} 引用未知人物 {who}')
                    g.add_edge('character:' + who, 'event:' + key, type=kind)

    def _custom(self, g):
        data = self._data
        nodes, edges = data['node_types'], data['edge_types']
        check(not ((nodes.keys() | edges.keys()) & (NODES | EDGES) or nodes.keys() & edges.keys()),
              '节点和关系类型不得重名或占用内置名称')
        kinds = NODES | nodes.keys()
        for key, spec in edges.items():
            check({spec['source'], spec['target']} <= kinds, f'{key} 的端点类型未声明')
        for key, node in data['nodes'].items():
            validate_fields(key, node, nodes)
            g.add_node('node:' + key, type=node['type'])
        seen = set()
        for key, edge in data['edges'].items():
            validate_fields(key, edge, edges)
            a, b, kind = edge['source'], edge['target'], edge['type']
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
            check(key not in SPATIAL | {'all'} and selected <= EDGES | edges.keys()
                  and len(selected) == len(spec['edges']), f'投影 {key} 名称保留或关系无效')
        for key, rule in data['rules'].items():
            check(rule['source'] in g and rule['target'] in kinds, f'{key} 的来源或目标类型无效')
            check(rule['projection'] in SPATIAL | data['projections'].keys(), f'{key} 未指定有效投影')
            if rule['kind'] == 'adjust':
                spec = nodes.get(rule['target'])
                check(spec and spec['fields'].get(rule['field']) == 'Percentage' and rule['per_minute'],
                      f'{key} 只能以非零速率修改自定义节点的 Percentage 字段')

    def _projection(self, name):
        if name in SPATIAL:
            return {'edges': ('Passage',), 'direction': 'forward', 'passage': name, 'min_intensity': 0.05}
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
                if kind == 'Passage':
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

    def _search(self, name, source, reach, paths=False):
        """Cost-ordered labels: keep a longer route only if it improves intensity."""
        spec = self._projection(name)
        check(source in self._index, f'未知实体：{source}')
        serial = count()
        queue = [(0, -1.0, next(serial), source, None)]
        best = {}
        while queue:
            cost, negative, _, node, parent = heappop(queue)
            intensity = -negative
            if intensity <= best.get(node, 0):
                continue
            if node not in best:
                yield node, cost, intensity, parent
            best[node] = intensity
            if cost >= reach:
                continue
            for dest, edge in self._links(node, spec):
                distance = cost + edge.get('cost', 1)
                power = intensity * edge.get('transmittance', 1.0)
                if distance > reach or power < spec['min_intensity'] or power <= best.get(dest, 0):
                    continue
                heappush(queue, (distance, -power, next(serial), dest, (node, parent) if paths else None))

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
            if kind == 'Feelings':
                return {**edge, 'properties': deepcopy(self._facts['relationships'][key])}
            if kind == 'Passage':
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

    def stats(self):
        rooms = self._facts['scenes']
        counts = {name: len(self._data[name]) for name in ('nodes', 'edges')}
        limits = {'nodes': NODE_LIMIT, 'edges': EDGE_LIMIT}
        warnings = [name for name, limit in limits.items() if counts[name] * 5 >= limit * 4]
        warnings.extend('details:' + key for key, room in rooms.items()
                        if len(room['details']) * 5 >= lifecycle.DETAIL_LIMIT * 4)
        return {**counts, 'items': len(self._facts['items']), 'limits': limits,
                'tracked': len(self._facts['tracking']['stamps']), 'warnings': sorted(warnings)}

    def memories(self, who, limit=10):
        check(who in self._facts['characters'] and 1 <= limit <= 100, '人物或回忆数量无效')
        records = []
        for _, ref, edge in self._index.out_edges('character:' + who, data=True):
            if edge['type'] not in ('Witnessed', 'Participated'):
                continue
            key = ref.removeprefix('event:')
            event = self._data['events'][key]
            records.append({'event': key, 'role': edge['type'],
                            'summary': event['perspectives'].get(who, event['summary'])})
        return records[-limit:]

    @cached_property
    def _signals(self):
        result = defaultdict(list)
        for effect in self.effects('signal'):
            result[effect['target']].append(effect)
        return result

    def perceive(self, who, here):
        return deepcopy(self._signals.get('character:' + who, []) + self._signals.get('scene:' + here, []))

    def effects(self, kind=None):
        for key, rule in sorted(self._data['rules'].items()):
            if kind and rule['kind'] != kind:
                continue
            for target, cost, power, _ in self._search(rule['projection'], rule['source'], rule['reach']):
                if cost and self._index.nodes[target]['type'] == rule['target']:
                    details = {k: v for k, v in rule.items() if k in ('kind', 'message', 'field', 'per_minute')}
                    yield {'rule': key, 'target': target, 'cost': cost,
                           'strength': rule['reach'] - cost + 1, 'intensity': power, **details}


def settle(graph, state, minutes):
    """Integrate the pre-turn graph simultaneously. Newly created links have no retroactive effect."""
    if not minutes or not any(rule['kind'] == 'adjust' for rule in state['graph']['rules'].values()):
        return
    deltas = defaultdict(int)
    for active, duration in intervals(graph, minutes):
        for effect in active.effects('adjust'):
            deltas[effect['target'], effect['field']] += duration * effect['per_minute']
    for (ref, field), delta in deltas.items():
        props = state['graph']['nodes'][ref.removeprefix('node:')]['properties']
        props[field] = min(100, max(0, props[field] + delta))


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
