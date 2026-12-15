"""Bounded, branch-local laws. Management declares them; only ordinary turns fire them."""

import operator
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, model_validator

from action_contract import Generation, Ref
from author_contract import Attach, Text, Value
from domains.lifecycle import Key, Strict
from property_types import Label
from type_system.registry import Alias, Qualified


OPS = frozenset({'rule', 'remove_rule'})
LIMIT = 128
_KEY = TypeAdapter(Key)
_COMPARE = {'eq': operator.eq, 'ne': operator.ne, 'lt': operator.lt,
            'le': operator.le, 'gt': operator.gt, 'ge': operator.ge}


class _Turn(Strict):
    kind: Literal['turn']


class _Every(Strict):
    kind: Literal['every']
    minutes: int = Field(gt=0, le=2**53 - 1)


class _Action(Strict):
    kind: Literal['action']
    type: Qualified
    roles: dict[Alias, Ref] = Field(default_factory=dict, max_length=16)

    @model_validator(mode='after')
    def real_roles(self):
        if any(ref.startswith('status:') for ref in self.roles.values()):
            raise ValueError('动作角色不能是状态')
        return self


class _Event(Strict):
    kind: Literal['event']
    id: Key


class _Presence(Strict):
    op: Literal['has_status', 'missing_status']
    id: Key


class _Slot(Strict):
    target: Ref
    field: Text

    @model_validator(mode='after')
    def status_value(self):
        if self.target.startswith('status:'):
            _KEY.validate_python(self.target[7:])
            if self.field != 'value':
                raise ValueError('状态只支持 value 字段')
        return self


class _Compare(_Slot):
    op: Literal['eq', 'ne', 'lt', 'le', 'gt', 'ge']
    value: Value

    @model_validator(mode='after')
    def ordering(self):
        if self.op not in ('eq', 'ne') and type(self.value) is not int:
            raise ValueError('大小比较需要整数')
        return self


class _Add(_Slot):
    op: Literal['add']
    value: int = Field(ge=-(2**53 - 1), le=2**53 - 1)


class _Set(_Slot):
    op: Literal['set']
    value: Value


class _Floor(_Slot):
    op: Literal['prevent_decrease']


class _RemoveStatus(Strict):
    op: Literal['remove_status']
    id: Key


_Trigger = Annotated[_Turn | _Every | _Action | _Event, Field(discriminator='kind')]
_Condition = Annotated[_Compare | _Presence, Field(discriminator='op')]
_Effect = Annotated[_Add | _Set | _Floor | Attach | _RemoveStatus, Field(discriminator='op')]


class _Rule(Strict):
    label: Label | None = None
    text: Text | None = None
    when: _Trigger | None = None
    conditions: list[_Condition] = Field(default_factory=list, max_length=8)
    effect: _Effect | None = None

    @model_validator(mode='after')
    def shape(self):
        if self.when is None:
            if not self.text or self.effect is not None or self.conditions:
                raise ValueError('纯叙事规则需 text，不能带条件或效果')
        elif self.effect is None:
            raise ValueError('触发规则需要一个效果')
        elif isinstance(self.effect, Attach) and self.effect.minutes and self.effect.turns:
            raise ValueError('状态期限只选 turns 或 minutes')
        return self

    def references(self):
        refs = {item.target for item in (*self.conditions, self.effect) if isinstance(item, (_Slot, Attach))}
        if isinstance(self.when, _Action):
            refs.update(set(self.when.roles.values()) - {'external'})
        return {ref for ref in refs if not ref.startswith('status:')}


class _Declare(_Rule):
    op: Literal['rule']
    id: Key


class _Remove(Strict):
    op: Literal['remove_rule']
    id: Key


class _Stored(_Rule):
    remainder: int = Field(default=0, ge=0)
    bindings: dict[Ref, Generation] = Field(default_factory=dict, max_length=25)
    fault: Literal['stale', 'unavailable', 'rejected'] | None = None

    @model_validator(mode='after')
    def runtime(self):
        period = self.when.minutes if isinstance(self.when, _Every) else 1
        if self.remainder >= period or self.bindings.keys() != self.references():
            raise ValueError('规则余数或代次绑定无效')
        return self


_OP = TypeAdapter(Annotated[_Declare | _Remove, Field(discriminator='op')])
_RULES = TypeAdapter(Annotated[dict[Key, _Stored], Field(max_length=LIMIT)])


def validate(state):
    """Validate persisted shape, never require expired targets to exist on load."""
    if 'author' in state:
        _RULES.validate_python(state['author'].get('rules'), strict=True)


def _check_action(state, name):
    import composition
    import domain_actions
    import spatial_actions
    import stdlib

    if name == 'economy.Paid' or name in composition.actions | domain_actions.actions | spatial_actions.actions:
        return
    if name in stdlib.actions(stdlib.pinned(state['definitions'])):
        return
    if not any(spec['record']['type'] == name for spec in state['rewrites']['transforms'].values()):
        raise ValueError(f'没有对应的动作回执：{name}')


