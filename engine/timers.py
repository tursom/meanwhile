"""One elapsed-minute queue for scene changes, property edits and approved rewrites."""

import json
from typing import Annotated, Literal

from pydantic import Field, model_validator

import generations
from action_contract import Action, Generation, Ref
from domains.lifecycle import Key, Positive, Strict
from type_system.registry import Qualified
from type_system.values import capabilities, reference_target, resolve_value, validate_value


def world_time(op, **fields):
    from meanwhile_native import world_time as run
    fields['op'] = op
    return json.loads(run(json.dumps(fields, ensure_ascii=False, allow_nan=False, separators=(',', ':'))))


class PropertyTask(Strict):
    owner: str = Field(pattern=r'\S')
    component: Qualified | None = None
    field: Key
    op: Literal['set', 'increase', 'decrease']
    value: str | int | bool | dict[Literal['current', 'capacity'], int]

    @model_validator(mode='after')
    def check_operation(self):
        if self.op != 'set' and (type(self.value) is not int or self.value <= 0):
            raise ValueError('属性增减量须为正整数')
        return self


class Timer(PropertyTask):
    after: Positive


class PendingTimer(PropertyTask):
    due: Positive
    bindings: dict[Ref, Generation]


class ActionTimer(Strict):
    after: Positive
    action: Action


class PendingAction(Strict):
    due: Positive
    action: Action
    bindings: dict[Ref, Generation]


TimerEdits = Annotated[dict[Key, Timer | ActionTimer | None], Field(max_length=128)]
PendingTimers = Annotated[dict[Key, PendingTimer | PendingAction], Field(max_length=128)]


def _orphan(state, action, declaration):
    from transform_ledger import kind_of

    for key, kind in declaration['roles'].items():
        if kind_of(state, action['roles'][key]) != kind:
            return True
    for key, name in declaration.get('params', {}).items():
        target = reference_target(state['definitions'], name)
        if target and action['params'][key] not in state[target]:
            return True
    return False


def _check_action(state, action):
    import composition
    import domain_actions
    import spatial_actions

    library = state['rewrites']
    name, roles, params = action['type'], action['roles'], action['params']
    if (name not in library['scheduled'] or name not in library['transforms'] or name == 'economy.Pay' or
            name in composition.actions or name in domain_actions.actions or name in spatial_actions.actions):
        raise ValueError(f'未获调度许可的声明变换：{name}')
    declaration = library['transforms'][name]
    declared = declaration.get('roles', {})
    types = declaration.get('params', {})
    if ('actor' in roles or 'actor' in declared or 'core.Character' in declared.values() or
            any(ref.startswith('character:') for ref in roles.values())):
        raise ValueError('定时变换不得指定 actor 或代替任何人物行动')
    if not declared or roles.keys() != declared.keys() or params.keys() != types.keys():
        raise ValueError('定时变换角色或参数不完整或多余')
    for key, value_type in types.items():
        spec = resolve_value(state['definitions'], value_type)
        if spec.get('target') == 'characters':
            raise ValueError('定时变换不得传入人物引用')
        validate_value(spec, params[key], state=state)
    if _orphan(state, action, declaration):
        raise ValueError(f'定时变换目标不存在或类型不符：{name}')


def _binding(state, task):
    """Only declared property slots, never a path into the snapshot."""
    owner, component, alias = task['owner'], task.get('component'), task['field']
    if component:
        values = state['components'].get(owner, {}).get(component, {})
        if alias in values:
            definitions = state['definitions']
            prop = definitions['components'][component]['properties'][alias]
            return values, definitions['properties'][prop]
    else:
        kind, _, key = owner.partition(':')
        graph = state['graph']
        if kind in ('node', 'edge') and (obj := graph[kind + 's'].get(key)):
            fields = graph[kind + '_types'].get(obj['type'], {}).get('fields', {})
            if alias in fields and alias in obj['properties']:
                return obj['properties'], fields[alias]
    return None


