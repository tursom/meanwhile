"""Conserving transfers on explicitly opened accounts. The graph is the only balance store."""

from collections import defaultdict
import json

from pydantic import Field

from action_contract import Ref, Strict
from composition import HAS_PART
from domains.lifecycle import Key
from transform_units import MAX, checked, quantities
from type_system.graph import node_types
from type_system.registry import Qualified, digest
from type_system.values import resolve_value, validate_value
from worldgraph import EDGE_LIMIT, Edge, check


def transfer_balance(source, destination, amount, *, capacity=None):
    """None denotes one external endpoint, never an unknown internal balance."""
    checked(amount, positive=True)
    check(source is not None or destination is not None, '收支双方不能都是外部账户')
    if source is not None:
        check(checked(source) >= amount, '余额不足')
        source -= amount
    if destination is not None:
        destination = checked(checked(destination) + amount)
    if capacity is not None:
        check(destination is not None and destination <= checked(capacity), '去向账户容量不足或无效')
    return source, destination


def _up_to(left, right, requested, room, spec):
    """Largest transfer leaving each cell either absent or inside the positive type range."""
    low = max(1, spec.get('min', 1))
    high = min(MAX, spec.get('max', MAX))
    amount = min(requested, left, room, high - right)
    if 0 < left - amount < low:
        amount = left - low
    return amount if amount > 0 and right + amount >= low else 0


class Account(Strict):
    capacity: int | None = Field(default=None, ge=0, le=MAX)


class Ledger(Strict):
    quantity: Qualified
    relations: list[Qualified] = Field(min_length=1, max_length=64)
    property: Key = 'amount'
    accounts: dict[Ref, Account] = Field(min_length=1, max_length=8192)


def kind_of(state, ref):
    prefix, _, key = ref.partition(':')
    if prefix in ('node', 'edge'):
        return state['graph'][prefix + 's'].get(key, {}).get('type')
    if prefix == 'event' and key in state['graph']['events']:
        return 'core.Event'
    if prefix == 'facility':
        room, _, fixture = key.partition(':')
        if fixture in (state['scenes'].get(room, {}).get('facilities') or {}):
            return 'core.Facility'
    if prefix in ('character', 'scene', 'item') and key in state[prefix + 's']:
        return 'core.' + prefix.capitalize()
    return None


