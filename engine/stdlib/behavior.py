"""标准库动作实现：只生成组件编辑，由调用方统一校验、提交和记录前后值。"""

from domains.rulebook import LIMIT


CONSENT = 'intimacy.Consent'
AFTERCARE = 'intimacy.Aftercare'
AROUSAL = 'sexuality.Arousal'
CLIMAX = 'sexuality.Climax'
RECOVERY = 'sexuality.Recovery'
DILATION = 'sexuality.Dilation'
INSERTION = 'sexuality.Insertion'
SCROTUM = 'sexuality.Scrotum'
CHASTITY = 'devices.Chastity'
DEVICE_CONTROL = 'devices.DeviceControl'
DEVICE_HYGIENE = 'devices.DeviceHygiene'
RESTRAINT = 'devices.Restraint'
INSERTABLE = 'devices.Insertable'
WEIGHT = 'devices.Weight'
FLUID_DEPOSIT = 'fluids.FluidDeposit'
FLUID_BATCH = 'fluids.FluidBatch'
COVERAGE = 'exposure.Coverage'
VISIBLE_STATE = 'exposure.VisibleState'
EDGE_PLAY = 'play.EdgePlay'
SUSPENSION = 'play.Suspension'
PHYSIOLOGY_RESERVOIR = 'physiology.Reservoir'
PHYSIOLOGY_BLADDER = 'physiology.Bladder'


def _keys(data, required, optional=()):
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - required - set(optional):
        raise ValueError(f'动作字段不匹配，必填 {sorted(required)}，可选 {sorted(optional)}')


def _positive(value):
    if type(value) is not int or not 1 <= value <= LIMIT:
        raise ValueError('动作数量须为安全范围内的正整数')
    return value


def _nonnegative(value):
    if type(value) is not int or not 0 <= value <= LIMIT:
        raise ValueError('动作数值须为安全范围内的非负整数')
    return value


def _component(state, owner, key):
    values = state['components'].get(owner, {}).get(key)
    if values is None:
        raise ValueError(f'{owner} 未挂载 {key}')
    return values


def _set_fields(state, roles, params, role, key, fields):
    _keys(roles, {role})
    if not isinstance(params, dict) or not params or params.keys() - fields:
        raise ValueError(f'动作字段不匹配，可选 {sorted(fields)}')
    owner = roles[role]
    if key not in state['components'].get(owner, {}) and set(params) != fields:
        raise ValueError(f'首次挂载 {key} 需要完整字段')
    return {owner: {key: dict(params)}}


def consent(state, roles, params):
    return _set_fields(state, roles, params, 'actor', CONSENT, {'state', 'scope', 'note'})


def aftercare(state, roles, params):
    return _set_fields(state, roles, params, 'actor', AFTERCARE, {'level', 'state', 'notes'})


def stimulate(state, roles, params):
    _keys(roles, {'subject'})
    allowed = {'arousal', 'pleasure', 'overstimulation'}
    if not isinstance(params, dict) or not params or params.keys() - allowed:
        raise ValueError(f'动作字段不匹配，可选 {sorted(allowed)}')
    patch = {alias: {'increase': amount} for alias, raw in params.items()
             if (amount := _nonnegative(raw))}
    if not patch:
        raise ValueError('刺激至少需要一项正增量')
    _component(state, roles['subject'], AROUSAL)
    return {roles['subject']: {AROUSAL: patch}}


def climax(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, set())
    subject = roles['subject']
    current = _component(state, subject, CLIMAX)
    if current['phase'] not in ('aroused', 'edging'):
        raise ValueError('只有兴奋或临界状态可以结算高潮')
    return {subject: {CLIMAX: {'phase': 'climax', 'orgasms': {'increase': 1}}}}


def recover(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'minutes'})
    minutes = _positive(params['minutes'])
    subject = roles['subject']
    recovery = _component(state, subject, RECOVERY)
    patch = {}
    if recovery['cooldown']:
        patch['cooldown'] = max(0, recovery['cooldown'] - minutes)
    for field in ('fatigue', 'soreness'):
        if recovery[field]:
            patch[field] = {'decrease': min(recovery[field], minutes)}
    if not patch:
        raise ValueError('当前没有需要恢复的疲劳或冷却')
    return {subject: {RECOVERY: patch}}


