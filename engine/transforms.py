"""Closed, per-snapshot graph rewrites. The caller owns authorization and turn transactions."""

from copy import deepcopy
from typing import Literal

from pydantic import Field

from action_contract import Action, Rewrites, Strict
from composition import HAS_PART, SLOT_FIELD
from domains.lifecycle import Key
from transform_ledger import Books, checked, kind_of, protected, transfer_balance
from transform_math import Calculation, Formula, Guard, Program
from transform_units import Unit, from_ticks, number, to_ticks
from type_system.graph import EDGE_SIGNATURES, edge_types, node_types
from type_system.registry import Alias, Qualified, Scalar
from type_system.values import adjust_value, capabilities, reference_target, resolve_value, validate_value
from worldgraph import WorldGraph, check

__all__ = ['validate', 'execute', 'protected', 'transfer_balance', 'to_ticks', 'from_ticks']

INTEGERS = ('Integer', 'Bounded')


class Param(Strict):
    param: Alias


class Product(Strict):
    mul: list[int | Param] = Field(min_length=2, max_length=8)


class Match(Strict):
    type: Qualified
    source: Alias
    target: Alias
    bind: Alias | None = None
    properties: dict[Key, Scalar | Param] = Field(default_factory=dict, max_length=24)


class Require(Strict):
    edge: Match


class Transfer(Strict):
    ledger: Qualified | None = None
    relation: Qualified | None = None
    property: Key | None = None
    source: Alias = Field(alias='from')
    to: Alias
    asset: Alias
    ticks: int | Param | Product | None = None
    amount: int | str | Param | None = None
    unit: Unit | Param | None = None
    output_unit: Unit | Param | None = None
    policy: Literal['exact', 'up_to'] = 'exact'
    on_zero: Literal['reject', 'record'] = 'reject'


class Write(Strict):
    owner: Alias
    component: Qualified | None = None
    field: Key
    op: Literal['set', 'increase', 'decrease']
    value: Scalar | Param | Product | Formula


class Move(Strict):
    transfer: Transfer


class Edit(Strict):
    write: Write


class Record(Strict):
    type: Qualified
    capture: list[str] = Field(default_factory=list, max_length=64)


class Transform(Strict):
    roles: dict[Alias, Qualified] = Field(min_length=1, max_length=16)
    params: dict[Alias, Qualified] = Field(default_factory=dict, max_length=32)
    require: list[Require] = Field(default_factory=list, max_length=64)
    compute: list[Calculation | Guard] = Field(default_factory=list, max_length=48)
    effects: list[Move | Edit] = Field(max_length=64)
    record: Record


def _integer(expr, params):
    product = 1
    for value in expr.mul if isinstance(expr, Product) else [expr]:
        if isinstance(value, Param):
            check(params.get(value.param, {}).get('type') in INTEGERS, '表达式需要已声明的整数参数')
        else:
            product = checked(product * checked(value, positive=True))


def _scalar(expr, params, spec, state):
    if isinstance(expr, Product):
        check(spec['type'] in INTEGERS, '乘法只能写入整数属性')
        _integer(expr, params)
    elif isinstance(expr, Param):
        other = params.get(expr.param, {})
        check(other.get('type') == spec['type'] or
              (other.get('type') in INTEGERS and spec['type'] in INTEGERS), '属性与参数类型不匹配')
        if spec['type'] == 'Reference':
            check(other['target'] == spec['target'], '引用目标类型不匹配')
    else:
        validate_value(spec, expr, state=state)


def _eval(expr, params):
    if isinstance(expr, Param):
        return params[expr.param]
    if isinstance(expr, Product):
        total = 1
        for factor in expr.mul:
            total = checked(total * checked(_eval(factor, params), positive=True))
        return total
    return expr


def _fields(graph, kind):
    if kind == HAS_PART:
        return {'slot': SLOT_FIELD}
    return graph['edge_types'].get(kind, {}).get('fields', {})


def _match_type(state, roles, edge):
    source, target = roles.get(edge.source), roles.get(edge.target)
    graph = state['graph']
    if edge.type == HAS_PART:
        valid = (source == 'core.Character' or source in graph['node_types']) and target in graph['node_types']
    elif edge.type in edge_types(state['definitions']['stdlib']):
        _, sources, dest = EDGE_SIGNATURES[edge.type]
        valid = source in sources and target == dest
    else:
        decl = graph['edge_types'].get(edge.type)
        valid = decl and source == decl['source'] and target == decl['target']
    check(valid, f'前置关系或端点类型无效：{edge.type}')


