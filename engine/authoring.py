"""Branch-local author edits. Transport verifies authority; ordinary turns only settle existing facts."""

from copy import deepcopy

from author_contract import Attach, AuthorState, Draft, Lock, Status
from contracts import for_registry
from state import management_step, patch, require
import type_modules
from type_system.registry import TypeRegistry


def exists(state, ref):
    if not isinstance(ref, str) or not ref:
        return False
    kind, _, key = ref.partition(':')
    if kind == 'status':
        return key in state.get('author', {}).get('statuses', {})
    if kind == 'event':
        return key in state['graph']['events']
    if kind in ('facility', 'local', 'detail'):
        room, _, name = key.partition(':')
        group = {'facility': 'facilities', 'local': 'locals', 'detail': 'details'}[kind]
        return name in (state['scenes'].get(room, {}).get(group) or {})
    return type_modules._exists(state, ref)


def _status(state, key):
    row = state.get('author', {}).get('statuses', {}).get(key)
    require(row is not None, f'状态不存在或已到期：{key}')
    return row


def _permit(policy, source):
    allowed = {'author': ('normal', 'rule_only', 'author_only'), 'rule': ('normal', 'rule_only'),
               'narrator': ('normal',)}
    require(policy in allowed[source], f'{source} 无权改写 {policy}，请先按授权解除限制')


def _root(state, target):
    seen = set()
    while target.startswith('status:'):
        require(target not in seen and len(seen) < 16, '状态嵌套循环或过深')
        seen.add(target)
        target = _status(state, target[7:])['target']
    require(exists(state, target), f'找不到设定主体：{target}')
    return target


def validate_status_op(state, op):
    spec = Attach.model_validate(op)
    require(not (spec.turns and spec.minutes), '状态期限只选 turns 或 minutes')
    root = _root(state, spec.target)
    type_modules.validate_property(state, root, {'audience': spec.audience, 'value': spec.value}, spec.value)
    return spec


def put_status(state, op, *, source='rule'):
    spec = validate_status_op(state, op)
    statuses = state['author']['statuses']
    data = spec.model_dump(exclude={'op', 'id', 'turns', 'minutes', 'stacking'})
    generation = state['generations'].get(spec.target)
    if spec.target.startswith('character:') and generation is None:
        generation = 1  # New avatar in the same management batch.
    data.update(source=source, generation=generation)
    if spec.minutes:
        data['until_minute'] = state['world']['elapsed_minutes'] + spec.minutes
    if spec.turns:
        data['until_turn'] = state['tracking']['turn'] + spec.turns
    row = Status.model_validate(data).model_dump()
    if old := statuses.get(spec.id):
        _permit(old['policy'], source)
        require(spec.stacking != 'reject', f'状态已存在：{spec.id}')
        require(all(row[k] == old[k] for k in row if k not in ('stacks', 'until_turn', 'until_minute', 'value')),
                '刷新只能改变原状态的值、层数和期限')
        require(type(old['value']) is type(row['value']), '状态值类型不一致')
        row['stacks'] = old['stacks'] + int(spec.stacking == 'stack')
    statuses[spec.id] = row


def remove_status(state, key, *, source='rule'):
    statuses = state['author']['statuses']
    _status(state, key)
    pending, removed = [key], []
    while pending:
        current = pending.pop()
        if source != 'expiry':
            _permit(statuses[current]['policy'], source)
        removed.append(current)
        pending.extend(k for k, row in statuses.items() if row['target'] == 'status:' + current)
    for current in removed:
        del statuses[current]
    for who, ref in state['author'].get('avatars', {}).items():
        if ref and ref.startswith('status:') and ref[7:] in removed:
            state['author']['avatars'][who] = None


def _address(state, target, field):
    require(exists(state, target) and isinstance(field, str) and field, '属性目标或字段无效')
    kind, _, key = target.partition(':')
    if kind == 'status':
        require(field == 'value', '只支持状态 value')
        return _status(state, key), field, 'status'
    component, _, alias = field.rpartition('.')
    if component in state['components'].get(target, {}):
        values = state['components'][target][component]
        require(alias in values, '组件字段不存在')
        return values, alias, 'component'
    if kind in ('node', 'edge'):
        values = state['graph'][kind + 's'][key]['properties']
        require(field in values, '图属性不存在')
        return values, field, 'graph'
    require(kind in ('character', 'relationship', 'world', 'scene', 'item', 'passage'), '该主体请挂载独立状态')
    values = state['world'] if kind == 'world' else state[kind + 's'][key]
    parts = field.split('.')
    for part in parts[:-1]:
        require(isinstance(values, dict) and part in values, f'属性路径不存在：{field}')
        values = values[part]
    require(isinstance(values, dict) and parts[-1] in values, f'属性不存在：{field}')
    return values, parts[-1], 'native'


def get_value(state, target, field):
    obj, key, _ = _address(state, target, field)
    require(type(obj[key]) in (str, int, bool, type(None)), '只支持标量属性')
    return obj[key]


def _write_native(state, target, field, value):
    kind, _, key = target.partition(':')
    # Reuse the native partial contract, but never impersonate spatial or economic actions.
    parts = field.split('.')
    require(parts[0] not in ('spatial', 'location', 'door', 'a', 'b', 'inventory', 'hands', 'cash',
                             'observation_sources', 'weekday', 'facilities', 'locals', 'details'),
            '受管字段需使用专用操作')
    edit = value
    for part in reversed(parts):
        edit = {part: edit}
    changes = {'world': edit} if kind == 'world' else {kind + 's': {key: edit}}
    validated = for_registry(state['definitions']).turn.model_validate(
        {'input': '[设定]', 'narration': '[设定]', 'minutes': 0, 'changes': changes})
    patch(state, validated.changes, state['definitions'])


