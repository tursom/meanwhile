"""Native building actions on the turn's private snapshot.

Receipts retain the request type, actor and input roles. Only a successful
allocation adds item/product to roles, generations and captured (generation).
captured.status is success or blocked; quantities are actual, not requested.
"""

import json

from pydantic import TypeAdapter

from domains import lifecycle
from transform_units import checked


MATERIALIZE = 'building.Materialize'
PROCESS = 'building.Process'
DRAIN = 'building.Drain'
actions = frozenset({MATERIALIZE, PROCESS, DRAIN})
DEVICE = 'reality.Device'
RESERVOIR = 'reality.Reservoir'
MATERIAL = 'reality.Material'
MANAGED = frozenset({DEVICE, RESERVOIR, MATERIAL})
_key = TypeAdapter(lifecycle.Key).validate_python


def check(ok, message):
    if not ok:
        raise ValueError(message)


def enabled(state):
    config = state.get('resources', {}).get('building')
    return isinstance(config, dict) and config.get('enabled') is True


def _managed(state):
    for ref, attached in state['components'].items():
        names = MANAGED.intersection(attached)
        if names:
            yield ref, {name: attached[name] for name in names}


def protected(state):
    if enabled(state):
        # Detached, including type distinctions such as 1 vs true. Lifecycle
        # can produce ordinary details/groups, but must never remove stock.
        config = state['resources']['building']
        return json.dumps([config.get('sources', {}), config.get('used', []), dict(_managed(state))],
                          sort_keys=True, allow_nan=False)


def _text(value):
    check(isinstance(value, str) and value.strip(), '构建名称或类别不能为空')
    return value


def _template(config, key):
    template = config['templates'].get(_text(key))
    check(template and template.get('kind') in ('device', 'ordinary'), '未装配有效物品模板')
    return template


def _reservoir(water, capacity):
    check(checked(water) <= checked(capacity), '水量不能超过容量')
    return {'water_ml': water, 'capacity_ml': capacity}


def validate(state):
    if not enabled(state):
        return
    config = state['resources']['building']
    for ref, parts in _managed(state):
        check(ref.startswith('item:') and ref[5:] in state['items'], '受管组件只能挂载于物品')
        if RESERVOIR in parts:
            tank = parts[RESERVOIR]
            _reservoir(tank.get('water_ml'), tank.get('capacity_ml'))
        if DEVICE in parts:
            check(_template(config, parts[DEVICE].get('kind'))['kind'] == 'device', '设备模板无效')
        if MATERIAL in parts:
            _text(parts[MATERIAL].get('kind'))
            checked(parts[MATERIAL].get('portions'))
    for spec in state['rewrites']['transforms'].values():
        check(spec.get('record', {}).get('type') not in actions, '不能伪造构建回执')
        for effect in spec.get('effects', []):
            check(effect.get('write', {}).get('component') not in MANAGED, '变换不能改写受管组件')


def _allocation(state, value):
    key = _key(value, strict=True)
    check(key not in state['items'], f'物品 ID 已存在：{key}')
    return key


def reserve(state, request):
    """Reserve even a blocked product's ID, but do not create or bind it."""
    allocated = set()
    for action in request.actions:
        if action.type in (MATERIALIZE, PROCESS):
            role = 'item' if action.type == MATERIALIZE else 'product'
            key = _allocation(state, action.params.get(role))
            check(key not in allocated, f'重复分配物品：{key}')
            allocated.add(key)
    return allocated