def insert(state, roles, params):
    _keys(roles, {'subject', 'object'})
    _keys(params, {'depth', 'girth'})
    depth, girth = _positive(params['depth']), _positive(params['girth'])
    subject, obj = roles['subject'], roles['object']
    if not obj.startswith('item:') or obj[5:] not in state['items']:
        raise ValueError('插入物须为已存在物品')
    if INSERTION in state['components'].get(subject, {}):
        raise ValueError('已有插入状态，不能重复挂载')
    if DILATION in state['components'].get(subject, {}):
        if girth > state['components'][subject][DILATION]['trained']:
            raise ValueError('插入围度超过已训练上限')
    return {subject: {INSERTION: {'object': obj[5:], 'depth': depth, 'girth': girth, 'state': 'inserted'}}}


def withdraw(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, set())
    subject = roles['subject']
    _component(state, subject, INSERTION)
    return {subject: {INSERTION: None}}


def stretch(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'diameter'})
    diameter = _nonnegative(params['diameter'])
    subject = roles['subject']
    dilation = _component(state, subject, DILATION)
    if diameter > dilation['trained']:
        raise ValueError('当前口径不能超过已训练上限')
    if diameter == dilation['current']:
        raise ValueError('口径没有变化')
    return {subject: {DILATION: {'current': diameter}}}


def chastity(state, roles, params, *, unlock):
    _keys(roles, {'actor', 'device'})
    _keys(params, set())
    actor, device = roles['actor'], roles['device']
    current = _component(state, device, CHASTITY)
    actor_id = actor.partition(':')[2] or actor
    if current['keyholder'] != actor_id:
        raise ValueError('只有钥匙持有人可以锁定或解锁')
    expected, new = ('locked', 'unlocked') if unlock else ('unlocked', 'locked')
    if current['state'] != expected:
        raise ValueError('贞操锁状态不匹配')
    return {device: {CHASTITY: {'state': new}}}


def intensity(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, {'intensity'})
    value = _nonnegative(params['intensity'])
    device = roles['device']
    control = _component(state, device, DEVICE_CONTROL)
    if value > control['max_intensity']:
        raise ValueError('强度超过设备安全上限')
    if value == control['intensity']:
        raise ValueError('强度没有变化')
    return {device: {DEVICE_CONTROL: {'intensity': value}}}


def clean_device(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, set())
    device = roles['device']
    hygiene = _component(state, device, DEVICE_HYGIENE)
    if hygiene['state'] == 'clean' and hygiene['uses_since_clean'] == 0:
        raise ValueError('设备已经是清洁状态')
    return {device: {DEVICE_HYGIENE: {'state': 'clean', 'uses_since_clean': 0}}}


def restraint(state, roles, params, *, apply):
    _keys(roles, {'device'})
    _keys(params, set())
    device = roles['device']
    current = _component(state, device, RESTRAINT)
    if apply:
        if current['state'] not in ('stored', 'removed'):
            raise ValueError('束缚具已经处于使用状态')
        status = 'applied'
    else:
        if current['state'] != 'applied':
            raise ValueError('束缚具未在使用中')
        status = 'removed'
    return {device: {RESTRAINT: {'state': status}}}


def insertable(state, roles, params, *, apply):
    _keys(roles, {'device'})
    _keys(params, set())
    device = roles['device']
    current = _component(state, device, INSERTABLE)
    if apply:
        if current['status'] not in ('stored', 'removed'):
            raise ValueError('插入物已经处于使用状态')
        status = 'applied'
    else:
        if current['status'] not in ('applied', 'active'):
            raise ValueError('插入物未在使用中')
        status = 'removed'
    return {device: {INSERTABLE: {'status': status}}}


def attach_weight(state, roles, params, *, remove):
    _keys(roles, {'device', 'target'})
    _keys(params, set())
    device, target = roles['device'], roles['target']
    weight = _component(state, device, WEIGHT)
    scrotum = _component(state, target, SCROTUM)
    if remove:
        if weight['status'] != 'applied':
            raise ValueError('坠重未处于使用状态')
        if scrotum['load'] < weight['mass']:
            raise ValueError('目标当前负重不足，不能移除该重量')
        load = scrotum['load'] - weight['mass']
        status = 'removed'
    else:
        if weight['status'] not in ('stored', 'removed'):
            raise ValueError('坠重已经处于使用状态')
        load = scrotum['load'] + weight['mass']
        status = 'applied'
    if load > LIMIT:
        raise ValueError('负重溢出')
    return {device: {WEIGHT: {'status': status}}, target: {SCROTUM: {'load': load}}}