def set_value(state, target, field, value, *, source='rule'):
    require(type(value) in (str, int, bool), '设定值须为标量')
    obj, key, kind = _address(state, target, field)
    old = get_value(state, target, field)
    require(old is None or type(old) is type(value), '不能改变已有属性的类型')
    locks = []
    for lock in state.get('author', {}).get('locks', {}).values():
        if (lock['target'], lock['field']) == (target, field):
            _permit(lock['policy'], source)
            require(obj[key] == lock['value'], '授权结算前已发生未许可的写入')
            locks.append(lock)
    if kind == 'status':
        _permit(obj['policy'], source)
        Status.model_validate({**obj, key: value})
        obj[key] = value
    elif kind == 'component':
        type_modules.apply_components(state, {target: {field.rpartition('.')[0]: {key: value}}}, [])
    elif kind == 'graph':
        from worldgraph import GraphEdits
        edits = GraphEdits.model_validate({'property_edits': {target: {field: value}}})
        edits._apply(state['graph'], state['definitions'])
    else:
        _write_native(state, target, field, value)
    for lock in locks:
        lock['value'] = value


def validate(state):
    import author_actors
    import author_rules
    data = state['author']
    for key, row in data['statuses'].items():
        _root(state, 'status:' + key)
        require(row['generation'] == state['generations'].get(row['target']), f'设定主体已更换代次：{key}')
    for lock in data['locks'].values():
        current = get_value(state, lock['target'], lock['field'])
        require(type(current) is type(lock['value']) and current == lock['value'],
                f"锁定属性不能改写：{lock['target']}.{lock['field']}")
    author_actors.validate(state)
    author_rules.validate(state)


def pinned(state):
    data = state.get('author', {})
    refs = {ref for ref in data.get('avatars', {}).values() if ref}
    refs.update(row['target'] for row in data.get('statuses', {}).values())
    for lock in data.get('locks', {}).values():
        refs.add(lock['target'])
        if lock['field'].startswith('extensions.'):
            refs.add(f"ext:{lock['target']}:{lock['field'].split('.')[1]}")
    for ref in tuple(refs):
        if ref.startswith('edge:'):
            edge = state['graph']['edges'][ref[5:]]
            refs.update((edge['source'], edge['target']))
    return refs


def settle(previous, state, edits, *, recorder=None):
    import author_actors
    import author_rules
    author_actors.detach_missing(previous, state)
    statuses = state['author']['statuses']
    for key, row in list(statuses.items()):
        if key in statuses and ((row['until_turn'] and row['until_turn'] <= state['tracking']['turn']) or
                                (row['until_minute'] and row['until_minute'] <= state['world']['elapsed_minutes'])):
            remove_status(state, key, source='expiry')
    for key, value in edits.items():
        if value is None:
            remove_status(state, key, source='narrator')
        else:
            set_value(state, 'status:' + key, 'value', value, source='narrator')
    return author_rules.settle(previous, state, recorder=recorder)


def _operation(state, op):
    import author_actors
    import author_rules
    kind = op.get('op')
    require(isinstance(kind, str), '缺少操作名 op')
    if kind in author_actors.OPS:
        return author_actors.apply(state, op)
    if kind in author_rules.OPS:
        return author_rules.apply(state, op)
    if kind == 'status':
        return put_status(state, op, source='author')
    if kind == 'install_types':
        import author_types
        return author_types.install(state, op)
    fields = {'mode': 'enabled', 'set': 'target field value', 'remove_status': 'id', 'policy': 'id policy',
              'lock': 'id target field policy', 'unlock': 'id', 'define': 'definitions',
              'component': 'target component values'}
    require(kind in fields and op.keys() == {'op', *fields[kind].split()}, f'未知操作或字段不匹配：{kind}')
    data = state['author']
    key = op.get('id')
    require('id' not in op or isinstance(key, str), 'id 应为字符串')
    if kind == 'mode':
        require(type(op['enabled']) is bool, 'enabled 应为布尔值')
        data['mode'] = op['enabled']
    elif kind == 'set':
        set_value(state, op['target'], op['field'], op['value'], source='author')
    elif kind == 'remove_status':
        remove_status(state, key, source='author')
    elif kind == 'policy':
        row = _status(state, key)
        row['policy'] = op['policy']
        Status.model_validate(row)
    elif kind == 'lock':
        require(key not in data['locks'] and isinstance(op['target'], str) and not op['target'].startswith('status:'),
                '锁重名或应使用状态 policy')
        value = get_value(state, op['target'], op['field'])
        data['locks'][key] = Lock(target=op['target'], field=op['field'], policy=op['policy'], value=value).model_dump()
    elif kind == 'unlock':
        require(key in data['locks'], '锁不存在')
        del data['locks'][key]
    elif kind == 'define':
        require(isinstance(op['definitions'], dict), 'definitions 必须是对象')
        TypeRegistry(state['definitions']).declare(op['definitions'])
        type_modules.install_graph(state)
    elif kind == 'component':
        require(isinstance(op['target'], str) and isinstance(op['component'], str), '主体和组件需为字符串')
        type_modules.apply_components(state, {op['target']: {op['component']: op['values']}}, [])


def apply(previous, draft):
    draft = Draft.model_validate(draft)
    state = deepcopy(previous)
    state.setdefault('author', AuthorState().model_dump())
    for op in draft.operations:
        _operation(state, op)
    from rewriting import protected
    require(protected(previous) == protected(state), '设定不能绕过受管存量转移')
    result = management_step(state, '[创世设定]', '设定已更新，游戏时间未推进。', previous=previous)
    result['turn']['changes']['author'] = draft.model_dump()
    return result