def check_manual(state, request, allocated):
    """Check against the placement that the ordinary patch would actually edit."""
    config = state['resources']['building']
    locked = set()
    for ref, _ in _managed(state):
        key = ref[5:]
        while key and key not in locked:
            locked.add(key)
            key = (state['items'][key].get('location') or {}).get('target')
    locked.update(allocated)
    for key, edit in request.changes.get('items', {}).items():
        check(key in state['items'], '新物品须通过构建动作创建')
        check(key not in locked, '不能手写受管物品或其容器')
        extensions = edit.get('extensions')
        if extensions:
            check(not {'kind', 'portions', 'water_ml', 'capacity_ml'}.intersection(extensions.root),
                  '不能用扩展代替受管属性')
    for who, edit in request.changes.get('characters', {}).items():
        if 'inventory' in edit:
            before = set(state['characters'][who].get('inventory', ()))
            check(not locked.intersection(before ^ set(edit['inventory'])), '受管物品须通过动作取放')
    for scene, edit in request.changes.get('scenes', {}).items():
        if 'details' in edit:
            for key in edit['details'].root:
                source = f'{scene}.{key}'
                check(source not in config['sources'] and source not in config['groups'], '不能手写受管背景')
    for ref, edits in request.components.items():
        check(isinstance(edits, dict) and not MANAGED.intersection(edits), '不能手写受管组件')
        check(not (ref.startswith('item:') and ref[5:] in locked), '不能手写受管物品组件')


def _create(state, role, key, scene, name, parts, result):
    ref = 'item:' + key
    record = {'name': name, 'extensions': {}, 'lifecycle': None, 'temperature': None,
              'location': {'scene': scene, 'relation': 'at', 'target': None, 'anchor': None}}
    state['items'][key] = record
    if parts:
        state['components'][ref] = parts
    result['created'] = role, ref
    result['effects'].append({'owner': ref, 'field': '*', 'before': None, 'after': record, 'components': parts})


def _materialize(state, config, scene, params, result):
    params = params.copy()
    life = lifecycle.EntityLife.model_validate(params.pop('lifecycle')) if 'lifecycle' in params else None
    key = _allocation(state, params.get('item'))
    captured = result['captured']
    parts = {}
    if 'detail' in params:
        check(params.keys() in ({'item', 'detail'}, {'item', 'detail', 'revision'}), '晋升参数无效')
        detail = _key(params['detail'], strict=True)
        revision = checked(params['revision']) if 'revision' in params else None
        source = f'{scene}.{detail}'
        details = state['scenes'][scene]['details']
        check(detail in details, '当前场景没有该背景')
        before = details[detail]
        entry = config['sources'].get(source, {})
        group = config['groups'].get(source)
        check(not (entry and group), '背景不能同时绑定单体和集合来源')
        template = entry.get('template')
        if entry:
            spec = _template(config, template)
            if spec['kind'] == 'device':
                parts[DEVICE] = {'kind': template}
            if 'water_ml' in entry or 'capacity_ml' in entry:
                check(DEVICE in parts, '储液来源必须是设备')
                parts[RESERVOIR] = _reservoir(entry.get('water_ml'), entry.get('capacity_ml'))
        captured.update(decision='promote_detail', source={'scene': scene, 'key': detail},
                        ambiguous=entry.get('ambiguous', not entry), water_ml=entry.get('water_ml', 0))
        text = lifecycle.take_detail(state, scene, detail, revision=revision)
        name = _text(entry['name'] if entry else group['name'] if group else text)
        config['sources'].pop(source, None)
        result['effects'].append({'owner': 'scene:' + scene, 'field': 'details.' + detail,
                                  'before': before, 'after': details.get(detail)})
    else:
        check(params.keys() in ({'item', 'template'}, {'item', 'template', 'name'}), '补全参数无效')
        template = params['template']
        spec = _template(config, template)
        name = _text(spec['name'])
        policy = config['policies'].get(scene, 'forbidden')
        if 'name' in params:
            check(policy == 'commonsense' and template == 'ordinary' and spec['kind'] == 'ordinary',
                  '仅常识补全的普通物品允许指定名称')
            name = TypeAdapter(lifecycle.Detail).validate_python(params['name'], strict=True)
        if policy == 'listed':
            slot = f'{scene}.{template}'
            check(template in config['catalog'].get(scene, []) and slot not in config['used'], '清单无可用条目')
            config['used'].append(slot)
        else:
            check(policy == 'commonsense' and spec['kind'] == 'ordinary', '场景禁止补全此物品')
        captured.update(decision='complete', policy=policy)
        if spec['kind'] == 'device':
            parts[DEVICE] = {'kind': template}
    captured['template'] = template
    _create(state, 'item', key, scene, name, parts, result)
    if life:
        check(not parts, '受管库存和设备须持久保留')
        check(not life.detail or life.detail.scene == scene, '降级目标不在当前场景')
        state['items'][key]['lifecycle'] = life.model_dump()


