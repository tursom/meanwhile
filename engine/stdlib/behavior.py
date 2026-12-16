"""标准库动作的角色绑定和参数校验。Rust 生成组件编辑，由调用方统一提交。"""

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


def _action(op, state, owner, key, params, peer=''):
    from meanwhile_native import standard_action
    return standard_action(op, state, owner, key, params, LIMIT, peer)


def _set_fields(state, roles, params, role, key, fields):
    _keys(roles, {role})
    if not isinstance(params, dict) or not params or params.keys() - fields:
        raise ValueError(f'动作字段不匹配，可选 {sorted(fields)}')
    owner = roles[role]
    if key not in state['components'].get(owner, {}) and set(params) != fields:
        raise ValueError(f'首次挂载 {key} 需要完整字段')
    return _action('set', state, owner, key, params)


def consent(state, roles, params):
    return _set_fields(state, roles, params, 'actor', CONSENT, {'state', 'scope', 'note'})


def aftercare(state, roles, params):
    return _set_fields(state, roles, params, 'actor', AFTERCARE, {'level', 'state', 'notes'})


def stimulate(state, roles, params):
    _keys(roles, {'subject'})
    allowed = {'arousal', 'pleasure', 'overstimulation'}
    if not isinstance(params, dict) or not params or params.keys() - allowed:
        raise ValueError(f'动作字段不匹配，可选 {sorted(allowed)}')
    for raw in params.values():
        _nonnegative(raw)
    return _action('stimulate', state, roles['subject'], AROUSAL, params)


def climax(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, set())
    return _action('climax', state, roles['subject'], CLIMAX, params)


def recover(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'minutes'})
    _positive(params['minutes'])
    return _action('recover', state, roles['subject'], RECOVERY, params)


def _part_ref(state, ref, message):
    from composition import is_part
    if (not isinstance(ref, str) or not ref.startswith('node:')
            or ref[5:] not in state.get('graph', {}).get('nodes', {}) or not is_part(state, ref)):
        raise ValueError(message)
    return ref


def _receptive_target(state, ref, message='目标须为身体部位或带 devices.Receptacle 的容纳物'):
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError(message)
    if ref.startswith('node:'):
        _part_ref(state, ref, message)
        node = state['graph']['nodes'].get(ref[5:], {})
        if node.get('properties', {}).get('receptive') is not True:
            raise ValueError('目标部位不可容纳')
        return ref
    if ref.startswith('item:'):
        if ref[5:] not in state.get('items', {}):
            raise ValueError(message)
        if 'devices.Receptacle' not in state.get('components', {}).get(ref, {}):
            raise ValueError(message)
        return ref
    raise ValueError(message)


def _receptacle_limits(state, target, depth, girth):
    receptacle = state.get('components', {}).get(target, {}).get('devices.Receptacle')
    if receptacle is None:
        return
    if receptacle['depth'] > 0 and depth > receptacle['depth']:
        raise ValueError('插入深度超过容纳腔上限')
    if receptacle['girth'] > 0 and girth > receptacle['girth']:
        raise ValueError('插入围度超过容纳腔上限')


def _insert_object(state, ref):
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError('插入物须为已存在的物品或身体部位')
    if ref.startswith('item:'):
        if ref[5:] not in state.get('items', {}):
            raise ValueError('插入物须为已存在的物品或身体部位')
        return ref
    if ref.startswith('node:'):
        return _part_ref(state, ref, '插入物须为已存在的物品或身体部位')
    raise ValueError('插入物须为已存在的物品或身体部位')


def insert(state, roles, params):
    _keys(roles, {'subject', 'object'})
    _keys(params, {'depth', 'girth'})
    depth = _positive(params['depth'])
    girth = _positive(params['girth'])
    subject = _receptive_target(state, roles['subject'], '插入目标须为身体部位或容纳物')
    attached = state.get('components', {}).get(subject, {})
    if INSERTION in attached:
        raise ValueError('已有插入状态，不能重复挂载')
    object_ref = _insert_object(state, roles['object'])
    dilation = attached.get(DILATION)
    if dilation is not None and girth > dilation['trained']:
        raise ValueError('插入围度超过已训练上限')
    _receptacle_limits(state, subject, depth, girth)
    return {subject: {INSERTION: {'object': object_ref, 'depth': depth, 'girth': girth,
                                  'state': 'inserted'}}}


def withdraw(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, set())
    subject = _receptive_target(state, roles['subject'], '插入目标须为身体部位或容纳物')
    return _action('withdraw', state, subject, INSERTION, params)


def stretch(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'diameter'})
    _nonnegative(params['diameter'])
    return _action('stretch', state, roles['subject'], DILATION, params)


def chastity(state, roles, params, *, unlock):
    _keys(roles, {'actor', 'device'})
    _keys(params, set())
    return _action('unlock' if unlock else 'lock', state, roles['device'], CHASTITY, params, roles['actor'])


def intensity(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, {'intensity'})
    value = _nonnegative(params['intensity'])
    device = roles['device']
    safety = state['components'].get(device, {}).get('devices.DeviceSafety')
    if safety is not None and value > safety['safe_limit']:
        raise ValueError('强度超过设备安全上限')
    return _action('intensity', state, device, DEVICE_CONTROL, params)


def clean_device(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, set())
    device = roles['device']
    edits = _action('clean_device', state, device, DEVICE_HYGIENE, params)
    attached = state['components'].get(device, {})
    from .fluids import ACCOUNT_COMPONENTS
    writer = _Accounts(state)
    for component in ACCOUNT_COMPONENTS.values():
        raw = attached.get(component)
        if raw is not None and raw['current'] > 0:
            writer.flow(device, component, 'remove', raw['current'])
    _merge_edits(edits, writer.edits())
    return edits


def restraint(state, roles, params, *, apply):
    _keys(roles, {'device'})
    _keys(params, set())
    return _action('apply_restraint' if apply else 'remove_restraint', state, roles['device'], RESTRAINT, params)


def insertable(state, roles, params, *, apply):
    _keys(roles, {'device'})
    _keys(params, set())
    device = roles['device']
    if not apply:
        ref = _toy_item_key(state, device)
        if _toy_attachments(state, ref):
            raise ValueError('仍有部位连接，请先使用 devices.RemoveToy')
    return _action('apply_insertable' if apply else 'remove_insertable', state, device, INSERTABLE, params)


def attach_weight(state, roles, params, *, remove):
    _keys(roles, {'device', 'target'})
    _keys(params, set())
    return _action('remove_weight' if remove else 'attach_weight', state, roles['device'], WEIGHT,
                   params, roles['target'])


DEPOSIT_KEYS = ('fluids.FluidDeposit', 'fluids.FluidBatch')


def _deposit_key(edits, owner):
    return next((key for key in DEPOSIT_KEYS if key in edits.get(owner, {})), None)


def _merge_edits(target, extra):
    for owner, changes in extra.items():
        if not changes:
            continue
        entry = target.setdefault(owner, {})
        for key, patch in changes.items():
            if key in entry and isinstance(entry[key], dict) and isinstance(patch, dict):
                entry[key].update(patch)
            else:
                entry[key] = patch
    return target


