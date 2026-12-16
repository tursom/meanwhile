"""Change one or both shoes as a single native action."""

from copy import deepcopy
from types import SimpleNamespace

from action_contract import Action
import clothing
import modeling
import scenes
from scenes import check


def _shoe(garment, side):
    check(isinstance(garment, dict) and garment.get('slot') == 'shoes', '需要已绑定的鞋履')
    check(garment.get('side') in (side, 'either'), '鞋履左右不匹配')
    check(garment.get('fastening') in ('open', 'closed', 'none', 'locked'), '鞋履扣件无效')
    return garment


def _open(item, steps, step):
    garment = item['garment']
    check(garment['fastening'] != 'locked', '鞋履扣件已锁')
    if garment['fastening'] == 'closed':
        item['garment'] = {**garment, 'fastening': 'open'}
        steps.append(step)


def _fit(garment, length):
    result = modeling.compare_length(length, garment.get('min_mm'), garment.get('max_mm'))
    check(result not in ('too_small', 'too_large'), '脚长超出鞋履硬限')
    return result


def _publish(state, staged):
    # Coalesce intermediate inventory edits. Preserve native side effects (e.g.
    # lifecycle invalidation of nested items) and existing record identities.
    writes = []
    for group in ('characters', 'items'):
        for key, record in staged[group].items():
            owner = group[:-1] + ':' + key
            old = state[group].get(key)
            if old is None:
                writes.append((owner, '*', None, record))
            else:
                for field, value in record.items():
                    if old.get(field) != value:
                        writes.append((owner, field, old.get(field), value))
    if staged['world']['location'] != state['world']['location']:
        writes.append(('world', 'location', state['world']['location'], staged['world']['location']))
    check(len(writes) <= 64, '换鞋动作效果过多')
    effects = [dict(owner=owner, field=field, before=deepcopy(before), after=deepcopy(after))
               for owner, field, before, after in writes]
    for owner, field, _, value in writes:
        kind, _, key = owner.partition(':')
        if field == '*':
            state['items'][key] = value
            state['generations'][owner] = staged['generations'][owner]
        else:
            target = state['world'] if owner == 'world' else state[kind + 's'][key]
            target[field] = value
            if field == 'lifecycle':
                state['tracking']['stamps'].pop(owner, None)
    return effects


def execute(state: dict, request: Action, *, trace=None) -> list[dict]:
    """Apply an authorized, validated request without publishing partial steps."""
    import spatial_actions

    roles, params = request.roles, request.params
    sides = [side for side in ('left', 'right') if side in roles]
    check(request.type == 'clothing.ChangeFootwear' and sides and roles.keys() == {'actor', *sides}
          and params.keys() <= {'previous', 'previous_ids', 'empty_confirmed'}, '换鞋角色或参数不匹配')
    previous = params.get('previous', 'keep')
    check(previous in ('keep', 'at_feet'), '旧鞋去向无效')
    who = spatial_actions._ref(state, roles, 'actor', 'character')
    actor = state['characters'][who]
    check('inventory' in actor and 'outfit' in actor, '换鞋需要持有和穿戴能力')
    here = scenes.where(state, who)
    check(here in state['scenes'], '换鞋需要实际位置')
    attire = actor.get('attire') or {'description': '', 'worn': {}}
    worn = attire.get('worn', {})
    check(not actor['outfit'], '换鞋不能覆盖旧衣着记录')
    empty = params.get('empty_confirmed', False)
    check(type(empty) is bool, 'empty_confirmed 需要布尔值')
    if empty:
        check(all(side + '_shoe' not in worn for side in sides) and attire.get('description_slot') != 'shoes',
              '已穿鞋的部位不能声明为空')
    elif attire.get('description') and attire.get('description_slot') in (None, 'shoes'):
        check(all(side + '_shoe' in worn for side in sides), '请先用 clothing.Refine 明确旧鞋和剩余描述')
    ids = params.get('previous_ids', {})
    inline = {s for s in sides if 'garment' in worn.get(s + '_shoe', {})}
    check(isinstance(ids, dict) and ids.keys() == inline, 'previous_ids 必须逐侧对应待晋升的旧鞋')
    targets = {s: spatial_actions._ref(state, roles, s, 'item') for s in sides}
    check(len(set(targets.values())) == len(sides), '不能重复穿同一只鞋')
    owners = scenes.owners(state)
    rooms = scenes.item_rooms(state, owners)

    # Inventory actions replace whole fields. Isolate those records and the
    # stamp removals from native relocation, not the graph or unrelated profiles.
    staged = {**state, 'world': state['world'].copy(),
              'tracking': {**state['tracking'], 'stamps': state['tracking']['stamps'].copy()}}
    if ids:
        # TakeOff advances the promoted item's generation before the next step.
        staged['generations'] = state['generations'].copy()
    for group in ('characters', 'items'):
        staged[group] = {k: v.copy() for k, v in state[group].items()}
    actor = staged['characters'][who]
    actor['attire'] = {**attire, 'worn': worn.copy()}
    trial = SimpleNamespace(claims=set(), result={}) if trace is not None else None
    details = {}

    def apply(kind, item_role=None, **fields):
        refs = {'actor': roles['actor']}
        if item_role is not None:
            refs['item'] = 'item:' + item_role
        spatial_actions.execute(staged, dict(id=request.id, type=kind, params=fields, roles=refs), trace=trial)

    for side, key in targets.items():
        slot = side + '_shoe'
        old = actor['attire']['worn'].get(slot)
        item = staged['items'][key]
        check(rooms[key] == here and owners.get(key) in (None, who), '目标鞋履不可取用')
        if (item.get('location') or {}).get('target'):
            spatial_actions._accessible(staged, who, key)
        check(not any(k != slot and v.get('item') == key for k, v in worn.items()),
              '目标已占用其他穿戴部位')
        shoe = _shoe(item.get('garment'), side)
        level = modeling.level(state, 'footwear', 'item:' + key, roles['actor'])
        steps = []
        details[side] = dict(level=level, steps=steps)
        if old is not None:
            removal = {'key': slot}
            if side in inline:
                check('item' not in old, '旧鞋记录不唯一')
                prior = removal['item'] = ids[side]
                source = actor['attire']['worn'][slot] = old.copy()
            else:
                prior = old.get('item')
                check(owners.get(prior) == who, '只能脱下本人持有的鞋履')
                if prior == key:
                    steps.append('skip')
                    continue
                source = staged['items'][prior]
            _shoe(source.get('garment'), side)
            _open(source, steps, 'open_previous')
            apply('clothing.TakeOff', **removal)
            if side in inline:
                steps.append('promote')
            steps.append('take_off')
            if previous == 'at_feet':
                apply('inventory.Drop', prior)
                steps.append('drop')
        if key not in actor['inventory']:
            apply('inventory.PickUp', key)
            steps.append('pick_up')
        for hand, held in actor.get('hands', {}).items():
            if held == key:
                apply('inventory.Release', key, hand=hand)
                steps.append('release')
        _open(item, steps, 'open_target')
        fit = _fit(shoe, (attire.get('foot_mm') or {}).get(side))
        if level == 'detailed':
            details[side]['length'] = fit
        actor['attire']['worn'][slot] = {'item': key, 'rolled': []}
        steps.append('wear')

    clothing.Attire.model_validate(actor['attire'])
    clothing.validate(staged, actor)
    effects = _publish(state, staged)
    if trace is not None:
        trace.claims.update(trial.claims)
        trace.claims.update((row['owner'], row['field']) for row in effects)
        trace.result['footwear'] = dict(scene=here, previous=previous, sides=details)
    return effects