def _slot(task):
    prefix = task['component'] + '.' if task.get('component') else ''
    return task['owner'], prefix + task['field']


def _bindings(state, task):
    if 'action' in task:
        action = task['action']
        refs = set(action['roles'].values())
        params = state['rewrites']['transforms'][action['type']].get('params', {})
        values = ((kind, action['params'][name]) for name, kind in params.items())
    else:
        refs = {task['owner']}
        values = [(_binding(state, task)[1]['type'], task['value'])]
    for kind, value in values:
        if target := reference_target(state['definitions'], kind):
            refs.add(target.removesuffix('s') + ':' + value)
    if not refs <= state['generations'].keys():
        raise ValueError('定时任务缺少目标实例代次')
    return {ref: state['generations'][ref] for ref in sorted(refs)}


def validate(state):
    """Validate live work, not historical turn input. Deltas use the value at firing."""
    for event in state['pending']:
        task = event['task']
        if task['kind'] == 'pose' and task.get('target') == state['controlled_id']:
            raise ValueError('不得自动替玩家行动')
    if not state['timers']:
        return
    errors = world_time('validate', now=state['world']['elapsed_minutes'], tasks=[
        (key, task['due'], None if 'action' in task else _slot(task)) for key, task in state['timers'].items()])
    for key, task in state['timers'].items():
        if key in errors:
            raise ValueError(errors[key])
        if 'action' in task:
            _check_action(state, task['action'])
            generations.bind(state, task['action'])
            if task['bindings'] != _bindings(state, task):
                raise ValueError(f'定时动作目标代次不符：{key}')
            continue
        binding = _binding(state, task)
        if not binding:
            raise ValueError(f'定时任务目标属性不存在：{key}')
        spec = resolve_value(state['definitions'], binding[1]['type'])
        if task['op'] not in capabilities(spec):
            raise ValueError(f'定时任务没有属性操作权限：{key}')
        if task['op'] == 'set':
            validate_value(spec, task['value'], state=state)
        if task['bindings'] != _bindings(state, task):
            raise ValueError(f'定时任务目标代次不符：{key}')


def prune(state, previous=None):
    """A task is a weak reference. Never let a later reused ID inherit it."""
    for key, task in list(state['timers'].items()):
        if any(state['generations'].get(ref) != number for ref, number in task['bindings'].items()):
            del state['timers'][key]
            continue
        if 'action' in task:
            action = task['action']
            declaration = state['rewrites']['transforms'][action['type']]
            if _orphan(state, action, declaration):
                del state['timers'][key]
            continue
        binding = _binding(state, task)
        if not binding:
            del state['timers'][key]
            continue
        value_type = binding[1]['type']
        kind, _, name = task['owner'].partition(':')
        if previous and kind in ('node', 'edge'):
            group = kind + 's'
            if (previous['graph'][group][name]['type'] != state['graph'][group][name]['type'] or
                    _binding(previous, task)[1]['type'] != value_type):
                del state['timers'][key]
                continue
        target = reference_target(state['definitions'], value_type)
        if target and task['value'] not in state[target]:
            del state['timers'][key]


def _edit(state, task, *, apply, tracing=False):
    from type_modules import edit_property
    binding = _binding(state, task)
    if not binding:
        raise ValueError(f"定时任务目标属性不存在：{_slot(task)}")
    props, meta = binding
    field, value = task['field'], task['value']
    edit = value if task['op'] == 'set' else {task['op']: value}
    result = edit_property(state['definitions'], meta, props[field], edit)
    if apply:
        before = props[field]
        props[field] = result
        if tracing:
            return {'before': before, 'after': result}


