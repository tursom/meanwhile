"""Branch-local clocks and facets. Callers own the transaction and the working copy."""
from copy import deepcopy
from typing import Literal

from pydantic import Field, JsonValue

from contracts import Nonblank, Strict
from domains.lifecycle import Key
from domains import evolution_jobs as jobs, evolution_view
from resource_runtime import _entries
from runtime import evolution as kernel
from type_system.registry import Qualified


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class Clock(Strict):
    kind: Literal['native', 'independent']
    unit: Nonblank
    initial: int = Field(default=0, ge=0, le=10**15)


class Projection(Strict):
    edges: list[Qualified]
    direction: Literal['forward', 'reverse', 'both'] = 'forward'


class Layer(Strict):
    space: Literal['native', 'graph', 'abstract']
    clock: Qualified | None = None
    places: list[Qualified] = []
    movement: Projection | None = None
    hearing: Projection | None = None


class Facet(Strict):
    actor: Nonblank
    layer: Qualified
    position: Nonblank = 'native'


class Message(Strict):
    emit: Qualified
    message: Nonblank
    decision: bool = False
    choices: list[Qualified] = []
    to: Key


class Bridge(Message):
    sender: Key = Field(alias='from')
    on: Qualified
    delay: int = Field(ge=1, le=10**15)


class Task(Message):
    at: int = Field(ge=1, le=10**15)


class Guard(Strict):
    node: Key
    field: Qualified
    maximum: int


class Action(Strict):
    facet: Key
    switch: Key | None = None
    move: bool = False
    at: Nonblank | None = None
    emit: Qualified | None = None
    guard: Guard | None = None
    duration: int = Field(default=0, ge=0, le=10**15)


class Node(Strict):
    type: Qualified
    layer: Qualified
    properties: dict[str, JsonValue] = {}


class Edge(Strict):
    type: Qualified
    source: Nonblank
    target: Nonblank
    properties: dict[str, JsonValue] = {}
    enabled: bool = True


class DomainGraph(Strict):
    nodes: dict[Key, Node] = Field(default_factory=dict, max_length=2048)
    edges: dict[Key, Edge] = Field(default_factory=dict, max_length=8192)
    node_types: dict[Qualified, dict[str, JsonValue]] = {}


class Domains(Strict):
    clocks: dict[Qualified, Clock] = Field(default_factory=dict, max_length=64)
    layers: dict[Qualified, Layer] = Field(min_length=1, max_length=64)
    facets: dict[Key, Facet] = Field(min_length=1, max_length=256)
    active: Key
    bridges: dict[Qualified, Bridge] = Field(default_factory=dict, max_length=128)
    actions: dict[Qualified, Action] = Field(default_factory=dict, max_length=256)
    schedule: list[Task] = Field(default_factory=list, max_length=1024)
    graph: DomainGraph = Field(default_factory=DomainGraph)
    programs: list[Qualified] = Field(default_factory=list, max_length=128)
    jobs: dict[str, JsonValue] = {}


def layer(rt, facet=None):
    return rt['layers'][rt['facets'][facet or rt['active']]['layer']]


def _clock(rt, facet=None):
    return layer(rt, facet).get('clock')


def _bind(rt):
    active = rt['active']
    for key, node in rt['graph']['nodes'].items():
        expected = rt['layers'][node['layer']].get('clock')
        require(key in rt['owners'] and rt['owners'][key] == expected, '节点时钟归属不符')
    axis = _clock(rt) or ':' + rt['facets'][active]['layer']
    channels = tuple((key, b['from'], _clock(rt, b['to']), b['to']) for key, b in sorted(rt['bridges'].items()))
    domain = kernel.Domain(rt, axis, channels, holder=active)
    domain.check()
    return domain


def _position(rt, ref, layer_id):
    node = rt['graph']['nodes'].get(ref.removeprefix('node:'))
    return (ref.startswith('node:') and node and node['layer'] == layer_id
            and node['type'] in rt['layers'][layer_id]['places'])


def _check_message(rt, message):
    target = message['to']
    require(target in rt['facets'] and _clock(rt, target), '投递须指向有钟的形态')
    require(message['decision'] == bool(message['choices']), '待答事件须有选项，普通事件不接受选项')
    for choice in message['choices']:
        spec = rt['actions'].get(choice)
        require(spec and spec['facet'] == target and not spec.get('duration') and not spec.get('guard')
                and not spec.get('at') and not spec.get('move'), '待答选项必须是接收者可用的即时动作')