def _write_spec(state, books, plan, owners, edit):
    kind = owners.get(edit.owner)
    check(kind and kind not in books.by_relation and kind != HAS_PART, '不能直接写入受管关系或未知角色')
    definitions, graph = state['definitions'], state['graph']
    if edit.component:
        component = definitions['components'].get(edit.component, {})
        prop = component.get('properties', {}).get(edit.field)
        meta = definitions['properties'].get(prop)
    else:
        decl = graph['node_types'].get(kind) or graph['edge_types'].get(kind, {})
        meta = decl.get('fields', {}).get(edit.field)
    check(meta, f'未声明可写属性：{edit.owner}.{edit.field}')
    _check_dimension(books, plan, edit.value, meta['type'])
    spec = resolve_value(definitions, meta['type'])
    check(edit.op in capabilities(spec), f'属性不允许 {edit.op}')
    return spec


def _ledger(books, roles, move):
    check(bool(move.ledger) != bool(move.relation), '转移须指定一个 ledger 或来源 relation')
    name = move.ledger or books.by_relation.get(move.relation)
    book = books.ledgers.get(name)
    check(book and move.property in (None, book.property), '转移账本或存量属性无效')
    source = books.routes.get((name, roles.get(move.source)))
    check(source and move.relation in (None, source) and (name, roles.get(move.to)) in books.routes
          and move.source != move.to and roles.get(move.asset) == books.assets[name], '转移角色类型无效')
    return name


def _check_dimension(books, plan, expr, target):
    measured = False
    for value in expr.mul if isinstance(expr, Product) else [expr]:
        if isinstance(value, Param):
            source = plan.params.get(value.param)
            if source in books.quantity_types:
                check(source == target, '不能隐式换算不同存量类型')
                check(not measured, '乘积不能包含多个有量纲的参数')
                measured = True


def _link_transfer(books, plan, move, params):
    name = _ledger(books, plan.roles, move)
    quantity = books.ledgers[name].quantity
    fields = move.model_fields_set
    check(move.policy == 'up_to' or 'on_zero' not in fields, '仅 up_to 可声明零成交策略')
    inputs = fields & {'ticks', 'amount', 'unit'}
    check(inputs in ({'ticks'}, {'amount', 'unit'}) and all(getattr(move, key) is not None for key in inputs),
          '转移量须指定 ticks 或 amount + unit')
    check('output_unit' not in fields or move.output_unit is not None, '输出单位不能为空')
    table = books.units.get(quantity)
    for unit in (move.unit, move.output_unit):
        if unit is None:
            continue
        check(table, f'未声明单位表：{quantity}')
        if isinstance(unit, Param):
            check(params.get(unit.param, {}).get('type') in ('Text', 'Enum'), '单位需要文本或枚举参数')
        else:
            table.scale(unit)
    if move.ticks is not None:
        _integer(move.ticks, params)
        _check_dimension(books, plan, move.ticks, quantity)
    elif isinstance(move.amount, Param):
        key = move.amount.param
        check(params.get(key, {}).get('type') in (*INTEGERS, 'Decimal'), '数量需要整数或 Decimal 参数')
        _check_dimension(books, plan, move.amount, quantity)
        if plan.params[key] == quantity:
            check(move.unit == table.base_unit, '存量类型参数只能按基本单位输入')
    elif isinstance(move.unit, Param):
        check(number(move.amount) > 0, '转移量必须为正')
    else:
        checked(table.to_ticks(move.amount, move.unit), positive=True)


def _link(state, books, raw):
    plan = Transform.model_validate(raw)
    graph, definitions = state['graph'], state['definitions']
    kinds = node_types(definitions['stdlib']) | graph['node_types'].keys() | graph['edge_types'].keys()
    check(set(plan.roles.values()) <= kinds, '变换角色类型未声明')
    params = {key: resolve_value(definitions, name) for key, name in plan.params.items()}
    check(all(s['type'] in (*INTEGERS, 'Boolean', 'Text', 'Decimal', 'Enum', 'Reference') and
              (s['type'] != 'Enum' or s.get('values')) for s in params.values()), '变换参数需要标量值类型')
    bindings = {}
    for item in plan.require:
        edge = item.edge
        _match_type(state, plan.roles, edge)
        fields = _fields(graph, edge.type)
        for field, value in edge.properties.items():
            check(field in fields, '前置关系属性未声明')
            _check_dimension(books, plan, value, fields[field]['type'])
            _scalar(value, params, resolve_value(definitions, fields[field]['type']), state)
        if edge.bind:
            check(edge.bind not in plan.roles and edge.bind not in bindings and
                  (edge.type == HAS_PART or edge.type in graph['edge_types']), '关系绑定重名或缺少边实例')
            bindings[edge.bind] = edge.type
    capture = plan.record.capture
    check(len(set(capture)) == len(capture), '重复捕获属性')
    for path in capture:
        key, _, field = path.partition('.')
        check(key in bindings and field in _fields(graph, bindings[key]), f'捕获属性未绑定：{path}')
    check(len(plan.effects) + sum(isinstance(e, Move) for e in plan.effects) <= 64, '动作编辑数量超限')
    owners = plan.roles | bindings
    program = None
    if plan.compute or any(isinstance(e, Edit) and isinstance(e.write.value, Formula) for e in plan.effects):
        inputs = {key for key, spec in params.items() if spec['type'] in (*INTEGERS, 'Decimal')
                  and plan.params[key] not in books.quantity_types}
        program = Program(plan.compute, inputs)
    for effect in plan.effects:
        if isinstance(effect, Move):
            _link_transfer(books, plan, effect.transfer, params)
        else:
            edit = effect.write
            spec = _write_spec(state, books, plan, owners, edit)
            if isinstance(edit.value, Formula):
                check(edit.op == 'set' and spec['type'] in INTEGERS, '公式只支持整数属性赋值')
                program.bind(edit.value.formula)
            elif edit.op == 'set':
                _scalar(edit.value, params, spec, state)
            else:
                _integer(edit.value, params)
    return plan, params, owners, program