def transfer_deposit(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    edits = _action('transfer', state, roles['source'], FLUID_DEPOSIT, params, roles['target'])
    key = _deposit_key(edits, roles['source']) or _deposit_key(edits, roles['target'])
    if key is not None:
        source, target = roles['source'], roles['target']
        before_from = state['components'][source][key]
        before_to = state['components'][target][key]
        substance = before_from['substance']
        from .fluids import ACCOUNT_COMPONENTS
        if substance in ACCOUNT_COMPONENTS:
            writer = _Accounts(state)
            component = ACCOUNT_COMPONENTS[substance]
            writer.seed(source, component, before_from['volume'], 0)
            writer.seed(target, component, before_to['volume'], 0)
            writer.transfer(source, target, component, amount)
            _merge_edits(edits, writer.edits())
    return edits


def consume_deposit(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    deposit = state['components'][owner][FLUID_DEPOSIT]
    edits = _action('consume', state, owner, FLUID_DEPOSIT, params)
    from .fluids import ACCOUNT_COMPONENTS
    substance = deposit['substance']
    if substance in ACCOUNT_COMPONENTS:
        writer = _Accounts(state)
        component = ACCOUNT_COMPONENTS[substance]
        writer.seed(owner, component, deposit['volume'], 0)
        writer.flow(owner, component, 'remove', amount)
        _merge_edits(edits, writer.edits())
    return edits


def clean_deposit(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, set())
    owner = roles['owner']
    deposit = state['components'][owner][FLUID_DEPOSIT]
    volume = deposit['volume']
    edits = _action('clean_deposit', state, owner, FLUID_DEPOSIT, params)
    from .fluids import ACCOUNT_COMPONENTS
    substance = deposit['substance']
    if volume > 0 and substance in ACCOUNT_COMPONENTS:
        writer = _Accounts(state)
        component = ACCOUNT_COMPONENTS[substance]
        writer.seed(owner, component, volume, 0)
        writer.flow(owner, component, 'remove', volume)
        _merge_edits(edits, writer.edits())
    return edits


def coverage(state, roles, params, *, displace):
    _keys(roles, {'owner'})
    _keys(params, set())
    return _action('displace' if displace else 'restore', state, roles['owner'], COVERAGE, params)


def wet_coverage(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'increase'})
    _positive(params['increase'])
    return _action('wet', state, roles['owner'], COVERAGE, params)


def visible_state(state, roles, params):
    return _set_fields(state, roles, params, 'owner', VISIBLE_STATE,
                       {'bulge', 'outline', 'wet_patch', 'visible_device'})


def edge_play(state, roles, params, *, end):
    _keys(roles, {'subject'})
    _keys(params, set())
    return _action('end_edge' if end else 'start_edge', state, roles['subject'], EDGE_PLAY, params)


def suspension_tension(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'tension'})
    _nonnegative(params['tension'])
    return _action('tension', state, roles['subject'], SUSPENSION, params)


def _text(value):
    if type(value) is not str or not value.strip() or len(value) > 256:
        raise ValueError('内容物须为非空文本（最多 256 字）')
    return value


def settle_physiology(state, minutes):
    """推进周期储备与膀胱；满容量后截断并标记满溢，余数跨回合保留。"""
    if type(minutes) is not int or minutes < 0:
        raise ValueError('标准库时间应为非负整数分钟')
    from meanwhile_native import standard_physiology
    return standard_physiology(state['components'], minutes)


def _physiology_patch(edits, owner, key):
    return edits.get(owner, {}).get(key, {})


def _volume_after(edits, owner, key, component, alias='volume'):
    patch = _physiology_patch(edits, owner, key)
    value = patch.get(alias)
    if isinstance(value, dict) and 'current' in value:
        return value['current']
    return component[alias]['current']


def _bladder_substance(content):
    from .fluids import ACCOUNT_COMPONENTS
    if content in ACCOUNT_COMPONENTS:
        return content
    return 'other'


def _prune_patch(state, edits, owner, key):
    patch = edits.get(owner, {}).get(key)
    if not isinstance(patch, dict):
        return patch
    raw = state['components'][owner][key]
    pruned = {field: value for field, value in patch.items() if raw.get(field) != value}
    if pruned:
        edits[owner][key] = pruned
    else:
        edits[owner].pop(key, None)
        if not edits[owner]:
            edits.pop(owner, None)
    return pruned