def transfer_deposit(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    source, target = roles['source'], roles['target']
    if source == target:
        raise ValueError('转移双方不能相同')
    for key in (FLUID_DEPOSIT, FLUID_BATCH):
        source_component = state['components'].get(source, {}).get(key)
        target_component = state['components'].get(target, {}).get(key)
        if source_component and target_component:
            break
    else:
        raise ValueError('两端须挂载同一种流体批次组件')
    if source_component['substance'] != target_component['substance']:
        raise ValueError('只能转移同种物质')
    if amount > source_component['volume']:
        raise ValueError('来源流体不足')
    total = target_component['volume'] + amount
    if total > LIMIT:
        raise ValueError('转移后数量溢出')
    return {source: {key: {'volume': source_component['volume'] - amount}},
            target: {key: {'volume': total}}}


def consume_deposit(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    deposit = _component(state, owner, FLUID_DEPOSIT)
    if amount > deposit['volume']:
        raise ValueError('流体残留不足')
    volume = deposit['volume'] - amount
    patch = {'volume': volume}
    if volume == 0:
        patch['condition'] = 'absorbed'
    return {owner: {FLUID_DEPOSIT: patch}}


def clean_deposit(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, set())
    owner = roles['owner']
    deposit = _component(state, owner, FLUID_DEPOSIT)
    if deposit['condition'] == 'cleaned' and deposit['volume'] == 0:
        raise ValueError('残留已经清理')
    return {owner: {FLUID_DEPOSIT: {'condition': 'cleaned', 'volume': 0}}}


def coverage(state, roles, params, *, displace):
    _keys(roles, {'owner'})
    _keys(params, set())
    owner = roles['owner']
    current = _component(state, owner, COVERAGE)
    if displace:
        if current['state'] != 'worn':
            raise ValueError('只有穿着的覆盖物可以移开')
        status = 'displaced'
    else:
        if current['state'] not in ('displaced', 'removed'):
            raise ValueError('覆盖物不在可恢复状态')
        status = 'worn'
    return {owner: {COVERAGE: {'state': status}}}


def wet_coverage(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'increase'})
    increase = _positive(params['increase'])
    owner = roles['owner']
    current = _component(state, owner, COVERAGE)
    wetness = current['wetness'] + increase
    if wetness > 100:
        raise ValueError('潮湿程度不能超过 100')
    patch = {'wetness': wetness}
    if wetness == 100:
        patch['state'] = 'soaked'
    return {owner: {COVERAGE: patch}}


def visible_state(state, roles, params):
    return _set_fields(state, roles, params, 'owner', VISIBLE_STATE,
                       {'bulge', 'outline', 'wet_patch', 'visible_device'})


def edge_play(state, roles, params, *, end):
    _keys(roles, {'subject'})
    _keys(params, set())
    subject = roles['subject']
    current = _component(state, subject, EDGE_PLAY)
    if end:
        if current['state'] not in ('active', 'paused'):
            raise ValueError('高风险协议未在运行中')
        status = 'ended'
    else:
        if current['state'] != 'declared':
            raise ValueError('高风险协议须先声明再启动')
        status = 'active'
    return {subject: {EDGE_PLAY: {'state': status}}}


def suspension_tension(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'tension'})
    value = _nonnegative(params['tension'])
    subject = roles['subject']
    current = _component(state, subject, SUSPENSION)
    if current['state'] not in ('active', 'emergency'):
        raise ValueError('悬吊未处于可调整张力的状态')
    if value == current['tension']:
        raise ValueError('张力没有变化')
    return {subject: {SUSPENSION: {'tension': value}}}


def _text(value):
    if type(value) is not str or not value.strip() or len(value) > 256:
        raise ValueError('内容物须为非空文本（最多 256 字）')
    return value