def validate(state):
    """Link the complete pinned library without applying effects or creating accounts."""
    library = Rewrites.model_validate(state.get('rewrites', {}))
    books = Books(state, library.ledgers)
    for raw in library.transforms.values():
        _link(state, books, raw)


def _reference(trace, state, target, value):
    if target:
        ref = target.removesuffix('s') + ':' + value
        trace.result.setdefault('references', {})[ref] = state['generations'][ref]


def _match(state, plan, roles, params, *, trace=None):
    graph = state['graph']
    bindings = {}
    native = None
    for item in plan.require:
        edge = item.edge
        a, b = roles[edge.source], roles[edge.target]
        ref = None
        expected = None
        if edge.type == 'core.Carries':
            hits = state['characters'][a.removeprefix('character:')].get('inventory', []).count(b.removeprefix('item:'))
        elif edge.type in EDGE_SIGNATURES and edge.type != HAS_PART:
            if native is None:
                native = WorldGraph._from_validated(state)._index
            found = [e for e in native.get_edge_data(a, b, default={}).values() if e['type'] == edge.type]
            hits = len(found)
            if trace is not None and hits == 1 and 'id' in found[0]:
                prefix = {'core.Passage': 'passage:', 'core.Feelings': 'relationship:'}[edge.type]
                ref = prefix + found[0]['id']
        else:
            expected = {key: _eval(value, params) for key, value in edge.properties.items()}
            matched = [key for key, obj in graph['edges'].items()
                       if obj['type'] == edge.type and obj['source'] == a and obj['target'] == b
                       and obj.get('enabled', True) and expected.items() <= obj['properties'].items()]
            hits = len(matched)
            if hits == 1:
                ref = 'edge:' + matched[0]
                if edge.bind:
                    bindings[edge.bind] = ref
        check(hits == 1, f'前置关系必须唯一匹配：{edge.type}')
        if trace is not None:
            # A projection without a backing record is identified by its typed
            # directed endpoints (including their role generations in Outcome).
            scope = {'type': edge.type, 'source': a, 'target': b}
            match = dict(scope, count=hits, bind=edge.bind)
            if ref is not None:
                match.update(ref=ref, generation=state['generations'][ref])
            trace.result.setdefault('matches', []).append(match)
            predicate = dict(scope, exactly=1)
            if expected is not None:
                predicate.update(enabled=True, properties=expected)
                for field, value in expected.items():
                    kind = _fields(graph, edge.type)[field]['type']
                    _reference(trace, state, reference_target(state['definitions'], kind), value)
            trace.dependencies.setdefault('predicates', []).append(predicate)
    captured = {}
    for path in plan.record.capture:
        key, field = path.split('.')
        obj = graph['edges'][bindings[key][5:]]
        props = obj['properties']
        check(field in props, f'缺少捕获属性：{path}')
        captured[path] = props[field]
        if trace is not None:
            kind = _fields(graph, obj['type'])[field]['type']
            _reference(trace, state, reference_target(state['definitions'], kind), props[field])
            trace.dependencies.setdefault('captures', {})[path] = (bindings[key], field)
    return bindings, captured


def _write(state, edit, spec, refs, params, pending, program):
    owner = refs[edit.owner]
    slot = owner, edit.component, edit.field
    check(slot not in pending, '同一动作不能重复写入同一属性')
    if edit.component:
        props = state['components'].get(owner, {}).get(edit.component, {})
    else:
        prefix, key = owner.split(':', 1)
        props = state['graph'][prefix + 's'][key]['properties']
    check(edit.field in props, '写入目标属性不存在或组件未挂载')
    before = props[edit.field]
    value = (program.write(edit.value.formula, before) if isinstance(edit.value, Formula)
             else _eval(edit.value, params))
    if edit.op != 'set':
        delta = checked(value, positive=True)
        value = adjust_value(spec, before, delta if edit.op == 'increase' else -delta, clamp=False)
    validate_value(spec, value, state=state)
    pending[slot] = props, value
    field = (edit.component + '.' if edit.component else '') + edit.field
    return {'owner': owner, 'field': field, 'op': edit.op, 'before': deepcopy(before), 'after': deepcopy(value)}


