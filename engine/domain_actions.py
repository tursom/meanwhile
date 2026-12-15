"""Explicit, component-only actions. Authorization and turn receipts belong to the caller."""

from copy import deepcopy
from functools import partial

from action_contract import Action
from domains.rulebook import LIMIT
import type_modules


LOT = 'inventory.Lot'
BOARD = 'production.JobBoard'
SPEC = 'production.Specification'
INSPECTION = 'production.Inspection'
MEMBERSHIP = 'organization.Membership'
STAFFING = 'organization.Staffing'
ADVANCEMENT = 'progression.Advancement'
PRACTICE = 'progression.Practice'
def _keys(data, required, optional=()):
    if not required <= data.keys() or data.keys() - required - set(optional):
        raise ValueError(f'动作字段不匹配，必填 {sorted(required)}，可选 {sorted(optional)}')


def _positive(value):
    if type(value) is not int or not 1 <= value <= LIMIT:
        raise ValueError('动作数量须为安全范围内的正整数')
    return value


def _component(state, owner, key):
    values = state['components'].get(owner, {}).get(key)
    if values is None:
        raise ValueError(f'{owner} 未挂载 {key}')
    return values


def _empty_lot(state, owner, quantity):
    if LOT in state['components'].get(owner, {}):
        raise ValueError(f'{owner} 已有批次，不能覆盖')
    return {LOT: {'quantity': quantity}}


def _consume(state, owner, quantity):
    available = _component(state, owner, LOT)['quantity']
    if quantity > available:
        raise ValueError(f'{owner} 批次不足')
    return {LOT: None if quantity == available else {'quantity': {'decrease': quantity}}}


def _inventory(state, roles, params, *, split):
    _keys(roles, {'source', 'target'}, {'actor'})
    _keys(params, {'quantity'} if split else set())
    source, target = roles['source'], roles['target']
    if source == target:
        raise ValueError('不能对同一批次拆分或合并')
    available = _component(state, source, LOT)['quantity']
    if split:
        quantity = _positive(params['quantity'])
        if quantity >= available:
            raise ValueError('拆分后原批次须有剩余')
        credit = _empty_lot(state, target, quantity)
    else:
        _component(state, target, LOT)
        quantity = available
        credit = {LOT: {'quantity': {'increase': quantity}}}
    return {source: _consume(state, source, quantity), target: credit}


def _batches(state, roles, params, *, start):
    key = 'inputs' if start else 'outputs'
    _keys(params, {key})
    lots = params[key]
    if not isinstance(lots, dict) or not lots or lots.keys() & {'job', 'actor'}:
        raise ValueError(f'{key} 须为非空的批次角色到件数的映射')
    _keys(roles, {'job', *lots}, {'actor'})
    job = roles['job']
    owners = {roles[name] for name in lots}
    if job in owners or len(owners) != len(lots):
        raise ValueError('工单与各批次须分别绑定不同主体')
    spec = _component(state, job, SPEC)
    board = _component(state, job, BOARD)
    inspection = state['components'][job].get(INSPECTION)
    if start:
        if board['phase'] != 'queued' or board['completion'] != 0:
            raise ValueError('只有进度为零的排队工单可以开工')
        if inspection and inspection['verdict'] != 'pending':
            raise ValueError('开工前质检须为待检')
        phase, edit = 'running', _consume
    else:
        if board['phase'] != 'running' or board['completion'] != 100:
            raise ValueError('只有进度为 100 的运行中工单可以完工')
        if inspection and inspection['verdict'] != 'pass':
            raise ValueError('工单未通过质检')
        phase, edit = 'finished', _empty_lot
    edits = {job: {BOARD: {'phase': phase}}}
    for name in sorted(lots):
        owner = roles[name]
        edits[owner] = edit(state, owner, _positive(lots[name]))
    if not start and sum(lots.values()) != spec['batch_size']:
        raise ValueError('产出总件数须等于计划批量')
    return edits


def _progress(state, roles, params, *, inspect):
    _keys(roles, {'job'}, {'actor'})
    _keys(params, {'verdict'} if inspect else {'points'})
    job = roles['job']
    board = _component(state, job, BOARD)
    if board['phase'] != 'running':
        raise ValueError('工单未运行')
    if not inspect:
        changes = {BOARD: {'completion': {'increase': _positive(params['points'])}}}
        if state['components'][job].get(INSPECTION, {}).get('verdict') == 'rework':
            changes[INSPECTION] = {'verdict': 'pending'}
        return {job: changes}
    if board['completion'] != 100 or _component(state, job, INSPECTION)['verdict'] != 'pending':
        raise ValueError('只有进度为 100 的待检工单可以质检')
    verdict = params['verdict']
    if verdict not in ('pass', 'rework', 'reject'):
        raise ValueError('无效的质检结论')
    changes = {INSPECTION: {'verdict': verdict}}
    if verdict == 'rework':
        changes[BOARD] = {'completion': 0}
    elif verdict == 'reject':
        changes[BOARD] = {'phase': 'cancelled'}
    return {job: changes}


