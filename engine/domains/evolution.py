"""Branch-local clocks and facets. Callers own the transaction and the working copy."""
from copy import deepcopy
from typing import Literal

from pydantic import Field, JsonValue

from contracts import Nonblank, Strict
from domains.lifecycle import Key
from domains import evolution_jobs as jobs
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
        clock = _clock(rt, task['to'])
        require(task['at'] > rt['times'][clock], '任务必须在未来')
        rt['queue'].append({k: task[k] for k in ('emit', 'to', 'message', 'decision', 'choices', 'at')} |
                           {'clock': clock, 'parent': None, 'bridge': None})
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


def native(rt, minutes):
    from meanwhile_native import facets_native
    return facets_native(rt, minutes)


def play(state, request):
    from meanwhile_native import facets_play
    return facets_play(state, request)
