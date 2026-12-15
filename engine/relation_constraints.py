"""Closed constraints over families of persisted, ordinary graph relations."""

from collections import Counter, defaultdict
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, NamedTuple

from pydantic import Field, TypeAdapter, model_validator

import composition
from action_contract import Strict
from domains.lifecycle import Key
from transform_ledger import Ledger
from type_system.graph import EDGES, node_types
from type_system.registry import Qualified
from type_system.values import resolve_value, validate_value
from worldgraph import EDGE_LIMIT, check


Kinds = Annotated[list[Qualified], Field(min_length=1, max_length=64)]
Columns = Annotated[list[Key], Field(min_length=1, max_length=26)]
Policy = Literal['restrict', 'detach', 'cascade']
Bound = Annotated[int, Field(ge=0, le=EDGE_LIMIT)]


class OneOf(Strict):
    one_of: Kinds


Selector = Qualified | Kinds | OneOf


def _types(selector, default):
    if selector is None:
        return default
    if isinstance(selector, str):
        return {selector}
    names = selector.one_of if isinstance(selector, OneOf) else selector
    check(len(names) == len(set(names)), '端点类型不能重复')
    return set(names)


class Degree(Strict):
    min: Bound = 0
    max: Bound = EDGE_LIMIT
    scope: Selector | None = None

    @model_validator(mode='after')
    def bounds(self):
        check(self.model_fields_set & {'min', 'max'} and self.min <= self.max, '基数范围无效')
        check('scope' not in self.model_fields_set or self.scope is not None, '基数范围不能为 null')
        return self


class Family(Strict):
    relations: Kinds
    source: Selector | None = None
    target: Selector | None = None
    unique: Columns | Annotated[list[Columns], Field(min_length=1, max_length=16)] | None = None
    incoming: Degree | None = None
    outgoing: Degree | None = None
    acyclic: bool = False
    on_source_delete: Policy = 'detach'
    on_target_delete: Policy = 'detach'

    @model_validator(mode='after')
    def policies(self):
        check(all(getattr(self, key) is not None for key in self.model_fields_set), '关系约束不能为 null')
        check(not self.on_source_delete == self.on_target_delete == 'cascade', '双向级联必然成环')
        return self

    def keys(self):
        if not self.unique:
            return []
        return [self.unique] if isinstance(self.unique[0], str) else self.unique

    def sides(self):
        yield 'source', 'target', self.outgoing, self.on_source_delete
        yield 'target', 'source', self.incoming, self.on_target_delete


_families = TypeAdapter(Annotated[dict[Qualified, Family], Field(max_length=128)])


def _entities(state):
    for kind in ('character', 'item', 'scene'):
        for key in state[kind + 's']:
            yield kind + ':' + key, 'core.' + kind.capitalize()
    for room, scene in state['scenes'].items():
        for key in scene.get('facilities') or {}:
            yield f'facility:{room}:{key}', 'core.Facility'
    for key in state['graph']['events']:
        yield 'event:' + key, 'core.Event'
    for key, node in state['graph']['nodes'].items():
        yield 'node:' + key, node['type']


def _ledger(state):
    books = state['rewrites'].get('ledgers', {})
    if not books:
        return set(), set()
    kinds = {kind for book in books.values() for kind in book['relations']}
    pinned = {ref for book in books.values() for ref in book['accounts']}
    for edge in state['graph']['edges'].values():
        if edge['type'] in kinds:
            pinned.update((edge['source'], edge['target']))
    return kinds, pinned


def _acyclic(arcs, label):
    try:
        TopologicalSorter(arcs).prepare()
    except CycleError:
        raise ValueError(f'{label} 成环') from None


def _link(state, name, family, specs):
    graph, definitions = state['graph'], state['definitions']
    kinds = node_types(definitions['stdlib']) | graph['node_types'].keys()
    for side, other, degree, policy in family.sides():
        signature = {spec[side] for spec in specs}
        check(signature <= kinds and _types(getattr(family, side), signature) == signature,
              f'{name}.{side} 与关系端点声明不符')
        if degree:
            check(_types(degree.scope, signature) <= signature, f'{name}.{side} 基数范围超出端点类型')
        if policy == 'cascade':
            for kind in {spec[other] for spec in specs}:
                node = definitions['nodes'].get(kind, {})
                check(kind in graph['node_types'] and not node.get('role') and not node.get('slots'),
                      f'{name} 不能级联删除原生或组合实体：{kind}')
    fields = {}
    seen = set()
    for columns in family.keys():
        key = frozenset(columns)
        check(len(key) == len(columns) and key not in seen, f'{name} 唯一键重复')
        seen.add(key)
        for alias in key - {'source', 'target'}:
            types = {spec.get('fields', {}).get(alias, {}).get('type') for spec in specs}
            check(len(types) == 1 and None not in types, f'{name} 唯一键字段缺失或类型不一致：{alias}')
            fields[alias] = resolve_value(definitions, types.pop())
    return fields