def _consume(result, ref, component, values, field, amount):
    before = values[field]
    values[field] -= amount
    result['effects'].append({'owner': ref, 'field': component + '.' + field,
                              'before': before, 'after': values[field]})


def _operate(state, config, scene, who, action, result):
    import scenes
    import spatial_actions

    roles, params = action['roles'], action['params']
    process = action['type'] == PROCESS
    check(params.keys() == ({'recipe', 'product'} if process else set()), '设备动作参数无效')
    rooms = scenes.item_rooms(state)
    for role, ref in roles.items():
        if role == 'actor':
            continue
        check(ref.startswith('item:') and rooms.get(ref[5:]) == scene, '设备和材料必须在行动者所在场景')
        spatial_actions._accessible(state, who, ref[5:])
        result['reads'].add((ref, 'location'))

    device = roles['device']
    parts = state['components'].get(device, {})
    check(DEVICE in parts and RESERVOIR in parts, '需要带储液组件的设备')
    tank = parts[RESERVOIR]
    _reservoir(tank['water_ml'], tank['capacity_ml'])
    result['reads'].update(((device, DEVICE), (device, RESERVOIR)))
    captured = result['captured']
    if not process:
        captured['discarded_ml'] = tank['water_ml']
        _consume(result, device, RESERVOIR, tank, 'water_ml', tank['water_ml'])
        return

    product = _allocation(state, params['product'])
    recipe = config['recipes'].get(_text(params['recipe']))
    check(recipe is not None, '未装配配方')
    water, portions = checked(recipe['water_ml'], positive=True), checked(recipe['portions'], positive=True)
    name = _text(recipe['product'])
    ingredient = roles['ingredient']
    material = state['components'].get(ingredient, {}).get(MATERIAL)
    check(ingredient != device and material and material['kind'] == recipe['ingredient'], '材料品类与配方不符')
    result['reads'].add((ingredient, MATERIAL))
    available = checked(material['portions'])
    if tank['water_ml'] < water or available < portions:
        reason = 'insufficient_water' if tank['water_ml'] < water else 'insufficient_ingredient'
        captured.update(status='blocked', reason=reason, water_ml=0, portions=0)
        return
    _consume(result, device, RESERVOIR, tank, 'water_ml', water)
    _consume(result, ingredient, MATERIAL, material, 'portions', portions)
    captured.update(water_ml=water, portions=portions)
    _create(state, 'product', product, scene, name, {MATERIAL: {'kind': name, 'portions': 1}}, result)


def execute(state, action):
    import scenes

    check(enabled(state), '本世界未启用受管构建')
    kind, roles = action['type'], action['roles']
    expected = {MATERIALIZE: {'actor'}, PROCESS: {'actor', 'device', 'ingredient'}, DRAIN: {'actor', 'device'}}
    check(roles.keys() == expected.get(kind) and roles['actor'].startswith('character:'), '构建动作角色不匹配')
    who = roles['actor'][10:]
    scene = scenes.where(state, who)
    check(scene in state['scenes'], '行动者没有物理位置')
    config = state['resources']['building']
    result = {'effects': [], 'reads': {(roles['actor'], 'spatial')},
              'captured': {'status': 'success', 'scene': scene}}
    if kind == MATERIALIZE:
        _materialize(state, config, scene, action['params'], result)
    else:
        _operate(state, config, scene, who, action, result)
    return result