def fill_reservoir(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    _positive(params['amount'])
    owner = roles['owner']
    component = state['components'][owner][PHYSIOLOGY_RESERVOIR]
    edits = _action('fill', state, owner, PHYSIOLOGY_RESERVOIR, params)
    _prune_patch(state, edits, owner, PHYSIOLOGY_RESERVOIR)
    old = component['volume']['current']
    new = _volume_after(edits, owner, PHYSIOLOGY_RESERVOIR, component)
    added = new - old
    from .fluids import ACCOUNT_COMPONENTS
    content = component['content']
    if added > 0 and content in ACCOUNT_COMPONENTS:
        writer = _Accounts(state)
        account = ACCOUNT_COMPONENTS[content]
        writer.seed(owner, account, old, component['volume']['capacity'])
        writer.flow(owner, account, 'receive', added)
        _merge_edits(edits, writer.edits())
    return edits


def drain_reservoir(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    _positive(params['amount'])
    owner = roles['owner']
    component = state['components'][owner][PHYSIOLOGY_RESERVOIR]
    edits = _action('drain', state, owner, PHYSIOLOGY_RESERVOIR, params)
    _prune_patch(state, edits, owner, PHYSIOLOGY_RESERVOIR)
    old = component['volume']['current']
    new = _volume_after(edits, owner, PHYSIOLOGY_RESERVOIR, component)
    removed = old - new
    from .fluids import ACCOUNT_COMPONENTS
    content = component['content']
    if removed > 0 and content in ACCOUNT_COMPONENTS:
        writer = _Accounts(state)
        account = ACCOUNT_COMPONENTS[content]
        writer.seed(owner, account, old, component['volume']['capacity'])
        writer.flow(owner, account, 'emit', removed)
        _merge_edits(edits, writer.edits())
    return edits


def fill_bladder(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount', 'content'})
    _positive(params['amount'])
    _text(params['content'])
    owner = roles['owner']
    component = state['components'][owner][PHYSIOLOGY_BLADDER]
    edits = _action('fill', state, owner, PHYSIOLOGY_BLADDER, params)
    _prune_patch(state, edits, owner, PHYSIOLOGY_BLADDER)
    patch = _physiology_patch(edits, owner, PHYSIOLOGY_BLADDER)
    old_other = component['other_volume']
    new_other = patch.get('other_volume', old_other)
    added = new_other - old_other
    if added > 0:
        from .fluids import ACCOUNT_COMPONENTS
        substance = _bladder_substance(params['content'])
        writer = _Accounts(state)
        account = ACCOUNT_COMPONENTS[substance]
        writer.seed(owner, account, old_other, 0)
        writer.flow(owner, account, 'receive', added)
        _merge_edits(edits, writer.edits())
    return edits


def drain_bladder(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    _positive(params['amount'])
    owner = roles['owner']
    component = state['components'][owner][PHYSIOLOGY_BLADDER]
    edits = _action('drain', state, owner, PHYSIOLOGY_BLADDER, params)
    _prune_patch(state, edits, owner, PHYSIOLOGY_BLADDER)
    patch = _physiology_patch(edits, owner, PHYSIOLOGY_BLADDER)
    volume = patch.get('volume', component['volume'])
    new_total = volume['current']
    new_other = patch.get('other_volume', component['other_volume'])
    old_total = component['volume']['current']
    old_other = component['other_volume']
    old_urine = old_total - old_other
    new_urine = new_total - new_other
    urine_out = max(0, old_urine - new_urine)
    other_out = max(0, old_other - new_other)
    from .fluids import ACCOUNT_COMPONENTS
    writer = _Accounts(state)
    if urine_out > 0:
        account = ACCOUNT_COMPONENTS['urine']
        writer.seed(owner, account, old_urine, component['volume']['capacity'])
        writer.flow(owner, account, 'emit', urine_out)
    if other_out > 0 and component['other_content'] != '无':
        substance = _bladder_substance(component['other_content'])
        account = ACCOUNT_COMPONENTS[substance]
        writer.seed(owner, account, old_other, 0)
        writer.flow(owner, account, 'emit', other_out)
    _merge_edits(edits, writer.edits())
    return edits


# ---- 通用流体账户、分泌与部位使用统计 ----
ACCOUNT_FIELDS = ('current', 'capacity', 'produced', 'received', 'emitted', 'leaked',
                  'transferred_out', 'removed')
APPLY_ROUTES = frozenset({'skin', 'mucosa', 'oral', 'anal', 'vaginal', 'urethral', 'wound'})
APPLY_MODES = frozenset({'pour', 'smear', 'drink', 'eat'})
FLOW_FIELDS = {'produce': 'produced', 'receive': 'received', 'emit': 'emitted',
               'leak': 'leaked', 'transfer_out': 'transferred_out', 'remove': 'removed'}
SECRETION_FIELDS = frozenset({'substance', 'baseline_rate', 'response', 'threshold', 'burst',
                              'burst_response', 'max_bolus', 'max_rate', 'cooldown_minutes', 'outlet'})


def _account_key(substance):
    from .fluids import ACCOUNT_COMPONENTS
    if substance not in ACCOUNT_COMPONENTS:
        raise ValueError('未知物质种类')
    return ACCOUNT_COMPONENTS[substance]


def _bounded(value):
    if type(value) is not int or not 0 <= value <= LIMIT:
        raise ValueError('账户数值超出安全范围')
    return value


def _add(value, amount):
    return _bounded(_bounded(value) + _bounded(amount))


def _exists_owner(state, ref):
    if ref == 'world':
        return True
    kind, _, name = ref.partition(':')
    if kind in ('node', 'edge'):
        return name in state['graph'][kind + 's']
    return kind in ('character', 'relationship', 'item', 'scene', 'passage') and name in state[kind + 's']


class _Accounts:
    """Collects account row changes for one action or time settlement."""

    def __init__(self, state):
        self.state = state
        self.rows = {}

    def get(self, owner, component):
        key = (owner, component)
        if key not in self.rows:
            raw = self.state.get('components', {}).get(owner, {}).get(component)
            if raw is None:
                existed, row = False, {field: 0 for field in ACCOUNT_FIELDS}
            else:
                existed, row = True, {field: raw[field] for field in ACCOUNT_FIELDS}
            self.rows[key] = {'existed': existed, 'before': dict(row), 'row': row, 'dirty': False}
        return self.rows[key]

    def seed(self, owner, component, current, capacity=0):
        entry = self.get(owner, component)
        if not entry['existed']:
            entry['row']['current'] = _bounded(current)
            entry['row']['capacity'] = _bounded(capacity)
        return entry

    def _mutate(self, owner, component, changes):
        entry = self.get(owner, component)
        for field, value in changes.items():
            entry['row'][field] = _bounded(value)
        entry['dirty'] = True
        return entry

    def flow(self, owner, component, flow, amount):
        if amount <= 0:
            return
        entry = self.get(owner, component)
        row = entry['row']
        if flow in ('produce', 'receive'):
            changes = {FLOW_FIELDS[flow]: _add(row[FLOW_FIELDS[flow]], amount)}
            capacity = row['capacity']
            room = amount if capacity == 0 else min(amount, max(0, capacity - row['current']))
            changes['current'] = _add(row['current'], room)
            overflow = amount - room
            if overflow:
                changes['leaked'] = _add(row['leaked'], overflow)
            self._mutate(owner, component, changes)
        elif flow in ('emit', 'leak', 'transfer_out', 'remove'):
            if row['current'] < amount:
                raise ValueError('当前存量不足')
            self._mutate(owner, component, {
                'current': row['current'] - amount,
                FLOW_FIELDS[flow]: _add(row[FLOW_FIELDS[flow]], amount),
            })
        else:
            raise ValueError('未知账户流类')

    def transfer(self, source, target, component, amount):
        if source == target:
            raise ValueError('转移双方不能相同')
        src = self.get(source, component)['row']
        dst = self.get(target, component)['row']
        if src['current'] < amount:
            raise ValueError('当前存量不足')
        if dst['capacity'] and dst['current'] + amount > dst['capacity']:
            raise ValueError('目标账户容量不足')
        self._mutate(source, component, {
            'current': src['current'] - amount,
            'transferred_out': _add(src['transferred_out'], amount),
        })
        self._mutate(target, component, {
            'current': _add(dst['current'], amount),
            'received': _add(dst['received'], amount),
        })

    def direct_through(self, source, target, component, amount):
        if source == target:
            raise ValueError('贯通出口不能是自身')
        src = self.get(source, component)['row']
        dst = self.get(target, component)['row']
        self._mutate(source, component, {
            'produced': _add(src['produced'], amount),
            'emitted': _add(src['emitted'], amount),
        })
        capacity = dst['capacity']
        stored = amount if capacity == 0 else min(amount, max(0, capacity - dst['current']))
        changes = {'current': _add(dst['current'], stored),
                   'received': _add(dst['received'], amount)}
        overflow = amount - stored
        if overflow:
            changes['leaked'] = _add(dst['leaked'], overflow)
        self._mutate(target, component, changes)

    def produced(self, owner, component, generated, stored, overflow, seed_current, capacity):
        entry = self.seed(owner, component, seed_current, capacity)
        row = entry['row']
        changes = {
            'produced': _add(row['produced'], generated),
            'current': _add(row['current'], stored),
        }
        if overflow:
            changes['leaked'] = _add(row['leaked'], overflow)
        self._mutate(owner, component, changes)

    def edits(self):
        result = {}
        for (owner, component), entry in self.rows.items():
            if not entry['dirty']:
                continue
            if not entry['existed']:
                patch = dict(entry['row'])
            else:
                patch = {field: entry['row'][field] for field in ACCOUNT_FIELDS
                         if entry['row'][field] != entry['before'][field]}
            if patch:
                result.setdefault(owner, {})[component] = patch
        return result


def _account_current(state, owner, component):
    raw = state.get('components', {}).get(owner, {}).get(component)
    return raw['current'] if raw is not None else 0


def _projection_edits(state, owner, component, current):
    attached = state.get('components', {}).get(owner, {})
    edits = {}
    if 'exposure.VisibleState' in attached:
        level = 'none' if current <= 0 else ('slight' if current < 10 else 'obvious')
        if attached['exposure.VisibleState']['wet_patch'] != level:
            edits['exposure.VisibleState'] = {'wet_patch': level}
    if 'exposure.Coverage' in attached:
        coverage = attached['exposure.Coverage']
        wetness = min(100, max(coverage['wetness'], current))
        if wetness != coverage['wetness'] or (wetness == 100 and coverage['state'] != 'soaked'):
            patch = {}
            if wetness != coverage['wetness']:
                patch['wetness'] = wetness
            if wetness == 100 and coverage['state'] != 'soaked':
                patch['state'] = 'soaked'
            if patch:
                edits['exposure.Coverage'] = patch
    return edits


def apply_flow(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'substance', 'flow', 'amount'})
    amount = _positive(params['amount'])
    flow = params['flow']
    if flow not in FLOW_FIELDS:
        raise ValueError('未知账户流类')
    component = _account_key(params['substance'])
    writer = _Accounts(state)
    writer.flow(roles['owner'], component, flow, amount)
    return writer.edits()


def set_account_capacity(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'substance', 'capacity'})
    capacity = _nonnegative(params['capacity'])
    component = _account_key(params['substance'])
    owner = roles['owner']
    raw = state['components'].get(owner, {}).get(component)
    if raw is not None:
        if raw['capacity'] == capacity:
            raise ValueError('账户容量没有变化')
        return {owner: {component: {'capacity': capacity}}}
    row = {field: 0 for field in ACCOUNT_FIELDS}
    row['capacity'] = capacity
    return {owner: {component: row}}


def transfer_account(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'substance', 'amount'})
    amount = _positive(params['amount'])
    component = _account_key(params['substance'])
    writer = _Accounts(state)
    writer.transfer(roles['source'], roles['target'], component, amount)
    return writer.edits()


def apply_to_site(state, roles, params, *, ingest):
    _keys(roles, {'source', 'target'})
    _keys(params, {'substance', 'amount', 'route', 'mode'})
    amount = _positive(params['amount'])
    route, mode = params['route'], params['mode']
    if route not in APPLY_ROUTES or mode not in APPLY_MODES:
        raise ValueError('未知接触路径或方式')
    if ingest and (route != 'oral' or mode not in ('drink', 'eat')):
        raise ValueError('摄入必须经口腔并选择饮用或食用方式')
    source, target = roles['source'], roles['target']
    if target == source:
        raise ValueError('转移双方不能相同')
    if not _exists_owner(state, target):
        raise ValueError('目标实体不存在')
    from composition import is_part
    body_route = route in ('oral', 'anal', 'vaginal', 'urethral', 'wound')
    if ingest or body_route:
        if not is_part(state, target):
            raise ValueError('目标是身体部位')
    elif target.startswith('node:') and not is_part(state, target):
        raise ValueError('目标是身体部位')
    component = _account_key(params['substance'])
    writer = _Accounts(state)
    writer.transfer(source, target, component, amount)
    edits = writer.edits()
    target_current = writer.get(target, component)['row']['current']
    _merge_edits(edits, {target: _projection_edits(state, target, component, target_current)})
    return edits


def eject(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'substance', 'amount'}, {'flow'})
    amount = _positive(params['amount'])
    named = params.get('flow', 'emitted')
    flows = {'emitted': 'emit', 'leaked': 'leak', 'transferred_out': 'transfer_out'}
    if named not in flows:
        raise ValueError('未知排出流类')
    flow = flows[named]
    source, target = roles['source'], roles['target']
    if source == target:
        raise ValueError('转移双方不能相同')
    if not _exists_owner(state, target):
        raise ValueError('目标实体不存在')
    component = _account_key(params['substance'])
    writer = _Accounts(state)
    writer.flow(source, component, flow, amount)
    writer.flow(target, component, 'receive', amount)
    edits = writer.edits()
    target_current = writer.get(target, component)['row']['current']
    _merge_edits(edits, {target: _projection_edits(state, target, component, target_current)})
    return edits