def _check_family(state, name, family, rows, entities):
    declarations = state['graph']['edge_types']
    specs = [declarations[k] for k in family.relations]
    fields = _link(state, name, family, specs)
    indexes = [(columns, set()) for columns in family.keys()]
    arcs = defaultdict(set)
    for key, edge in rows:
        spec = declarations[edge['type']]
        a, b = edge['source'], edge['target']
        check(entities.get(a) == spec['source'] and entities.get(b) == spec['target'],
              f'{name} 端点不存在或类型错误：edge:{key}')
        check(edge.get('enabled', True) and (edge.get('lifecycle') or {}).get('policy', 'permanent') == 'permanent',
              f'{name} 受约束关系不能关闭或独立过期：edge:{key}')
        values = {'source': a, 'target': b}
        for alias, field in fields.items():
            value = edge.get('properties', {}).get(alias)
            validate_value(field, value, state=state)
            values[alias] = Decimal(value) if field['type'] == 'Decimal' else value
        for columns, seen in indexes:
            entry = tuple(values[col] for col in columns)
            check(entry not in seen, f'{name} 违反唯一键 {columns}：edge:{key}')
            seen.add(entry)
        if family.acyclic:
            arcs[a].add(b)
    if arcs:
        _acyclic(arcs, name)
    for side, _, degree, _ in family.sides():
        if degree:
            scope = _types(degree.scope, {spec[side] for spec in specs})
            counts = Counter(edge[side] for _, edge in rows)
            for ref, kind in entities.items():
                if kind in scope:
                    check(degree.min <= counts[ref] <= degree.max, f'{name}.{side} 基数不符：{ref}')


def _library(state):
    families = _families.validate_python(state['rewrites'].get('constraints', {}), strict=True)
    reserved = set(EDGES) | {composition.HAS_PART}
    for book in state['rewrites'].get('ledgers', {}).values():
        reserved.update(Ledger.model_validate(book).relations)
    owners = {}
    for name, family in families.items():
        for kind in family.relations:
            check(kind in state['graph']['edge_types'] and kind not in reserved and kind not in owners,
                  f'{name} 关系未声明、受保护或重复：{kind}')
            owners[kind] = name
    return families, owners


def validate(state):
    """Link even empty families. Never infer the degree domain from occupied endpoints."""
    families, owners = _library(state)
    if not families:
        return
    rows = defaultdict(list)
    for key, edge in state['graph']['edges'].items():
        if name := owners.get(edge['type']):
            rows[name].append((key, edge))
    entities = dict(_entities(state))
    for name, family in families.items():
        _check_family(state, name, family, rows[name], entities)
    Dependencies(state, families, owners, state['graph']['edges']).check_cycles()


class Dependencies:
    """Deletion arrows and their inverse liveness dependencies, across all families."""

    def __init__(self, state, families, owners, edges):
        self.cascade = defaultdict(set)
        self.restrict = defaultdict(set)
        self.minimum = defaultdict(list)
        for edge in edges.values():
            name = owners.get(edge['type'])
            if not name:
                continue
            spec = state['graph']['edge_types'][edge['type']]
            for side, other, degree, policy in families[name].sides():
                a, b = edge[side], edge[other]
                if policy == 'cascade':
                    self.cascade[a].add(b)
                elif policy == 'restrict':
                    self.restrict[b].add(a)
                if degree and degree.min and (not degree.scope or spec[side] in _types(degree.scope, ())):
                    self.minimum[name, side, a, degree.min].append(b)

    def check_cycles(self):
        if self.cascade:
            _acyclic(self.cascade, '跨族级联')

    def closure(self, roots):
        dead = set(roots)
        todo = list(dead)
        while todo:
            for ref in self.cascade.get(todo.pop(), ()):
                if ref not in dead:
                    dead.add(ref)
                    todo.append(ref)
        return dead

    def protect(self, candidates, links):
        for survivor, required in self.restrict.items():
            links[survivor].update(required)
        for parent, children in self.cascade.items():
            for child in children:
                links[child].add(parent)
        for (_, _, endpoint, minimum), neighbors in self.minimum.items():
            # Don't arbitrarily choose which equivalent references to sacrifice.
            if sum(ref not in candidates for ref in neighbors) < minimum:
                links[endpoint].update(neighbors)


class Sweep(NamedTuple):
    deps: Dependencies
    parents: dict[str, set[str]]
    pinned: set[str]
    relations: set[str]