def settle_physiology(state, minutes):
    """推进周期储备与膀胱；满容量后截断并标记满溢，余数跨回合保留。"""
    if type(minutes) is not int or minutes < 0:
        raise ValueError('标准库时间应为非负整数分钟')
    edits = {}
    for owner, attached in sorted(state['components'].items()):
        reservoir = attached.get(PHYSIOLOGY_RESERVOIR)
        if reservoir is not None:
            capacity = reservoir['volume']['capacity']
            current = reservoir['volume']['current']
            progress = reservoir['progress_minutes']
            if reservoir['fill_amount'] > 0:
                cycles, progress = divmod(progress + minutes, reservoir['fill_minutes'])
                current = min(capacity, current + cycles * reservoir['fill_amount'])
            overflow = current >= capacity
            patch = {}
            if progress != reservoir['progress_minutes']:
                patch['progress_minutes'] = progress
            if current != reservoir['volume']['current']:
                patch['volume'] = {'current': current, 'capacity': capacity}
            if overflow != reservoir['overflowing']:
                patch['overflowing'] = overflow
            if patch:
                edits.setdefault(owner, {})[PHYSIOLOGY_RESERVOIR] = patch
        bladder = attached.get(PHYSIOLOGY_BLADDER)
        if bladder is not None:
            capacity = bladder['volume']['capacity']
            current = bladder['volume']['current']
            progress = bladder['progress_minutes']
            if bladder['urine_amount'] > 0:
                cycles, progress = divmod(progress + minutes, bladder['cycle_minutes'])
                current = min(capacity, current + cycles * bladder['urine_amount'])
            other = min(bladder['other_volume'], current)
            overflow = current >= capacity
            patch = {}
            if progress != bladder['progress_minutes']:
                patch['progress_minutes'] = progress
            if current != bladder['volume']['current']:
                patch['volume'] = {'current': current, 'capacity': capacity}
            if other != bladder['other_volume']:
                patch['other_volume'] = other
            if overflow != bladder['overflowing']:
                patch['overflowing'] = overflow
            if patch:
                edits.setdefault(owner, {})[PHYSIOLOGY_BLADDER] = patch
    return edits


def fill_reservoir(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    current = _component(state, owner, PHYSIOLOGY_RESERVOIR)
    capacity = current['volume']['capacity']
    volume = min(capacity, current['volume']['current'] + amount)
    overflowing = volume >= capacity
    if volume == current['volume']['current'] and overflowing == current['overflowing']:
        raise ValueError('储备已满溢，没有可填入容量')
    return {owner: {PHYSIOLOGY_RESERVOIR: {
        'volume': {'current': volume, 'capacity': capacity}, 'overflowing': overflowing}}}


def drain_reservoir(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    current = _component(state, owner, PHYSIOLOGY_RESERVOIR)
    before = current['volume']['current']
    if before == 0:
        raise ValueError('储备已经为空')
    capacity = current['volume']['capacity']
    volume = max(0, before - amount)
    overflowing = volume >= capacity
    return {owner: {PHYSIOLOGY_RESERVOIR: {
        'volume': {'current': volume, 'capacity': capacity}, 'overflowing': overflowing}}}


def fill_bladder(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount', 'content'})
    amount = _positive(params['amount'])
    content = _text(params['content'])
    owner = roles['owner']
    current = _component(state, owner, PHYSIOLOGY_BLADDER)
    capacity = current['volume']['capacity']
    before = current['volume']['current']
    volume = min(capacity, before + amount)
    other = min(volume, current['other_volume'] + amount)
    overflowing = volume >= capacity
    if (volume == before and other == current['other_volume'] and
            content == current['other_content'] and overflowing == current['overflowing']):
        raise ValueError('膀胱已满溢，没有可灌入容量')
    return {owner: {PHYSIOLOGY_BLADDER: {
        'volume': {'current': volume, 'capacity': capacity}, 'other_volume': other,
        'other_content': content, 'overflowing': overflowing}}}


def drain_bladder(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    current = _component(state, owner, PHYSIOLOGY_BLADDER)
    before = current['volume']['current']
    if before == 0:
        raise ValueError('膀胱已经排空')
    capacity = current['volume']['capacity']
    volume = max(0, before - amount)
    other = min(current['other_volume'], volume)
    content = current['other_content'] if other else '无'
    overflowing = volume >= capacity
    return {owner: {PHYSIOLOGY_BLADDER: {
        'volume': {'current': volume, 'capacity': capacity}, 'other_volume': other,
        'other_content': content, 'overflowing': overflowing}}}