def _enqueue(rt, message, due, parent=None, bridge=None):
    require(len(rt['queue']) < 4096 and due < 10**18, '域任务队列或时间超限')
    rt['queue'].append({k: message[k] for k in ('emit', 'to', 'message', 'decision', 'choices')} |
                       {'at': due, 'clock': _clock(rt, message['to']), 'parent': parent, 'bridge': bridge})


def initialize(state, base, config):
    require(not (base.domains and config.domains), '不能同时定义两份域配置')
    require(not base.bindings.keys() & config.bindings.keys(), '图程序重复绑定')
    spec = Domains.model_validate(config.domains or base.domains)
    rt = spec.model_dump(exclude_none=True, by_alias=True)
    rt.update(times={}, owners={}, native=None, seed=state['resources']['seed'], pending={}, inbox={},
              serials={}, queue=[], bindings={**base.bindings, **config.bindings})
    for name, clock in rt['clocks'].items():
        if clock['kind'] == 'native':
            require(rt['native'] is None and clock['initial'] == 0, '原生钟只能绑定一次且不能指定非零初值')
            rt['native'] = name
        rt['times'][name] = clock['initial']
    for entry in rt['layers'].values():
        clock = entry.get('clock')
        require(clock is None or clock in rt['times'], '层引用未知时钟')
        if entry['space'] == 'native':
            require(clock and clock == rt['native'], '原生层须绑定原生钟')
        elif clock:
            require(clock != rt['native'], '非原生层不能直接推进原生钟')
    nodes = rt['graph']['nodes']
    for key, node in nodes.items():
        require(node['layer'] in rt['layers'], '节点引用未知层')
        rt['owners'][key] = rt['layers'][node['layer']].get('clock')
    for edge in rt['graph']['edges'].values():
        refs = [edge[k] for k in ('source', 'target')]
        require(all(r.startswith('node:') and r[5:] in nodes for r in refs)
                and len({nodes[r[5:]]['layer'] for r in refs}) == 1, '图边端点必须在同一层')
    seen = set()
    for f in rt['facets'].values():
        pair = (f['actor'], f['layer'])
        require(pair not in seen and f['layer'] in rt['layers'] and f['actor'].startswith('character:')
                and f['actor'][10:] in state['characters'], '形态身份或层无效')
        seen.add(pair)
        if rt['layers'][f['layer']]['space'] == 'graph':
            require(_position(rt, f['position'], f['layer']), '形态没有有效位置')
        else:
            require(f['position'] == 'native', '原生层和无空间层不接受自定义位置')
    if rt['active'] not in rt['facets'] or rt['facets'][rt['active']]['actor'] != 'character:' + state['controlled_id']:
        control(rt, state['controlled_id'])
    for action in rt['actions'].values():
        source = rt['facets'].get(action['facet'])
        require(source, '动作引用未知形态')
        if action.get('switch'):
            dest = rt['facets'].get(action['switch'])
            require(dest and dest['actor'] == source['actor'] and not action['move'] and not action['duration']
                    and not action.get('emit'), '切换不得改变身份、移动、发件或耗时')
        if action.get('at'):
            require(_position(rt, action['at'], source['layer']), '动作前置地点无效')
        if guard := action.get('guard'):
            require(nodes.get(guard['node'], {}).get('layer') == source['layer'], '动作守卫不能跨层读取')
    require('core.Acknowledge' not in rt['actions'], '系统回应动作名不可占用')
    for bridge in rt['bridges'].values():
        _check_message(rt, bridge)
        require(bridge['from'] in rt['facets'] and bridge['from'] != bridge['to'], '无效的桥来源')
    for task in rt.pop('schedule'):
        _check_message(rt, task)
        require(task['at'] > rt['times'][_clock(rt, task['to'])], '任务必须在未来')
        _enqueue(rt, task, task['at'])
    programs = dict(_entries(state['resources']['catalog'], 'core.GraphProgram'))
    ids = set(rt['programs']) | set(rt['bindings'].values())
    require(ids <= programs.keys(), '未装配的图程序')
    rt['programs'] = {k: deepcopy(programs[k]) for k in sorted(ids)}
    if ids:
        for name, program in rt['programs'].items():
            require('clock' not in program or program['clock'] in rt['times'], f'{name} 引用未知时钟')
        kernel.validate(rt['programs'], rt['bindings'], rt['graph'])
    for spec in rt['actions'].values():
        if guard := spec.get('guard'):
            require(guard['field'] in rt['bindings'], '动作守卫缺少派生字段提供者')
    if job_spec := rt.pop('jobs'):
        jobs.initialize(rt, job_spec)
        for resource in rt['jobs']['resources'].values():
            require(rt['layers'].get(resource['layer'], {}).get('clock') == resource['clock'], '任务资源归属错误')
        require(not rt['actions'].keys() & rt['jobs']['actions'].keys(), '动作名称冲突')
        require('core.Acknowledge' not in rt['jobs']['actions'], '系统回应动作名不可占用')
    _bind(rt)
    return rt