def _manual_write(request, task):
    owner, field = task['owner'], task['field']
    kind, _, key = owner.partition(':')
    if kind in ('node', 'edge') and key in getattr(request.graph, kind + 's'):
        return True
    if component := task.get('component'):
        changes = request.components.get(owner, {})
        if not isinstance(changes, dict):
            return True
        patch = changes.get(component, {})
        return not isinstance(patch, dict) or field in patch
    return field in request.graph.property_edits.get(owner, {})


def settle(state, request, computed, effects, *, run_action, recorder=None):
    """Work only on the turn copy, after tick() has advanced to the actual endpoint."""
    from scenes import SceneTasks

    pending, events = state['timers'], state['pending']
    now = state['world']['elapsed_minutes']
    if not (pending or events or request.timers):
        if recorder is not None:
            recorder.record('dispatch', 'timers', {'cancelled': [], 'order': []}, dependencies={'due_through': now})
        return set()
    handlers = SceneTasks(state, tracing=recorder is not None)
    # Future entries only need an index/ID and deadline. Don't resolve manual
    # patches or ship rule writes unless a slot might actually be claimed.
    claims = False
    scenes = []
    for event in events:
        if event['due'] > now:
            scenes.append((event['due'], None, False))
            continue
        slot = handlers.slot(event['task'])
        scenes.append((event['due'], slot, handlers.manual_write(request, slot)))
        claims = True
    named = {}
    for key, task in pending.items():
        if 'action' in task or task['due'] > now:
            named[key] = task['due'], None, False
        else:
            named[key] = task['due'], _slot(task), _manual_write(request, task)
            claims = True
    plan = world_time('dispatch', now=now, scenes=scenes, named=named, computed=list(computed) if claims else [],
                      effects=[(row['actor'], row['field']) for row in effects] if claims else [],
                      edits=[(key, edit is None) for key, edit in request.timers.items()])
    for key in plan['cancelled']:
        del pending[key]
    due = plan['order']
    if recorder is not None:
        recorder.record('dispatch', 'timers', {
            'cancelled': plan['cancelled'], 'order': [tuple(row[:3]) for row in due],
        }, dependencies={'due_through': now})
    if not due:
        return set()
    writes = set()
    for minute, is_named, key, conflict in due:
        task = pending[key] if is_named else events[key]['task']
        if is_named and any(state['generations'].get(ref) != number for ref, number in task['bindings'].items()):
            raise ValueError(f'定时任务目标已换代：{key}')
        if 'action' in task:
            action = task['action']
            _check_action(state, action)
            run_action(action, minute, key)
            del pending[key]
            continue
        slot = named[key][1] if is_named else scenes[key][1]
        if conflict:
            raise ValueError(f'定时任务与本轮写入冲突：{key} {slot}')
        if is_named:
            change = _edit(state, task, apply=True, tracing=recorder is not None)
            del pending[key]
        else:
            change = handlers.run(task, apply=True)
            state['scenes'][task['scene']]['last_updated'] = minute
        if recorder is not None:
            kind = 'timer' if is_named else 'scene_task'
            row = {'at': minute, 'slot': slot, 'generation': state['generations'].get(slot[0]),
                   'task': task, 'write': change}
            recorder.record(kind, str(key), row)
            if change is not None and (capture := getattr(recorder, 'capture', None)):
                capture(state, kind, str(key), minute, row)
        writes.add(slot)
    state['pending'] = [events[i] for i in plan['keep']]
    return writes


def finish(previous, state, edits):
    prune(state, previous)
    after = {key: edit.after for key, edit in edits.items() if edit is not None}
    if not after:
        return
    deadlines = world_time('deadlines', now=state['world']['elapsed_minutes'], after=after)
    for key, edit in edits.items():
        if edit is not None:
            task = edit.model_dump(exclude={'after'})
            task['due'] = deadlines[key]
            if 'action' in task:
                _check_action(state, task['action'])
                generations.bind(state, task['action'])
            else:
                _edit(state, task, apply=False)
            task['bindings'] = _bindings(state, task)
            state['timers'][key] = task
