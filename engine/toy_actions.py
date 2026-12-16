"""Materialize a toy item in one action, preserving snapshot invariants."""

from copy import deepcopy
import re

from action_contract import Action
import type_modules


KEY = re.compile(r'^[a-z][a-z0-9_-]{0,47}$')


def _fail(message):
    raise ValueError(message)


def execute(state: dict, request: Action, *, trace=None) -> list[dict]:
    roles, params = request.roles, request.params
    if roles.keys() != {'actor'} or params.keys() - {'item', 'name', 'components'} or not {'item', 'name'} <= params.keys():
        _fail('devices.MaterializeToy 角色或参数不匹配')
    actor_ref = roles['actor']
    if not actor_ref.startswith('character:') or actor_ref[10:] not in state['characters']:
        _fail('行动者须为已有人物')
    who = actor_ref[10:]
    actor = state['characters'][who]
    if 'inventory' not in actor or not isinstance(actor['inventory'], list):
        _fail('行动者没有随身物品栏')
    key = params['item']
    if not isinstance(key, str) or not KEY.fullmatch(key) or key in state['items']:
        _fail('玩具物品 ID 无效或已存在')
    name = params['name']
    if not isinstance(name, str) or not name.strip() or len(name) > 256:
        _fail('玩具名称无效')
    components = params.get('components', {})
    if not isinstance(components, dict) or any(
            not isinstance(component, str) or not isinstance(values, dict)
            for component, values in components.items()):
        _fail('玩具组件配置无效')
    owner = 'item:' + key
    record = {'name': name, 'lifecycle': None, 'location': None, 'temperature': None, 'extensions': {}}
    staged = {
        **state,
        'items': {**state['items'], key: record},
        'characters': {**state['characters'], who: {**actor, 'inventory': [*actor['inventory'], key]}},
        'components': {**state['components']},
        'generations': {**state.get('generations', {}), owner: 1},
    }
    if components:
        type_modules.apply_components(staged, {owner: deepcopy(components)}, [])
    type_modules.validate(staged)
    effects = [
        {'owner': owner, 'field': '*', 'before': None, 'after': deepcopy(record)},
        {'owner': actor_ref, 'field': 'inventory', 'before': deepcopy(actor['inventory']),
         'after': copy_inventory(staged['characters'][who]['inventory'])},
    ]
    for component, values in components.items():
        effects.append({'owner': owner, 'field': component, 'before': None, 'after': deepcopy(values)})
    state['items'][key] = record
    actor['inventory'] = staged['characters'][who]['inventory']
    if components:
        state.setdefault('components', {})[owner] = deepcopy(components)
    state.setdefault('generations', {})[owner] = 1
    if trace is not None:
        trace.claims.update((row['owner'], row['field']) for row in effects)
        trace.result['materialized'] = {'item': owner, 'name': name, 'components': sorted(components)}
    return effects


def copy_inventory(value):
    return list(value)