def _bind(state, rule):
    if rule.when is None:
        return {}
    import authoring

    if isinstance(rule.when, _Action):
        _check_action(state, rule.when.type)
    bindings = {}
    for ref in sorted(rule.references()):
        if not authoring.exists(state, ref):
            raise ValueError(f'规则引用不存在：{ref}')
        if ref.startswith(('local:', 'detail:')):
            raise ValueError('规则主体需要稳定的实例代次')
        # A new avatar in this management batch gets its first generation at commit.
        bindings[ref] = state['generations'].get(ref, 1)
    for item in (*rule.conditions, rule.effect):
        if isinstance(item, Attach):
            authoring.validate_status_op(state, item.model_dump(exclude_unset=True))
        elif isinstance(item, _Slot):
            if item.target.startswith('status:') and not authoring.exists(state, item.target):
                continue  # Status IDs are slots, including ones a later rule will grant.
            current = authoring.get_value(state, item.target, item.field)
            expected = int if isinstance(item, (_Add, _Floor)) else type(item.value)
            if current is not None and type(current) is not expected:
                raise ValueError(f'规则字段类型不符：{item.target}.{item.field}')
    return bindings


def apply(state, op: dict):
    """Install/replace or remove a law on the management working copy only."""
    request = _OP.validate_python(op)
    rules = state['author']['rules']
    if isinstance(request, _Remove):
        if request.id not in rules:
            raise ValueError(f'规则不存在：{request.id}')
        del rules[request.id]
        return
    if len(rules) >= LIMIT and request.id not in rules:
        raise ValueError('规则数量已达上限')
    raw = request.model_dump(exclude={'op', 'id'}, exclude_unset=True)
    if bindings := _bind(state, request):
        raw['bindings'] = bindings
    if isinstance(request.when, _Every):
        raw['remainder'] = 0
    _Stored.model_validate(raw)
    rules[request.id] = raw


def _receipt_matches(row, rule):
    if row['type'] != rule.when.type:
        return False
    for role, ref in rule.when.roles.items():
        if row['roles'].get(role) != ref:
            return False
        if ref != 'external' and row['generations'].get(role) != rule.bindings[ref]:
            return False
    return True


def _count(previous, state, rule, raw):
    when = rule.when
    if isinstance(when, _Every):
        count, raw['remainder'] = divmod(rule.remainder + state['turn']['minutes'], when.minutes)
        return count
    if isinstance(when, _Action):
        return sum(_receipt_matches(row, rule) for row in state['turn'].get('outcomes', ()))
    if isinstance(when, _Event):
        return int(when.id in state['graph']['events'] and when.id not in previous['graph']['events'])
    return 1


def _matches(state, condition, recorder=None, key=None):
    import authoring

    if isinstance(condition, _Presence):
        actual = authoring.exists(state, 'status:' + condition.id)
        matched = actual == (condition.op == 'has_status')
    else:
        actual = authoring.get_value(state, condition.target, condition.field)
        matched = type(actual) is type(condition.value) and _COMPARE[condition.op](actual, condition.value)
    if recorder is not None:
        recorder.record('status.guard', key, matched, dependencies=[condition.model_dump(mode='json'), actual])
    return matched


def _write(previous, state, effect, count):
    import authoring

    if isinstance(effect, Attach):
        statuses = state['author']['statuses']
        if effect.id not in statuses and len(statuses) >= 1024:
            raise ValueError('状态数量已达上限')
        authoring.put_status(state, effect.model_dump(exclude_unset=True), source='rule')
        return
    if isinstance(effect, _RemoveStatus):
        if authoring.exists(state, 'status:' + effect.id):
            authoring.remove_status(state, effect.id, source='rule')
        return
    slot = effect.target, effect.field
    if isinstance(effect, _Set):
        value = effect.value
    else:
        current = authoring.get_value(state, *slot)
        if type(current) is not int:
            raise ValueError('规则需要已初始化的整数')
        if isinstance(effect, _Floor):
            value = authoring.get_value(previous, *slot)
            if type(value) is not int or current >= value:
                return
        else:
            value = current + effect.value * count
    authoring.set_value(state, *slot, value, source='rule')
    return slot


def settle(previous, state, *, recorder=None):
    """One endpoint pass, then floors. Return successful scalar writes for lifecycle tracking."""
    records = state.get('author', {}).get('rules', {})
    writes = set()
    if not records:
        return writes
    import authoring

    rules = _RULES.validate_python(records, strict=True)
    for key in sorted(rules, key=lambda k: (isinstance(rules[k].effect, _Floor), k)):
        rule = rules[key]
        if rule.when is None:
            continue
        raw = records[key]
        count = _count(previous, state, rule, raw)
        if recorder is not None:
            recorder.record('status.trigger', key, [count, raw.get('remainder')], dependencies=rule.bindings)
        if not count:
            continue
        raw.pop('fault', None)
        if any(state['generations'].get(ref) != gen for ref, gen in rule.bindings.items()):
            raw['fault'] = 'stale'
            continue
        try:
            if not all(authoring.exists(state, ref) for ref in rule.bindings):
                raw['fault'] = 'unavailable'
                continue
            if not all(_matches(state, condition, recorder, (key, str(i)))
                       for i, condition in enumerate(rule.conditions)):
                continue
        except (KeyError, ValueError):
            raw['fault'] = 'unavailable'
            continue
        try:
            effect = rule.effect
            if recorder is not None and isinstance(effect, _Slot):
                before = authoring.get_value(state, effect.target, effect.field)
            if slot := _write(previous, state, effect, count):
                writes.add(slot)
                if recorder is not None:
                    recorder.record('status.write', key, [slot, before, authoring.get_value(state, *slot)])
        except (KeyError, ValueError):
            # authoring checks permissions and bounds before each individual write.
            raw['fault'] = 'rejected'
    return writes