def control(rt, who):
    candidates = [k for k, f in rt['facets'].items() if f['actor'] == 'character:' + who]
    require(candidates, '该身份未绑定形态')
    rt['active'] = next((k for k in candidates if layer(rt, k)['space'] == 'native'), candidates[0])


def check_state(state):
    rt = state['evolution']
    require(rt.get('active') in rt.get('facets', {}) and
            rt['facets'][rt['active']]['actor'] == 'character:' + state['controlled_id'], '无效的活动形态')
    if rt.get('native'):
        require(rt['times'][rt['native']] == state['world']['elapsed_minutes'], '原生钟不一致')
    for f in rt['facets'].values():
        require(f['actor'][10:] in state['characters'], '形态身份已失效')
        if rt['layers'][f['layer']]['space'] == 'graph':
            require(_position(rt, f['position'], f['layer']), '形态位置失效')


def _event(rt, report, event):
    clock = report['clock'] or rt['active']
    n = rt['serials'].get(clock, 0) + 1
    rt['serials'][clock] = n
    event = {'id': f'{clock}:{n}', 'clock': report['clock'], **event}
    report['events'].append(event)
    require(len(report['events']) <= 4096, '演化事件超限')
    return event['id']


def _react(domain, rt, report, incoming):
    if not incoming or not rt['programs'] or report['clock'] is None:
        return
    for event in domain.settle(rt, rt['graph'], incoming=incoming):
        _event(rt, report, event)
        if event.get('decision'):
            rt['pending'].setdefault(rt['active'], []).append(
                {'reason': event['reason'], 'choices': ['core.Acknowledge']})


def _deliver(domain, rt, report, task):
    who = task['to']
    require(task['clock'] == _clock(rt, who), '投递时钟不符')
    if task['bridge'] is not None:
        bridge = rt['bridges'].get(task['bridge'])
        require(bridge and task['parent'] and all(task[k] == bridge[k] for k in
                ('to', 'emit', 'message', 'decision', 'choices')), '桥投递与通道不符')
        domain.signal(task['bridge'], bridge, receiving=True)
    visible = {'type': task['emit'], 'message': task['message'], 'at': task['at']}
    _event(rt, report, {**visible, 'target': who, 'parent': task['parent'], 'bridge': task['bridge']})
    inbox = rt['inbox'].setdefault(who, [])
    inbox.append(visible)
    del inbox[:-64]  # The immutable turn receipt retains the full history.
    if task['decision']:
        rt['pending'].setdefault(who, []).append({'reason': task['message'], 'choices': task['choices']})


def _interrupt(rt, report):
    waiting = rt['pending'].get(rt['active'])
    if waiting:
        report.update(interrupted=True, status='interrupted', reason=waiting[0]['reason'])
    return bool(waiting)


def _run(domain, rt, ticks):
    clock = _clock(rt)
    now = rt['times'].get(clock, 0)
    target = now + ticks
    require(target < 10**18, '局部时钟溢出')
    report = {'clock': clock, 'from': now, 'actual_until': now, 'requested_until': target,
              'interrupted': False, 'status': 'settled', 'events': [], 'switch': False}
    due = sorted({t['at'] for t in rt['queue'] if t['clock'] == clock and t['at'] <= target} | {target})
    for until in due:
        if until <= now:
            continue
        events = domain.settle(rt, rt['graph'], until=until)
        for event in events:
            if event.get('decision'):
                rt['pending'].setdefault(rt['active'], []).append(
                    {'reason': event['reason'], 'choices': ['core.Acknowledge']})
        until = rt['times'][clock]
        if rt.get('jobs'):
            events.extend(jobs.advance(rt, clock, until))
        for event in sorted(events, key=lambda e: e['at']):
            _event(rt, report, event)
        now = report['actual_until'] = until
        remaining = []
        delivered = len(report['events'])
        for task in rt['queue']:
            if task['clock'] == clock and task['at'] == now:
                _deliver(domain, rt, report, task)
            else:
                remaining.append(task)
        rt['queue'] = remaining
        _react(domain, rt, report, report['events'][delivered:])
        if _interrupt(rt, report) or report['interrupted']:
            break
    return report