def protected(state):
    """Canonical JSON, detached even from nested in-place changes (including 1 -> true)."""
    pinned = state.get('rewrites', {})
    books = pinned.get('ledgers', {})
    types = {book['quantity'] for book in books.values()} | pinned.get('quantities', {}).keys()
    if not types:
        return '{}'
    graph = state['graph']
    kinds = {kind for book in books.values() for kind in book['relations']}
    edges = {key: edge for key, edge in graph['edges'].items() if edge['type'] in kinds}
    refs = {ref for book in books.values() for ref in book['accounts']}
    refs.update(edge['target'] for edge in edges.values())
    facts = {
        'rewrites': pinned, 'edges': edges,
        'edge_types': {k: graph['edge_types'].get(k) for k in kinds},
        'endpoints': {ref: kind_of(state, ref) for ref in refs},
        'quantities': {name: resolve_value(state['definitions'], name) for name in types},
    }
    return json.dumps(facts, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


class Books:
    """Link one family per ledger, then index every live cell and sum by account and asset."""

    def __init__(self, state, declarations):
        self.state = state
        self.ledgers = {name: Ledger.model_validate(raw) for name, raw in declarations.items()}
        self.units = quantities(state)
        self.quantity_types = self.units.keys() | {book.quantity for book in self.ledgers.values()}
        self.by_relation = {}
        self.routes = {}
        self.assets = {}
        self.cells = {}
        self.totals = defaultdict(int)
        self.holdings = defaultdict(int)
        if not self.ledgers:
            return
        graph = state['graph']
        definitions = state['definitions']
        nodes = node_types(definitions['stdlib']) | graph['node_types'].keys()
        coverage = set()
        for name, book in self.ledgers.items():
            spec = resolve_value(definitions, book.quantity)
            check(spec['type'] in ('Integer', 'Bounded'), '存量类型必须是整数')
            for kind in book.relations:
                decl = graph['edge_types'].get(kind)
                check(decl and decl['source'] in nodes and decl['target'] in nodes and
                      kind != HAS_PART and kind not in self.by_relation, f'存量关系无效或重复：{kind}')
                check(decl.get('unique', True) and decl['fields'].keys() == {book.property},
                      f'{kind} 必须是只含一个存量字段的唯一关系')
                field = decl['fields'][book.property]
                check(field['type'] == book.quantity and not field.get('lifecycle') and field['audience'] == 'hidden',
                      f'{kind} 需要量纲一致、隐藏且无期限的存量属性')
                route = name, decl['source']
                check(route not in self.routes and self.assets.setdefault(name, decl['target']) == decl['target'],
                      '同一账本须统一资产类型、每种容器只能对应一种关系')
                self.by_relation[kind] = name
                self.routes[route] = kind
            table = self.units.get(book.quantity)
            dimension = table.dimension if table else book.quantity
            for account in book.accounts:
                check((name, kind_of(state, account)) in self.routes, f'建账对象不存在或类型错误：{account}')
                key = dimension, account
                check(key not in coverage, '同一容器同量纲不能重复建账')
                coverage.add(key)
        check(not set(self.assets.values()).intersection(kind for _, kind in self.routes), '资产不能用作存量容器')
        for key, edge in graph['edges'].items():
            if name := self.by_relation.get(edge['type']):
                self._index(name, key, edge)
        owners = {'edge:' + key for key in self.cells.values()}
        check(not owners.intersection(state.get('components', {})), '存量边不能挂载组件')
        check(all(t.get('owner') not in owners for t in state.get('timers', {}).values()), '存量边不能设置属性定时器')
        check(all(r['kind'] != 'adjust' or r['target'] not in self.by_relation for r in graph['rules'].values()),
              '规则不能直接修改存量')

    def _index(self, name, key, edge):
        book = self.ledgers[name]
        owner, asset = edge['source'], edge['target']
        cell = name, owner, asset
        check(owner in book.accounts and self.routes.get((name, kind_of(self.state, owner))) == edge['type'] and
              kind_of(self.state, asset) == self.assets[name], '存量端点未建账或类型错误')
        life = edge.get('lifecycle')
        check(edge.get('enabled', True) is True and (life is None or life.get('policy') == 'permanent'),
              '存量边不能关闭或过期')
        props = edge.get('properties', {})
        check(cell not in self.cells and props.keys() == {book.property}, '存量边重复或属性无效')
        amount = checked(props[book.property], positive=True)
        validate_value(resolve_value(self.state['definitions'], book.quantity), amount)
        self.cells[cell] = key
        self.totals[name, asset] = checked(self.totals[name, asset] + amount)
        self.holdings[name, owner] = total = checked(self.holdings[name, owner] + amount)
        limit = book.accounts[owner].capacity
        check(limit is None or total <= limit, '容器存量超过容量')

    def balance(self, cell):
        name, owner, _ = cell
        book = self.ledgers[name]
        check(owner in book.accounts, '容器未建账')
        key = self.cells.get(cell)
        return self.state['graph']['edges'][key]['properties'][book.property] if key else 0

    def reserve(self, source, dest, requested, *, partial):
        """Read original cells, reserving shared capacity privately until settle()."""
        checked(requested, positive=True)
        left, right = self.balance(source), self.balance(dest)
        amount = requested
        if partial:
            name, owner, _ = dest
            book = self.ledgers[name]
            limit = book.accounts[owner].capacity
            room = (MAX if limit is None else limit) - self.holdings[name, owner]
            spec = resolve_value(self.state['definitions'], book.quantity)
            amount = _up_to(left, right, requested, room, spec)
        before = left, right
        if not amount:
            return before, before
        # Exact transfers may offset each other across batches. Check merged totals in settle.
        after = transfer_balance(left, right, amount)
        self.holdings[source[:2]] -= amount
        self.holdings[dest[:2]] += amount
        return before, after

    def settle(self, changes):
        """Build replacement edges privately and check the complete final graph before publishing."""
        graph = self.state['graph']
        edges = graph['edges'].copy()
        for cell, value in changes.items():
            name, owner, asset = cell
            book = self.ledgers[name]
            props = {book.property: value}
            if key := self.cells.get(cell):
                if value:
                    edges[key] = {**edges[key], 'properties': props}
                else:
                    del edges[key]
            else:
                key = 'stock_' + digest(cell)[:40]
                check(key not in graph['edges'] and key not in edges, '存量边 ID 冲突')
                kind = self.routes[name, kind_of(self.state, owner)]
                edges[key] = Edge(type=kind, source=owner, target=asset, properties=props, strength='strong').model_dump()
        check(len(edges) <= EDGE_LIMIT, '关系数量超限')
        trial = {**self.state, 'graph': {**graph, 'edges': edges}}
        final = Books(trial, self.state['rewrites']['ledgers'])
        check(final.totals == self.totals, '按账本和资产核对存量不守恒')
        graph['edges'] = edges