def set_secretion(state, roles, params):
    _keys(roles, {'owner'})
    if not isinstance(params, dict) or not params or params.keys() - SECRETION_FIELDS:
        raise ValueError(f'动作字段不匹配，可选 {sorted(SECRETION_FIELDS)}')
    owner = roles['owner']
    raw = state['components'].get(owner, {}).get('fluids.Secretion')
    if raw is None and params.keys() != SECRETION_FIELDS:
        raise ValueError(f'首次挂载 fluids.Secretion 需要完整字段')
    if raw is not None and 'substance' in params and params['substance'] != raw['substance']:
        raise ValueError('不能更改分泌物质')
    _account_key(params.get('substance', raw['substance']))
    for field in ('baseline_rate', 'response', 'burst', 'burst_response', 'max_bolus',
                  'max_rate', 'cooldown_minutes'):
        if field in params:
            _nonnegative(params[field])
    if 'threshold' in params:
        threshold = _nonnegative(params['threshold'])
        if threshold > 100:
            raise ValueError('触发阈值不能超过 100')
    if 'outlet' in params:
        outlet = params['outlet']
        if type(outlet) is not str or not outlet:
            raise ValueError('分泌出口无效')
        if outlet != 'self' and (outlet == owner or not _exists_owner(state, outlet)):
            raise ValueError('分泌出口无效')
    if raw is None:
        patch = dict(params)
        patch['progress'] = 0
        patch['cooldown_remaining'] = 0
        return {owner: {'fluids.Secretion': patch}}
    patch = {field: value for field, value in params.items() if raw[field] != value}
    if not patch:
        raise ValueError('分泌配置没有变化')
    return {owner: {'fluids.Secretion': patch}}


def _secretion_amount(secretion, intensity):
    amount = secretion['burst'] + (secretion['burst_response'] * intensity) // 100
    if secretion['max_bolus'] > 0:
        amount = min(amount, secretion['max_bolus'])
    return amount


def _secretion_output(state, writer, owner, secretion, amount):
    component = _account_key(secretion['substance'])
    outlet = secretion['outlet']
    if outlet in ('', 'self'):
        writer.flow(owner, component, 'produce', amount)
    else:
        writer.direct_through(owner, outlet, component, amount)


