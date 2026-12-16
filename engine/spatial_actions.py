"""Authorized spatial actions lowered to the same native edits as routes/changes."""

from copy import deepcopy

from action_contract import Action
from contracts import for_registry
import clothing
import scenes
from scenes import check


actions = frozenset({
    'spatial.Move', 'spatial.SetDoor',
    'inventory.PickUp', 'inventory.Drop', 'inventory.Give', 'inventory.Hold', 'inventory.Release',
    'equipment.Wear', 'equipment.TakeOff', *clothing.ACTIONS,
    'devices.MaterializeToy',
})


def _ref(state, roles, role, kind):
    value = roles.get(role, '')
    prefix, _, key = value.partition(':')
    check(prefix == kind and key and key in state[kind + 's'], f'{role} 需要已有的 {kind} 引用')
    return key


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _accessible(state, who, key):
    """A nested item in someone else's inventory is not loose in the room."""
    holders = scenes.owners(state)
    seen = set()
    while key is not None:
        check(key in state['items'] and key not in seen, '容器不存在或循环嵌套')
        seen.add(key)
        check(key not in holders or holders[key] == who, '不能直接取放他人随身容器中的物品')
        key = (state['items'][key].get('location') or {}).get('target')


def _plan(state, request):
    kind, roles, params = request.type, request.roles, request.params
    check(kind in actions, f'未知原生动作：{kind}')
    who = _ref(state, roles, 'actor', 'character')
    actor = state['characters'][who]

    def expect(extra_roles=(), fields=()):
        check(roles.keys() == {'actor', *extra_roles} and params.keys() == set(fields),
              f'{kind} 的角色或参数不匹配')

    if kind == 'spatial.Move':
        expect(fields=['route'])
        route = params['route']
        check(isinstance(route, list) and all(map(_text, route)), 'route 需要场景 ID 数组')
        return {who: route}, {}
    if kind == 'spatial.SetDoor':
        expect(fields=['passage', 'door'])
        key = params['passage']
        check(_text(key) and key in state['passages'], '未知通道')
        edge = state['passages'][key]
        check(scenes.where(state, who) in (edge['a'], edge['b']), '行动者不在通道端点')
        return {}, {'passages': {key: {'door': params['door']}}}

    edits = {}
    people = {who: edits}
    changes = {'characters': people}
    if kind in ('equipment.Wear', 'equipment.TakeOff'):
        check('outfit' in actor, f'{who} 没有穿戴能力')
        check('attire' not in actor, '结构衣着请使用 clothing 动作')
        slot = params.get('slot')
        check(_text(slot), '穿戴部位不能为空')
        outfit = edits['outfit'] = actor['outfit'].copy()
        if kind == 'equipment.TakeOff':
            expect(fields=['slot'])
            check(slot in outfit, '该部位没有穿戴记录')
            del outfit[slot]
        elif 'item' in roles:
            expect(['item'], ['slot'])
            item = _ref(state, roles, 'item', 'item')
            check('garment' not in state['items'][item], '衣物实例请使用 clothing.Wear')
            check(item in actor.get('inventory', ()), '只能穿戴本人持有的物品')
            outfit[slot] = state['items'][item]['name']
        else:
            expect(fields=['slot', 'text'])
            check(_text(params['text']), '穿戴描述不能为空')
            outfit[slot] = params['text']
        return {}, changes

    key = _ref(state, roles, 'item', 'item')
    check('inventory' in actor, f'{who} 没有随身物品栏')
    inventory = actor['inventory']
    if kind == 'inventory.PickUp':
        expect(['item'])
        check(key not in inventory, '物品已在随身物品栏')
        _accessible(state, who, key)
        edits['inventory'] = [*inventory, key]
        return {}, changes

    check(key in inventory, f'{who} 未持有该物品')
    if kind != 'inventory.Release':
        check(not clothing.wearing(actor, key), '请先脱下穿着中的物品')
    if kind in ('inventory.Hold', 'inventory.Release'):
        expect(['item'], ['hand'])
        hand = params['hand']
        check('hands' in actor and hand in ('left', 'right'), '需要可用的 left 或 right 手位')
        hold = kind == 'inventory.Hold'
        check(actor['hands'].get(hand) == (None if hold else key), '手位已占用或物品不匹配')
        edits['hands'] = {**actor['hands'], hand: key if hold else None}
        return {}, changes

    # Release and transfer the very same instance as one edit. Never clone an item.
    edits['inventory'] = [item for item in inventory if item != key]
    if key in actor.get('hands', {}).values():
        edits['hands'] = {hand: None if item == key else item for hand, item in actor['hands'].items()}
    if kind == 'inventory.Give':
        expect(['item', 'recipient'])
        other = _ref(state, roles, 'recipient', 'character')
        receiver = state['characters'][other]
        check(other != who and 'inventory' in receiver, '需要另一位有随身物品栏的接收者')
        people[other] = {'inventory': [*receiver['inventory'], key]}
    else:
        expect(['item'], ['location'] if params else [])
        if params:
            placement = for_registry(state['definitions']).resolve('spatial.Placement')
            loc = placement.model_validate(params['location'], context=state).model_dump()
            _accessible(state, who, loc['target'])
            changes['items'] = {key: {'location': loc}}
    return {}, changes


def execute(state: dict, action: dict, *, trace=None) -> list[dict]:
    """Apply one action atomically. The caller owns authorization and queue rollback."""
    request = Action.model_validate(action)
    if request.type == 'devices.MaterializeToy':
        import toy_actions
        return toy_actions.execute(state, request, trace=trace)
    if request.type in clothing.ACTIONS:
        _ref(state, request.roles, 'actor', 'character')
        if request.type == 'clothing.ChangeFootwear':
            import footwear_action
            return footwear_action.execute(state, request, trace=trace)
        return clothing.execute(state, request, trace=trace)
    routes, changes = _plan(state, request)
    # Native settlement replaces whole fields (including gaze and location), never
    # mutates their contents. Share profiles, graph, extensions and unrelated data.
    staged = {**state, 'world': state['world'].copy()}
    groups = ('characters', 'items', 'passages')
    for group in groups:
        edits = changes.get(group, {})
        staged[group] = {key: {**record, **edits.get(key, {})} for key, record in state[group].items()}
    touched = scenes.apply_native(state, staged, routes, changes, trace=trace)
    if trace is not None:
        # Assignments that leave the old value unchanged have no public effect row.
        for group, edits in changes.items():
            for key, patch in edits.items():
                trace.claims.update((f'{group[:-1]}:{key}', field) for field in patch)
        trace.claims.update(('scene:' + room, 'last_updated') for room in touched)
    writes = []
    for group in groups:
        for key, record in staged[group].items():
            old = state[group][key]
            for field, value in record.items():
                if old.get(field) != value:
                    writes.append((f'{group[:-1]}:{key}', old, field, value))
    if staged['world']['location'] != state['world']['location']:
        writes.append(('world', state['world'], 'location', staged['world']['location']))
    check(len(writes) <= 64, '原生动作效果过多')
    effects = [{'owner': ref, 'field': field, 'before': deepcopy(old.get(field)), 'after': deepcopy(value)}
               for ref, old, field, value in writes]
    for ref, record, field, value in writes:
        record[field] = value
        if field == 'lifecycle':
            # The staged copy shares tracking. Retire clocks only after all checks pass.
            state['tracking']['stamps'].pop(ref, None)
    for room in touched:
        state['scenes'][room]['last_updated'] = state['world']['elapsed_minutes']
    return effects