def _transfer(books, move, name, roles, params, pending, claimed, *, trace=None):
    asset = roles[move.asset]
    source = name, roles[move.source], asset
    dest = name, roles[move.to], asset
    check(source != dest and source not in claimed and dest not in claimed, '同一动作的存量写入冲突')
    claimed.update((source, dest))
    quantity = books.ledgers[name].quantity
    if move.ticks is not None:
        requested = _eval(move.ticks, params)
    else:
        requested = books.units[quantity].to_ticks(_eval(move.amount, params), _eval(move.unit, params))
    partial = move.policy == 'up_to'
    if trace is not None:
        # Keep absent cells distinct from existing edges, even on a
        # zero-fill. Other holdings affect capacity but are not the result.
        for cell in (source, dest):
            key = books.cells.get(cell)
            row = {'ledger': name, 'owner': cell[1], 'asset': asset, 'count': int(key is not None)}
            if key is not None:
                row.update(ref='edge:' + key, generation=books.state['generations']['edge:' + key])
            trace.result.setdefault('cells', []).append(row)
            trace.dependencies.setdefault('accounts', []).append({
                'cell': cell, 'capacity': books.ledgers[name].accounts[cell[1]].capacity,
                'holdings': books.holdings.get(cell[:2], 0), 'requested': requested, 'policy': move.policy})
    before, after = books.reserve(source, dest, requested, partial=partial)
    actual = before[0] - after[0]
    check(actual or move.on_zero == 'record', '无法转移正数存量')
    if actual:
        pending[source], pending[dest] = after
    result = {'ledger': name, 'from': move.source, 'to': move.to, 'asset': move.asset,
              'quantity': quantity, 'ticks': actual, 'before': {'from': before[0], 'to': before[1]},
              'after': {'from': after[0], 'to': after[1]}}
    if partial:
        result.update(policy=move.policy, requested_ticks=requested, partial=actual < requested, on_zero=move.on_zero)
    unit = _eval(move.output_unit or move.unit, params)
    if unit is not None:
        result.update(unit=unit, amount=books.units[quantity].from_ticks(actual, unit))
    return result


def execute(state, action, *, trace=None):
    """Execute one authorized request, reading one pre-state and publishing only after all checks."""
    request = Action.model_validate(action)
    library = state.get('rewrites', {})
    raw = library.get('transforms', {}).get(request.type)
    check(raw is not None, f'未声明变换：{request.type}')
    books = Books(state, library.get('ledgers', {}))
    plan, specs, owners, program = _link(state, books, raw)
    roles, params = request.roles, request.params
    check(roles.keys() == plan.roles.keys() and params.keys() == specs.keys(), '变换角色或参数不完整或多余')
    for key, ref in roles.items():
        check(kind_of(state, ref) == plan.roles[key], f'角色实例不存在或类型不符：{key}')
    for key, spec in specs.items():
        validate_value(spec, params[key], state=state)
        if trace is not None and spec['type'] == 'Reference':
            _reference(trace, state, spec['target'], params[key])
    bindings, captured = _match(state, plan, roles, params, trace=trace)
    if program is not None:
        program.run(params, captured)
        if trace is not None:
            trace.dependencies['compute'] = [step.model_dump() for step in plan.compute]
    refs = roles | bindings
    effects = [None] * len(plan.effects)
    writes, balances, claimed = {}, {}, set()

    # Reserve exact net changes first, then allocate remaining room in declaration order.
    def is_partial(entry):
        return isinstance(entry[1], Move) and entry[1].transfer.policy == 'up_to'

    for index, effect in sorted(enumerate(plan.effects), key=is_partial):
        if isinstance(effect, Move):
            move = effect.transfer
            name = _ledger(books, plan.roles, move)
            effects[index] = _transfer(books, move, name, roles, params, balances, claimed, trace=trace)
        else:
            edit = effect.write
            spec = _write_spec(state, books, plan, owners, edit)
            effects[index] = _write(state, edit, spec, refs, params, writes, program)
            if trace is not None and spec['type'] == 'Reference':
                for side in ('before', 'after'):
                    _reference(trace, state, spec['target'], effects[index][side])
    if balances:
        books.settle(balances)
    for (_, _, field), (props, value) in writes.items():
        props[field] = value
    return {'type': plan.record.type, 'effects': effects, 'captured': captured}