def set_stimulation(state, roles, params):
    _keys(roles, {'subject'})
    _keys(params, {'intensity'})
    intensity = _nonnegative(params['intensity'])
    if intensity > 100:
        raise ValueError('刺激强度不能超过 100')
    subject = roles['subject']
    if subject.startswith('node:'):
        from composition import is_part
        if not is_part(state, subject):
            raise ValueError('刺激目标须为身体部位')
    raw = state['components'].get(subject, {}).get('sexuality.Stimulation')
    old = raw['intensity'] if raw is not None else 0
    if old == intensity:
        raise ValueError('刺激强度没有变化')
    edits = {subject: {'sexuality.Stimulation': {'intensity': intensity}}}
    secretion = state['components'].get(subject, {}).get('fluids.Secretion')
    if (secretion is not None and old < secretion['threshold'] <= intensity
            and secretion['cooldown_remaining'] == 0):
        amount = _secretion_amount(secretion, intensity)
        if amount > 0:
            writer = _Accounts(state)
            _secretion_output(state, writer, subject, secretion, amount)
            _merge_edits(edits, writer.edits())
            if secretion['cooldown_minutes'] != secretion['cooldown_remaining']:
                _merge_edits(edits, {subject: {'fluids.Secretion': {
                    'cooldown_remaining': secretion['cooldown_minutes']}}})
    return edits


def trigger_secretion_burst(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, set())
    owner = roles['owner']
    secretion = state['components'].get(owner, {}).get('fluids.Secretion')
    if secretion is None:
        raise ValueError('目标未配置分泌')
    intensity = state['components'].get(owner, {}).get('sexuality.Stimulation', {}).get('intensity', 0)
    if intensity < secretion['threshold']:
        raise ValueError('刺激未达到触发阈值')
    if secretion['cooldown_remaining'] > 0:
        raise ValueError('分泌反射仍在冷却')
    amount = _secretion_amount(secretion, intensity)
    if amount <= 0:
        raise ValueError('没有可触发的分泌量')
    writer = _Accounts(state)
    _secretion_output(state, writer, owner, secretion, amount)
    edits = writer.edits()
    if secretion['cooldown_minutes'] != secretion['cooldown_remaining']:
        _merge_edits(edits, {owner: {'fluids.Secretion': {
            'cooldown_remaining': secretion['cooldown_minutes']}}})
    return edits


def record_use(state, roles, params):
    _keys(roles, {'actor', 'part'})
    _keys(params, set(), {'times'})
    times = _positive(params['times']) if 'times' in params else 1
    actor, part = roles['actor'], roles['part']
    if not actor.startswith('character:'):
        raise ValueError('行动者须为人物')
    from composition import is_part
    if not is_part(state, part):
        raise ValueError('目标不是身体部位')
    current = state['components'].get(part, {}).get('intimacy.PartUsage')
    if current is None:
        return {part: {'intimacy.PartUsage': {'uses': times}}}
    return {part: {'intimacy.PartUsage': {'uses': _add(current['uses'], times)}}}


def settle_fluids(state, minutes):
    """Advance fluid accounts, supporting reservoirs, bladder urine and secretions."""
    if type(minutes) is not int or minutes < 0:
        raise ValueError('标准库时间应为非负整数分钟')
    writer = _Accounts(state)
    edits = {}
    for owner in sorted(state['components']):
        comps = state['components'][owner]
        if PHYSIOLOGY_RESERVOIR in comps:
            reservoir = comps[PHYSIOLOGY_RESERVOIR]
            amount = reservoir['fill_amount']
            if amount:
                cycle = reservoir['fill_minutes']
                if cycle == 0:
                    raise ValueError('产生周期不能为零')
                elapsed = minutes + reservoir['progress_minutes']
                cycles = elapsed // cycle
                generated = cycles * amount
                if generated:
                    old = reservoir['volume']['current']
                    capacity = reservoir['volume']['capacity']
                    current = min(old + generated, capacity)
                    stored = max(0, current - old)
                    overflow = generated - stored
                    from .fluids import ACCOUNT_COMPONENTS
                    if reservoir['content'] in ACCOUNT_COMPONENTS:
                        writer.produced(owner, ACCOUNT_COMPONENTS[reservoir['content']],
                                        generated, stored, overflow, old, capacity)
        if PHYSIOLOGY_BLADDER in comps:
            bladder = comps[PHYSIOLOGY_BLADDER]
            amount = bladder['urine_amount']
            if amount:
                cycle = bladder['cycle_minutes']
                if cycle == 0:
                    raise ValueError('蓄尿周期不能为零')
                elapsed = minutes + bladder['progress_minutes']
                cycles = elapsed // cycle
                generated = cycles * amount
                if generated:
                    old = bladder['volume']['current']
                    capacity = bladder['volume']['capacity']
                    current = min(old + generated, capacity)
                    stored = max(0, current - old)
                    overflow = generated - stored
                    old_urine = max(0, old - bladder['other_volume'])
                    from .fluids import ACCOUNT_COMPONENTS
                    writer.produced(owner, ACCOUNT_COMPONENTS['urine'],
                                    generated, stored, overflow, old_urine, capacity)
        if 'fluids.Secretion' in comps:
            secretion = comps['fluids.Secretion']
            intensity = comps.get('sexuality.Stimulation', {}).get('intensity', 0)
            rate = secretion['baseline_rate'] + (secretion['response'] * intensity) // 100
            if secretion['max_rate'] > 0:
                rate = min(rate, secretion['max_rate'])
            total = rate * minutes + secretion['progress']
            produced, remainder = divmod(total, 100)
            cooldown = max(0, secretion['cooldown_remaining'] - minutes)
            patch = {}
            if remainder != secretion['progress']:
                patch['progress'] = remainder
            if cooldown != secretion['cooldown_remaining']:
                patch['cooldown_remaining'] = cooldown
            if produced > 0:
                _secretion_output(state, writer, owner, secretion, produced)
            if patch:
                _merge_edits(edits, {owner: {'fluids.Secretion': patch}})
    _merge_edits(edits, writer.edits())
    return edits


# ---- 固态排泄与残留 ----
WASTE_KINDS = ('feces', 'other')
STOOL_CONDITIONS = ('fresh', 'dry', 'contaminated', 'cleaned')
STOOL_CONSISTENCIES = ('hard', 'formed', 'soft', 'loose')


def _changed(old, values):
    return {key: value for key, value in values.items() if old.get(key) != value}


def _waste_component(state, owner, key):
    return state.get('components', {}).get(owner, {}).get(key)


def _target_stool_edits(edits, state, target, amount, consistency, condition='fresh'):
    raw = _waste_component(state, target, 'excretion.Stool')
    if raw is None:
        edits.setdefault(target, {})['excretion.Stool'] = {
            'kind': 'feces', 'amount': amount, 'consistency': consistency,
            'condition': condition, 'notes': '粪便残留'}
        return
    values = {'amount': _add(raw['amount'], amount), 'condition': condition,
              'consistency': consistency}
    patch = _changed(raw, values)
    patch['amount'] = _add(raw['amount'], amount)
    if patch:
        edits.setdefault(target, {})['excretion.Stool'] = patch