def _endpoints(state, link):
    kind, _, key = link.partition(':')
    if kind == 'relationship':
        return tuple('character:' + who for who in key.split('->'))
    if kind == 'edge':
        edge = state['graph']['edges'][key]
        return edge['source'], edge['target']
    raise ValueError('成员资格须绑定关系或图边')


def _membership(state, roles, params, *, join):
    _keys(roles, {'actor', 'organization', 'membership'})
    _keys(params, set())
    actor, org, link = roles['actor'], roles['organization'], roles['membership']
    if actor == org or _endpoints(state, link) != (actor, org):
        raise ValueError('成员关系须由成员指向组织')
    if link.startswith('edge:') and not state['graph']['edges'][link[5:]].get('enabled', True):
        raise ValueError('成员关系已禁用')
    status = _component(state, link, MEMBERSHIP)['status']
    _component(state, org, STAFFING)
    if join:
        if status not in ('candidate', 'former'):
            raise ValueError('只有候选或离籍成员可以加入')
        # A native relationship and a graph edge can describe the same membership.
        for other, attached in state['components'].items():
            if (attached.get(MEMBERSHIP, {}).get('status') in ('active', 'suspended')
                    and _endpoints(state, other) == (actor, org)):
                raise ValueError('该成员已有在籍或暂停记录')
        status, op = 'active', 'increase'
    else:
        if status != 'active':
            raise ValueError('只有在籍成员可以退出')
        status, op = 'former', 'decrease'
    return {link: {MEMBERSHIP: {'status': status}}, org: {STAFFING: {'headcount': {op: 1}}}}


def _learn(state, roles, params, *, level_up):
    _keys(roles, {'actor'})
    actor = roles['actor']
    advancement = _component(state, actor, ADVANCEMENT)
    edit = {}
    changes = {ADVANCEMENT: edit}
    xp = advancement['xp']
    if level_up:
        _keys(params, {'xp_per_level'})
    else:
        _keys(params, {'xp'}, {'xp_per_level', 'discipline', 'mastery'})
        gained = _positive(params['xp'])
        xp += gained
        edit['xp'] = {'increase': gained}
        if 'mastery' in params or 'discipline' in params:
            practice = _component(state, actor, PRACTICE)
            if params.get('discipline') != practice['discipline']:
                raise ValueError('练习项目与当前项目不一致')
            changes[PRACTICE] = {'mastery': {'increase': _positive(params.get('mastery'))}}
    if 'xp_per_level' in params:
        levels = 1 + xp // _positive(params['xp_per_level']) - advancement['level']
        if levels > 0:
            edit['level'] = {'increase': levels}
        elif level_up:
            raise ValueError('累计经验未达到下一级')
    return {actor: changes}


def _apply(state, edits):
    # apply_components mutates sequentially. Stage only the owners of this action.
    current = state['components']
    staged = {ref: deepcopy(current[ref]) for ref in edits if ref in current}
    type_modules.apply_components({**state, 'components': staged}, edits, [])
    effects = []
    definitions = state['definitions']
    for owner, changes in edits.items():
        for key, patch in changes.items():
            fields = definitions['components'][key]['properties']
            before = current.get(owner, {}).get(key, {})
            after = staged.get(owner, {}).get(key, {})
            for alias in fields if patch is None else patch:
                if patch is not None:
                    # New attachments bypass edit_property, including its value checks.
                    field = definitions['properties'][fields[alias]]
                    type_modules.validate_property(state, owner, field, after[alias])
                old, new = before.get(alias), after.get(alias)
                if any(type(v) is int and abs(v) > LIMIT for v in (old, new)):
                    raise ValueError('动作整数溢出')
                effects.append({'owner': owner, 'field': f'{key}.{alias}', 'before': old, 'after': new})
    for owner in edits:
        if owner in staged:
            current[owner] = staged[owner]
        else:
            del current[owner]
    return effects


def apply_edits(state, edits):
    return _apply(state, edits)


_PLANS = {
    'inventory.SplitLot': partial(_inventory, split=True),
    'inventory.MergeLot': partial(_inventory, split=False),
    'production.Start': partial(_batches, start=True),
    'production.Finish': partial(_batches, start=False),
    'production.Advance': partial(_progress, inspect=False),
    'production.Inspect': partial(_progress, inspect=True),
    'organization.Join': partial(_membership, join=True),
    'organization.Leave': partial(_membership, join=False),
    'progression.Learn': partial(_learn, level_up=False),
    'progression.LevelUp': partial(_learn, level_up=True),
}
actions = frozenset(_PLANS)


def execute(state: dict, action: dict) -> list[dict]:
    """Apply one authorized action to a valid working snapshot, or raise ValueError."""
    request = Action.model_validate(action)
    if request.type not in actions:
        raise ValueError(f'未知领域动作：{request.type}')
    for owner in request.roles.values():
        if not type_modules._exists(state, owner):
            raise ValueError(f'动作主体不存在：{owner}')
    return _apply(state, _PLANS[request.type](state, request.roles, request.params))