def gc_dependencies(state, roots):
    """Called after independent expirations, before tracing live roots."""
    families, owners = _library(state)
    deps = Dependencies(state, families, owners, state['graph']['edges'])
    deps.check_cycles()
    children = deps.closure(roots) - roots
    parents = defaultdict(set)
    for parent, targets in deps.cascade.items():
        for target in targets & children:
            if parent in roots or parent in children:
                parents[target].add(parent)
    return Sweep(deps, parents, _ledger(state)[1], set(owners))


def _conflicts(previous, state, request, removed, plan):
    if not removed:
        return
    edits = request.graph
    for ref in removed:
        kind, key = ref.split(':', 1)
        check(ref not in edits.property_edits and ref not in request.components and
              getattr(edits, kind + 's').get(key) is None and ref not in request.touch,
              f'不能同时写入和级联删除：{ref}')
    for key, task in previous['timers'].items():
        if task['due'] <= state['world']['elapsed_minutes'] and key not in request.timers:
            refs = task['action']['roles'].values() if 'action' in task else [task['owner']]
            check(not removed.intersection(refs), f'级联删除与到期任务冲突：{key}')
    for key, edit in request.timers.items():
        if edit is not None:
            refs = edit.action.roles.values() if hasattr(edit, 'action') else [edit.owner]
            check(not removed.intersection(refs), f'级联删除与新定时任务冲突：{key}')
    for outcome in state['turn'].get('outcomes', ()):
        refs = set(outcome['roles'].values()) | {effect.get('owner') for effect in outcome['effects']}
        check(not removed.intersection(refs), f'级联删除与动作冲突：{outcome["id"]}')
    if plan is not None:
        check(not any(owner in removed for owner, _ in plan.auto | plan.reads), '级联删除与自动写入或动作读取冲突')


def check_gc(previous, state, request, plan, sweep, dead):
    """Only check actual losses after strong references and deferred residues settle."""
    children = dead & sweep.parents.keys()
    removed = children.copy()
    for key, edge in state['graph']['edges'].items():
        ends = {edge['source'], edge['target']}
        if ends & children or (ends & dead and edge['type'] in sweep.relations):
            removed.add('edge:' + key)
            removed.update(ends & dead)
    _conflicts(previous, state, request, removed, plan)


def finish(previous, state, request, *, plan=None):
    """Resolve endpoint deletion on the private turn, after composition and before timers."""
    families, owners = _library(previous)
    if not families:
        return
    graph, before = state['graph'], previous['graph']
    for kind in owners:
        check(graph['edge_types'].get(kind) == before['edge_types'][kind], f'不能改写约束族关系声明：{kind}')
    entities = dict(_entities(state))
    roots = dict(_entities(previous)).keys() - entities.keys()
    if not roots:
        return
    # GraphEdits leaves dangling edges; composition may already have swept them.
    # Only a deliberate unlink releases the old dependency before this sweep.
    edges = {key: edge for key, edge in before['edges'].items()
             if edge['type'] in owners and not (key in request.graph.edges and request.graph.edges[key] is None)}
    deps = Dependencies(previous, families, owners, edges)
    deps.check_cycles()
    dead = deps.closure(roots)
    children = dead - roots
    for survivor, required in deps.restrict.items():
        check(survivor in dead or required.isdisjoint(dead), f'restrict：仍有存活端点 {survivor}')
    removed = children.copy()
    for key, edge in edges.items():
        if edge['source'] in dead or edge['target'] in dead:
            check(key not in request.graph.edges, f'删除端点时不能替换关系：edge:{key}')
            removed.add('edge:' + key)
    kinds, pinned = _ledger(state)
    check(dead.isdisjoint(pinned), '不能级联删除账本端点')
    for ref in children:
        spec = state['definitions']['nodes'].get(entities[ref], {})
        check(ref.startswith('node:') and not spec.get('role') and not spec.get('slots'),
              f'不能级联删除受保护实体：{ref}')
    check(not any(rule['source'] in children for rule in graph['rules'].values()), '级联目标仍为规则来源')
    drop = set()
    for key, edge in graph['edges'].items():
        a, b = edge['source'], edge['target']
        if a not in dead and b not in dead:
            continue
        if edge['type'] not in owners and a not in children and b not in children:
            continue  # Unrelated raw deletions still require explicit unlinking.
        check(edge['type'] != composition.HAS_PART and edge['type'] not in kinds, '不能级联删除受保护关系')
        check(not (a not in dead and edge['enabled'] and edge['strength'] == 'strong'),
              f'仍有外部强引用：edge:{key}')
        drop.add(key)
    removed.update('edge:' + key for key in drop)
    _conflicts(previous, state, request, removed, plan)
    for ref in children:
        del graph['nodes'][ref[5:]]
    for key in drop:
        del graph['edges'][key]
    for ref in removed:
        state['components'].pop(ref, None)