def _bowel_after_release(bowel, current):
    capacity = bowel['capacity']
    urgency = min(100, current * 100 // capacity) if capacity else 0
    return {'current': current, 'urgency': urgency, 'overflowing': current >= capacity}


def fill_bowel(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount', 'consistency'})
    amount = _positive(params['amount'])
    if params['consistency'] not in STOOL_CONSISTENCIES:
        raise ValueError('未知粪便性状')
    owner = roles['owner']
    bowel = state['components'].get(owner, {}).get('excretion.Bowel')
    if bowel is None:
        raise ValueError('目标未挂载 excretion.Bowel')
    capacity = bowel['capacity']
    current = min(bowel['current'] + amount, capacity)
    stored = max(0, current - bowel['current'])
    overflow = amount - stored
    values = {
        'current': current,
        'consistency': params['consistency'],
        'produced': _add(bowel['produced'], amount),
        'leaked': _add(bowel['leaked'], overflow),
        'urgency': min(100, current * 100 // capacity) if capacity else 0,
        'overflowing': current >= capacity,
    }
    patch = _changed(bowel, values)
    return {owner: {'excretion.Bowel': patch}}


def _release_bowel(state, owner, target, amount, *, leak, mode='exact'):
    if owner == target:
        raise ValueError('排出目标不能是自身')
    if not _exists_owner(state, target):
        raise ValueError('排出目标不存在')
    bowel = state['components'].get(owner, {}).get('excretion.Bowel')
    if bowel is None:
        raise ValueError('目标未挂载 excretion.Bowel')
    current = bowel['current']
    if current <= 0:
        raise ValueError('肠道内容物为空')
    if mode == 'exact' and amount > current:
        raise ValueError('肠道内容物不足')
    actual = min(amount, current) if mode == 'up_to' else amount
    if actual <= 0:
        raise ValueError('排出数量须为正整数')
    after = current - actual
    values = _bowel_after_release(bowel, after)
    values['current'] = after
    if leak:
        values['leaked'] = _add(bowel['leaked'], actual)
    else:
        values['expelled'] = _add(bowel['expelled'], actual)
    patch = _changed(bowel, values)
    patch['current'] = after
    edits = {owner: {'excretion.Bowel': patch}}
    _target_stool_edits(edits, state, target, actual, bowel['consistency'])
    return edits


def defecate(state, roles, params):
    _keys(roles, {'owner', 'target'})
    _keys(params, {'amount'}, {'mode'})
    amount = _positive(params['amount'])
    mode = params.get('mode', 'exact')
    if mode not in ('exact', 'up_to'):
        raise ValueError('未知排出模式')
    return _release_bowel(state, roles['owner'], roles['target'], amount, leak=False, mode=mode)


def leak_bowel(state, roles, params):
    _keys(roles, {'owner', 'target'})
    _keys(params, {'amount'}, {'mode'})
    amount = _positive(params['amount'])
    mode = params.get('mode', 'exact')
    if mode not in ('exact', 'up_to'):
        raise ValueError('未知排出模式')
    return _release_bowel(state, roles['owner'], roles['target'], amount, leak=True, mode=mode)


def transfer_stool(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'amount'}, {'mode'})
    amount = _positive(params['amount'])
    mode = params.get('mode', 'exact')
    if mode not in ('exact', 'up_to'):
        raise ValueError('未知转移模式')
    source, target = roles['source'], roles['target']
    if source == target:
        raise ValueError('转移双方不能相同')
    if not _exists_owner(state, target):
        raise ValueError('转移目标不存在')
    raw = _waste_component(state, source, 'excretion.Stool')
    if raw is None:
        raise ValueError('来源未挂载 excretion.Stool')
    if raw['amount'] <= 0:
        raise ValueError('来源固态残留为空')
    if mode == 'exact' and amount > raw['amount']:
        raise ValueError('来源固态残留不足')
    actual = min(amount, raw['amount']) if mode == 'up_to' else amount
    edits = {source: {'excretion.Stool': {'amount': raw['amount'] - actual}}}
    if raw['amount'] - actual == 0:
        edits[source]['excretion.Stool'] = None
    _target_stool_edits(edits, state, target, actual, raw['consistency'], raw['condition'])
    return edits


def clean_residue(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, set())
    owner = roles['owner']
    attached = state['components'].get(owner, {})
    keys = [key for key in ('excretion.Stool', 'excretion.Residue') if key in attached]
    if not keys:
        raise ValueError('目标没有固态残留')
    return {owner: {key: None for key in keys}}


def settle_excretion(state, minutes):
    if type(minutes) is not int or minutes < 0:
        raise ValueError('标准库时间应为非负整数分钟')
    edits = {}
    for owner in sorted(state['components']):
        bowel = state['components'][owner].get('excretion.Bowel')
        if bowel is None:
            continue
        amount = bowel['fill_amount']
        if not amount:
            continue
        cycle = bowel['cycle_minutes']
        if cycle == 0:
            raise ValueError('产生周期不能为零')
        elapsed = minutes + bowel['progress_minutes']
        cycles, remainder = divmod(elapsed, cycle)
        generated = cycles * amount
        values = {}
        if remainder != bowel['progress_minutes']:
            values['progress_minutes'] = remainder
        if generated:
            old = bowel['current']
            capacity = bowel['capacity']
            current = min(old + generated, capacity)
            stored = max(0, current - old)
            overflow = generated - stored
            values.update({
                'current': current,
                'produced': _add(bowel['produced'], generated),
                'urgency': min(100, current * 100 // capacity) if capacity else 0,
                'overflowing': current >= capacity,
            })
            if overflow:
                values['leaked'] = _add(bowel['leaked'], overflow)
        if values:
            edits.setdefault(owner, {})['excretion.Bowel'] = values
    return edits


# ---- 性玩具挂载、双端连接与贯通 ----
COUPLING_STATES = ('unlocked', 'locked')
COUPLING_ENDS = ('a', 'b')
DEVICE_MODES = ('off', 'manual', 'continuous', 'pulsed', 'remote')


def _toy_item_key(state, ref):
    if not isinstance(ref, str) or not ref.startswith('item:'):
        raise ValueError('玩具须为物品')
    key = ref[5:]
    if key not in state['items']:
        raise ValueError('玩具物品不存在')
    return key


def _toy_attachments(state, device_ref):
    result = {}
    for owner, comps in state.get('components', {}).items():
        attachment = comps.get('devices.ToyAttachment')
        if attachment is not None and attachment['device'] == device_ref:
            result[attachment['end']] = (owner, attachment)
    return result


def _coupling_required_ends(coupling):
    return ('a',) if coupling['ends'] == 1 else ('a', 'b')


def _coupling_attachments_complete(state, ref, coupling):
    attachments = _toy_attachments(state, ref)
    required = _coupling_required_ends(coupling)
    return attachments, required, all(end in attachments for end in required)


def set_device_mode(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, {'mode'})
    mode = params['mode']
    if mode not in DEVICE_MODES:
        raise ValueError('未知设备模式')
    device = roles['device']
    raw = state['components'].get(device, {}).get(DEVICE_CONTROL)
    if raw is None:
        raise ValueError('设备未挂载 devices.DeviceControl')
    if raw['mode'] == mode:
        raise ValueError('设备模式没有变化')
    patch = {'mode': mode}
    if mode == 'off' and raw['state'] == 'active':
        patch['state'] = 'stored'
    elif mode != 'off' and raw['state'] in ('stored', 'removed'):
        patch['state'] = 'active'
    return {device: {DEVICE_CONTROL: patch}}


def insert_toy(state, roles, params):
    _keys(roles, {'actor', 'device', 'target'})
    _keys(params, set(), {'end', 'depth'})
    if not roles['actor'].startswith('character:'):
        raise ValueError('行动者须为人物')
    device = roles['device']
    ref = _toy_item_key(state, device)
    target = roles['target']
    comps = state['components'].get(device, {})
    insertable = comps.get(INSERTABLE)
    if insertable is None:
        raise ValueError('玩具未挂载 devices.Insertable')
    end = params.get('end', 'a')
    if end not in COUPLING_ENDS:
        raise ValueError('无效玩具端')
    coupling = comps.get('devices.Coupling')
    if coupling is not None:
        if coupling['state'] == 'locked':
            raise ValueError('耦合装置已锁定，不能继续接入')
        if end == 'b' and coupling['ends'] < 2:
            raise ValueError('该装置只有一端')
    attachments = _toy_attachments(state, ref)
    if end in attachments:
        raise ValueError('该端已连接部位')
    if target in {owner for owner, _ in attachments.values()}:
        raise ValueError('目标已有连接或插入')
    _receptive_target(state, target)
    if target in state['components'] and 'sexuality.Insertion' in state['components'][target]:
        raise ValueError('目标已有插入状态')
    if target in state['components'] and 'devices.ToyAttachment' in state['components'][target]:
        raise ValueError('目标已连接其他玩具')
    girth = insertable['girth']
    if girth <= 0:
        raise ValueError('玩具围度须为正整数')
    dilation = state['components'].get(target, {}).get(DILATION)
    if dilation is not None and girth > dilation['trained']:
        raise ValueError('玩具围度超过部位已训练上限')
    depth = params.get('depth', insertable['length'])
    if type(depth) is not int or not 1 <= depth <= LIMIT:
        raise ValueError('插入深度须为正整数')
    _receptacle_limits(state, target, depth, girth)
    old_status = insertable['status']
    edits = {
        target: {
            'sexuality.Insertion': {'object': device, 'depth': depth, 'girth': girth, 'state': 'inserted'},
            'devices.ToyAttachment': {'device': ref, 'end': end, 'mode': 'inserted'},
        }
    }
    if old_status in ('stored', 'removed'):
        new_status = 'applied'
    elif old_status in ('applied', 'active'):
        new_status = old_status
    else:
        new_status = 'applied'
    if new_status != old_status:
        edits.setdefault(device, {})[INSERTABLE] = {'status': new_status}
    hygiene = comps.get('devices.DeviceHygiene')
    if hygiene is not None and old_status in ('stored', 'removed'):
        values = {
            'uses_since_clean': _add(hygiene['uses_since_clean'], 1),
            'state': 'used' if hygiene['state'] in ('clean', 'used') else hygiene['state'],
        }
        patch = _changed(hygiene, values)
        if patch:
            edits.setdefault(device, {})['devices.DeviceHygiene'] = patch
    return edits


def remove_toy(state, roles, params):
    _keys(roles, {'actor', 'device', 'target'})
    _keys(params, set(), {'end'})
    if not roles['actor'].startswith('character:'):
        raise ValueError('行动者须为人物')
    device = roles['device']
    ref = _toy_item_key(state, device)
    target = roles['target']
    _receptive_target(state, target)
    attached = state['components'].get(target, {})
    attachment = attached.get('devices.ToyAttachment')
    insertion = attached.get(INSERTION)
    if attachment is None or attachment['device'] != ref or insertion is None or insertion['object'] != device:
        raise ValueError('目标未插入该玩具')
    if 'end' in params and params['end'] != attachment['end']:
        raise ValueError('玩具端不匹配')
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is not None and coupling['state'] == 'locked':
        raise ValueError('耦合装置已锁定，不能拔出')
    edits = {target: {'sexuality.Insertion': None, 'devices.ToyAttachment': None}}
    remaining = {owner for owner, _ in _toy_attachments(state, ref).values() if owner != target}
    insertable = state['components'].get(device, {}).get(INSERTABLE)
    if insertable is not None and not remaining and insertable['status'] != 'removed':
        edits.setdefault(device, {})[INSERTABLE] = {'status': 'removed'}
    return edits


def attach_coupling_end(state, roles, params):
    _keys(roles, {'actor', 'device', 'target'})
    _keys(params, {'end'})
    if not roles['actor'].startswith('character:'):
        raise ValueError('行动者须为人物')
    end = params['end']
    if end not in COUPLING_ENDS:
        raise ValueError('无效耦合端')
    device = roles['device']
    ref = _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None:
        raise ValueError('物品未挂载 devices.Coupling')
    if coupling['state'] == 'locked':
        raise ValueError('耦合装置已锁定')
    if coupling['ends'] == 1 and end != 'a':
        raise ValueError('该装置只有一端')
    attachments = _toy_attachments(state, ref)
    if end in attachments:
        raise ValueError('该端已连接部位')
    target = roles['target']
    from composition import is_part
    if not is_part(state, target):
        raise ValueError('目标须为身体部位')
    if 'devices.ToyAttachment' in state['components'].get(target, {}):
        raise ValueError('目标已有玩具连接')
    penis = state['components'].get(target, {}).get('sexuality.Penis')
    if penis is not None:
        minimum = coupling[f'{end}_min_girth']
        maximum = coupling[f'{end}_max_girth']
        girth = penis['girth']
        if girth < minimum or (maximum > 0 and girth > maximum):
            raise ValueError('部位口径不适配该端')
    return {target: {'devices.ToyAttachment': {'device': ref, 'end': end, 'mode': 'coupled'}}}


def detach_coupling_end(state, roles, params):
    _keys(roles, {'actor', 'device', 'target'})
    _keys(params, set(), {'end'})
    if not roles['actor'].startswith('character:'):
        raise ValueError('行动者须为人物')
    device = roles['device']
    ref = _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None:
        raise ValueError('物品未挂载 devices.Coupling')
    if coupling['state'] == 'locked':
        raise ValueError('耦合装置已锁定，不能单端拆除')
    target = roles['target']
    attachment = state['components'].get(target, {}).get('devices.ToyAttachment')
    if attachment is None or attachment['device'] != ref or attachment['mode'] != 'coupled':
        raise ValueError('目标未连接该耦合端')
    if 'end' in params and params['end'] != attachment['end']:
        raise ValueError('耦合端不匹配')
    return {target: {'devices.ToyAttachment': None}}


def lock_coupling(state, roles, params):
    _keys(roles, {'actor', 'device'})
    _keys(params, set())
    if not roles['actor'].startswith('character:'):
        raise ValueError('行动者须为人物')
    device = roles['device']
    ref = _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None:
        raise ValueError('物品未挂载 devices.Coupling')
    if coupling['state'] != 'unlocked':
        raise ValueError('耦合装置已经锁定')
    actor = roles['actor'].removeprefix('character:')
    if coupling['keyholder'] != actor:
        raise ValueError('只有钥匙持有人可以锁定耦合装置')
    attachments, required, complete = _coupling_attachments_complete(state, ref, coupling)
    if not complete:
        raise ValueError('两端尚未全部连接，不能锁定')
    if coupling['ends'] == 2:
        owners = [attachments[end][0] for end in required]
        if owners[0] == owners[1]:
            raise ValueError('两端不能连接同一部位')
    return {device: {'devices.Coupling': {'state': 'locked'}}}


def unlock_coupling(state, roles, params):
    _keys(roles, {'actor', 'device'})
    _keys(params, set())
    if not roles['actor'].startswith('character:'):
        raise ValueError('行动者须为人物')
    device = roles['device']
    _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None:
        raise ValueError('物品未挂载 devices.Coupling')
    if coupling['state'] != 'locked':
        raise ValueError('耦合装置尚未锁定')
    actor = roles['actor'].removeprefix('character:')
    if coupling['keyholder'] != actor:
        raise ValueError('只有钥匙持有人可以解锁耦合装置')
    return {device: {'devices.Coupling': {'state': 'unlocked'}}}


def apply_coupling_pressure(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, {'pressure'})
    pressure = _nonnegative(params['pressure'])
    if pressure > 100:
        raise ValueError('压力不能超过 100')
    device = roles['device']
    ref = _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None:
        raise ValueError('物品未挂载 devices.Coupling')
    attachments, required, complete = _coupling_attachments_complete(state, ref, coupling)
    if not complete:
        raise ValueError('两端尚未全部连接')
    if pressure > coupling['max_pressure']:
        raise ValueError('压力超过装置安全上限')
    safety = state['components'].get(device, {}).get('devices.DeviceSafety')
    if safety is not None and pressure > safety['safe_limit']:
        raise ValueError('压力超过设备安全上限')
    if pressure == coupling['pressure']:
        raise ValueError('压力没有变化')
    return {device: {'devices.Coupling': {'pressure': pressure}}}


def set_coupling_channel(state, roles, params):
    _keys(roles, {'device'})
    _keys(params, {'channel_state'})
    value = params['channel_state']
    if value not in ('open', 'blocked'):
        raise ValueError('未知通道状态')
    device = roles['device']
    _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None:
        raise ValueError('物品未挂载 devices.Coupling')
    if not coupling['through']:
        raise ValueError('装置没有贯通通道')
    if coupling['channel_state'] == value:
        raise ValueError('通道状态没有变化')
    return {device: {'devices.Coupling': {'channel_state': value}}}


def coupling_flow(state, roles, params):
    _keys(roles, {'source', 'device', 'target'})
    _keys(params, {'substance', 'amount'})
    amount = _positive(params['amount'])
    source, device, target = roles['source'], roles['device'], roles['target']
    if source == target:
        raise ValueError('贯通两端不能相同')
    _toy_item_key(state, device)
    coupling = state['components'].get(device, {}).get('devices.Coupling')
    if coupling is None or not coupling['through']:
        raise ValueError('装置没有贯通通道')
    if coupling['channel_state'] != 'open':
        raise ValueError('贯通通道已阻塞')
    if not _exists_owner(state, source) or not _exists_owner(state, target):
        raise ValueError('贯通流体主体不存在')
    component = _account_key(params['substance'])
    writer = _Accounts(state)
    writer.flow(source, component, 'emit', amount)
    writer.flow(device, component, 'receive', amount)
    writer.transfer(device, target, component, amount)
    edits = writer.edits()
    target_current = writer.get(target, component)['row']['current']
    _merge_edits(edits, {target: _projection_edits(state, target, component, target_current)})
    return edits


def ejaculate(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'amount'}, {'substance'})
    amount = _positive(params['amount'])
    substance = params.get('substance', 'semen')
    source, target = roles['source'], roles['target']
    if source == target:
        raise ValueError('转移双方不能相同')
    if not _exists_owner(state, target):
        raise ValueError('目标实体不存在')
    component = _account_key(substance)
    writer = _Accounts(state)
    writer.flow(source, component, 'emit', amount)
    writer.flow(target, component, 'receive', amount)
    edits = writer.edits()
    target_current = writer.get(target, component)['row']['current']
    _merge_edits(edits, {target: _projection_edits(state, target, component, target_current)})
    record = state.get('components', {}).get(source, {}).get('play.Ejaculation')
    if record is not None:
        values = {'last_volume': amount, 'requested_volume': amount, 'actual_volume': amount,
                  'state': 'spent'}
        patch = _changed(record, values)
        if patch:
            _merge_edits(edits, {source: {'play.Ejaculation': patch}})
    return edits


def urinate(state, roles, params):
    _keys(roles, {'source', 'target'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    return ejaculate(state, roles, {'amount': amount, 'substance': 'urine'})


def fill_lactation(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    lactation = state['components'].get(owner, {}).get('reproduction.Lactation')
    if lactation is None:
        raise ValueError('目标未挂载 reproduction.Lactation')
    old = lactation['milk']['current']
    capacity = lactation['milk']['capacity']
    current = min(old + amount, capacity)
    added = current - old
    if added <= 0:
        raise ValueError('乳汁储量已满，没有可填入容量')
    values = {'milk': {'current': current, 'capacity': capacity}, 'state': 'producing'}
    patch = _changed(lactation, values)
    edits = {owner: {'reproduction.Lactation': patch}}
    from .fluids import ACCOUNT_COMPONENTS
    writer = _Accounts(state)
    account = ACCOUNT_COMPONENTS['breast_milk']
    writer.seed(owner, account, old, capacity)
    writer.flow(owner, account, 'receive', added)
    _merge_edits(edits, writer.edits())
    return edits


def drain_lactation(state, roles, params):
    _keys(roles, {'owner'})
    _keys(params, {'amount'})
    amount = _positive(params['amount'])
    owner = roles['owner']
    lactation = state['components'].get(owner, {}).get('reproduction.Lactation')
    if lactation is None:
        raise ValueError('目标未挂载 reproduction.Lactation')
    old = lactation['milk']['current']
    if old < amount:
        raise ValueError('乳汁储量不足')
    capacity = lactation['milk']['capacity']
    current = old - amount
    values = {'milk': {'current': current, 'capacity': capacity}}
    patch = _changed(lactation, values)
    edits = {owner: {'reproduction.Lactation': patch}}
    from .fluids import ACCOUNT_COMPONENTS
    writer = _Accounts(state)
    account = ACCOUNT_COMPONENTS['breast_milk']
    writer.seed(owner, account, old, capacity)
    writer.flow(owner, account, 'emit', amount)
    _merge_edits(edits, writer.edits())
    return edits