def native(rt, minutes):
    require(layer(rt)['space'] == 'native', '请使用当前形态的 advance 接口')
    require(not rt['pending'].get(rt['active']), '请先回应待答项')
    domain = _bind(rt)
    report = _run(domain, rt, minutes)
    domain.check()
    return report


def _action(domain, rt, report, action):
    who = rt['active']
    facet = rt['facets'][who]
    spec = rt['actions'].get(action.type)
    require(spec and spec['facet'] == who and action.roles == {'actor': 'node:' + who}
            and not action.expected_generations, '动作未授权或身份不符')
    require(not spec.get('at') or spec['at'] == facet['position'], '动作前置地点不符')
    require(report['actual_until'] - report['from'] >= spec['duration'], '动作耗时不足')
    if guard := spec.get('guard'):
        domain.check(write=False)
        owners = {n: node['layer'] for n, node in rt['graph']['nodes'].items()}
        graph = kernel.selection(rt['graph'], owners, facet['layer'])
        values = kernel.derive(rt['programs'], rt['bindings'], graph)
        value = values.get(guard['node'], {}).get(guard['field'])
        require(type(value) is int and value <= guard['maximum'], '派生值不满足动作条件')
    if spec['move']:
        require(layer(rt)['space'] == 'graph' and set(action.params) == {'to'}, '移动参数无效')
        _, exits = evolution_view.location(rt['graph'], layer(rt), facet['position'])
        dest = action.params['to']
        require(isinstance(dest, str) and dest in exits, '没有可通行的路径')
        facet['position'] = dest
    else:
        require(not action.params, '动作不接受参数')
    if spec.get('emit'):
        parent = _event(rt, report, {'type': spec['emit'], 'source': who, 'at': report['actual_until'],
                                     'action': action.id})
        _react(domain, rt, report, [report['events'][-1]])
        for key, bridge in sorted(rt['bridges'].items()):
            if bridge['from'] == who and bridge['on'] == spec['emit']:
                domain.signal(key, bridge)
                due = rt['times'][_clock(rt, bridge['to'])] + bridge['delay']
                _enqueue(rt, bridge, due, parent, key)
    if spec.get('switch'):
        require(rt['facets'][spec['switch']]['actor'] == facet['actor'], '切换不得改变身份')
        rt['active'] = spec['switch']
        report['switch'] = True


def play(state, request):
    rt = state['evolution']
    check_state(state)
    domain = _bind(rt)
    advance = request.advance
    ticks = getattr(advance, 'ticks', 0)
    if ticks:
        require(advance.clock == _clock(rt) and advance.clock != rt['native'], '不能推进非活动钟或原生钟')
    actions = request.actions
    require(len({a.id for a in actions}) == len(actions), '动作 ID 重复')
    waiting = rt['pending'].get(rt['active'])
    if waiting:
        require(not ticks and len(actions) == 1 and actions[0].type in waiting[0]['choices'], '请先回应待答项')
        waiting.pop(0)
        if actions[0].type == 'core.Acknowledge':
            require(actions[0].roles == {'actor': 'node:' + rt['active']} and not actions[0].params
                    and not actions[0].expected_generations, '确认动作不合法')
            actions = []
    report = _run(domain, rt, ticks)
    applied = [a.model_dump(mode='json') for a in request.actions] if not actions else []
    if not report['interrupted']:
        job_types = rt.get('jobs', {}).get('actions', {})
        if any(a.type in job_types for a in actions):
            require(all(a.type in job_types for a in actions), '并发意图不可混入串行动作')
            applied = [a.model_dump(mode='json') for a in actions]
            for event in jobs.act(rt, report['clock'], report['actual_until'], applied):
                _event(rt, report, event)
        else:
            spent = 0
            for action in actions:
                spent += rt['actions'].get(action.type, {}).get('duration', 0)
                require(spent <= ticks, '累计动作耗时不足')
                _action(domain, rt, report, action)
                applied.append(action.model_dump(mode='json'))
                if report['switch']:
                    require(len(actions) == 1 and not ticks, '切换必须单独进行')
                if _interrupt(rt, report):
                    break
    domain.check()
    return {'input': request.input, 'narration': report.get('reason', request.model_dump(mode='json')['narration']),
            'minutes': 0, 'advance': advance.model_dump(mode='json'), 'actions': applied,
            'payments': [], 'changes': {}, 'evolution_report': report}
