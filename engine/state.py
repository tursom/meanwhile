"""One self-contained simulation snapshot per turn. No storage side effects."""

from copy import deepcopy
from datetime import time
import re

from contracts import RULES, Decrease, Extension, ExtensionEdits, Increase, SetLife, SetValue
import lifecycle
import setting
import scenes
import creation
import worldgraph
import rules_runtime


WEEK = '一二三四五六日'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def character(profile, pose=''):
    appearance = profile['appearance']
    return {
        'profile': profile, 'extensions': {},
        'cash': 0, 'pose': pose, 'expression': None, 'gaze': None,
        'outfit': {}, 'hands': {}, 'inventory': [],
        'body': {'height': appearance['height_cm'], 'weight': appearance['weight_kg'],
                 'satiety': None, 'stamina': {'current': None, 'capacity': 100}, 'hydration': None,
                 'sleepiness': None, 'hygiene': None, 'health': None,
                 'thermal_comfort': None, 'conditions': []},
        'mind': {'mood': None, 'stress': None, 'loneliness': None,
                 'social_anxiety': None, 'security': None, 'emotions': []},
        'knowledge': [], 'intentions': [], 'skills': [],
    }


def initial(origin=None, story_id=setting.DEFAULT, *, template=None, answers=None, seed=None, control=None):
    config = setting.story(story_id)
    origin = origin or config.default_start
    require(origin in config.starts, f'本故事没有起点：{origin}')
    card, edits = creation.build(config, origin, template, {} if answers is None else answers, seed)
    start = config.starts[origin]
    controlled = config.initial_control if control is None else control
    require(controlled in config.cast, f'未知人物：{controlled}')
    require(start.characters.keys() == config.cast.keys(), '起点和故事的出场人物不一致')
    people = {}
    for instance, card_id in config.cast.items():
        base = card if instance == config.initial_control else setting.local_card(config.world, card_id)
        person = character(setting.freeze_profile(base, story_id, origin))
        require('profile' not in start.characters[instance], '起点不能替换人物档案')
        setting.overlay(person, deepcopy(start.characters[instance]))
        people[instance] = person
    state = {
        'schema_version': RULES.version, 'story_id': story_id, 'world_id': config.world,
        'controlled_id': controlled,
        'graph': start.graph.model_dump(),
        'rulesets': setting.load_rulesets(config.rulesets),
        'step': 0, 'origin': origin, 'characters': people, 'items': deepcopy(start.items), 'visitors': {},
        'world': {'day': start.day, 'clock': start.clock, 'elapsed_minutes': 0,
                  'weather': start.weather, 'weekday': start.weekday, 'occasion': start.occasion},
        'relationships': {f'{config.lead}->{config.initial_control}': {
            'impressions': [], 'promises': [], **start.relationship}},
        'memory': {'long_term': start.long_term, 'recent': start.recent, 'next': start.next, 'accounts': start.accounts},
        'turn': {'input': '', 'narration': '', 'minutes': 0, 'payments': [], 'changes': {}},
    }
    creation.apply(state, edits)
    scenes.seed(state)
    return normalize(state)


def management_step(state, action, message):
    state['step'] += 1
    state['turn'] = {'input': action, 'narration': message, 'minutes': 0, 'payments': [], 'changes': {}}
    return normalize(state)


def switch_control(previous, who):
    require(who in previous['characters'], f'未知人物：{who}')
    old = previous['controlled_id']
    require(who != old, '已经在控制该人物')
    state = deepcopy(previous)
    state['controlled_id'] = who
    scenes.sync_location(state)
    state['pending'] = [event for event in state['pending'] if not (
        event['task']['kind'] == 'pose' and event['task']['target'] == who)]
    return management_step(state, '[切换控制]', f'控制权：{old} → {who}')


def normalize(state):
    return worldgraph.WorldGraph(state)._facts


def _validated(state, *, local=False):
    require(isinstance(state, dict), '快照必须是对象')
    require(state.get('schema_version') == RULES.version, '不支持的快照版本')
    refs = {key: set(value) for key, value in state.items() if isinstance(value, dict)}
    result = RULES.snapshot.model_validate(state, context=refs).model_dump(mode='json')
    for _, entries in [*extension_groups(result), *private_extension_groups(result)]:
        conflicts = entries.keys() & RULES.reserved
        require(not conflicts, f'扩展不能使用核心字段名：{sorted(conflicts)}')
    people = result['characters']
    config = setting.story(result['story_id'])
    require(result['world_id'] == config.world and result['origin'] in config.starts, '世界或起点不匹配')
    visitors = result['visitors']
    expected = config.cast.keys() | visitors.keys()
    require(not config.cast.keys() & visitors.keys() and
            (people.keys() <= expected if local else people.keys() == expected), '存档与出场人物不匹配')
    require(f'{config.lead}->{config.initial_control}' in result['relationships'], '缺少主要人物关系')
    for instance, visit in visitors.items():
        source = setting.story(visit['source_story'])
        require(source.world == visit['source_world'] and visit['source_instance'] in source.cast
                and people[instance]['profile']['id'] == visit['card'] and instance != 'external', '访客来源无效')
    require(result['world']['location'].strip(), '地点不能为空')
    owned = set()
    for key, person in people.items():
        require(not (person['gaze'] and person['gaze_scene']), '不能同时注视人物和场景')
        for item in person['inventory']:
            require(item not in owned, f'{item} 被重复持有')
            owned.add(item)
        held = [v for v in person['hands'].values() if v is not None]
        require(len(held) == len(set(held)), '同一物品不能重复占用两只手')
        require(set(held) <= set(person['inventory']), f'{key} 手中物品不在随身物品中')
    for pair in result['relationships']:
        participants = pair.split('->')
        require(len(participants) == 2 and set(participants) <= people.keys(), f'关系目标无效：{pair}')
    scenes.validate(result)
    lifecycle.sync(result)
    return result


def extension_groups(state):
    yield '世界', state['world']['extensions']
    for group in ('characters', 'relationships', 'items', 'scenes'):
        for key, entity in state[group].items():
            yield entity.get('name', key), entity['extensions']


def private_extension_groups(state):
    """私密分区只参与校验与结算，不进状态栏和 panel。"""
    for person in state['characters'].values():
        if person.get('intimacy'):
            yield '私密', person['intimacy']['extensions']


def expire_extensions(state, minutes):
    for _, entries in [*extension_groups(state), *private_extension_groups(state)]:
        for key, entry in list(entries.items()):
            remaining = entry['remaining_minutes']
            if remaining is not None:
                if remaining <= minutes:
                    del entries[key]
                else:
                    entry['remaining_minutes'] -= minutes


def edit_extensions(entries, edits):
    for key, edit in edits.root.items():
        if edit is None:
            entries.pop(key, None)
        elif isinstance(edit, Extension):
            require(key not in entries, f'{key} 已声明，更新请只提交 value 或增减量')
            entries[key] = edit.model_dump(mode='json')
        else:
            require(key in entries, f'{key} 不存在或已到期，需先声明')
            if isinstance(edit, SetValue):
                entries[key]['value'] = edit.value
            elif isinstance(edit, SetLife):
                entries[key]['lifecycle'] = edit.lifecycle.model_dump() if edit.lifecycle else None
                entries[key]['remaining_minutes'] = None
            else:
                patch(entries[key], {'value': edit})


def patch(target, changes):
    for key, value in changes.items():
        if isinstance(value, ExtensionEdits):
            edit_extensions(target.setdefault(key, {}), value)
        elif isinstance(value, lifecycle.DetailEdits):
            value.apply(target.setdefault(key, {}))
        elif isinstance(value, lifecycle.EntityLife):
            target[key] = value.model_dump()
        elif isinstance(value, dict):
            if target.get(key) is None:
                target[key] = {}
            patch(target[key], value)
        elif isinstance(value, (Increase, Decrease)):
            require(type(target.get(key)) is int, f'{key} 未初始化，不能增减')
            target[key] += value.increase if isinstance(value, Increase) else -value.decrease
        else:
            target[key] = value


def tick(world, minutes, clock):
    require(type(minutes) is int and minutes >= 0, 'minutes 应为非负整数')
    if clock is not None:
        require(world['clock'] is None and isinstance(clock, str) and re.fullmatch(r'\d\d:\d\d', clock),
                'start_clock 只用于首次确定步前时刻 HH:MM')
        world['clock'] = clock
    if world['clock'] is not None:
        start = time.fromisoformat(world['clock'])
        days, rest = divmod(start.hour * 60 + start.minute + minutes, 1440)
        world['clock'] = f'{rest // 60:02}:{rest % 60:02}'
    else:
        days = (world['elapsed_minutes'] % 1440 + minutes) // 1440
    world['elapsed_minutes'] += minutes
    world['day'] += days
    if days:
        world['occasion'] = None
        if world['weekday']:
            world['weekday'] = WEEK[(WEEK.index(world['weekday']) + days) % 7]


def advance(previous, turn, *, count_turn=True):
    return worldgraph.WorldGraph._from_validated(previous).commit(turn, count_turn=count_turn)._facts


def _advance(graph, turn, *, local=False, count_turn=True):
    previous = graph._facts
    request = RULES.turn.model_validate(turn)
    require('simulation' not in request.model_fields_set, '模拟变更须通过时间线提交或预演')
    state = deepcopy(previous)
    state['step'] += 1
    state['tracking']['turn'] += int(count_turn)
    state['turn'] = {'payments': [], 'changes': {}, 'routes': {}, 'schedule': [],
                     **request.model_dump(mode='json', exclude_unset=True)}
    changes = request.changes
    world = state['world']
    effects = rules_runtime.settle(state, request.minutes, changes.get('characters', {}))
    worldgraph.settle(graph, state, request.minutes)
    tick(world, request.minutes, request.start_clock)
    scenes.settle(state)
    expire_extensions(state, request.minutes)
    scene = changes.get('world', {})
    if 'weekday' in scene:
        require(world['weekday'] is None and scene['weekday'] in list(WEEK), '星期仅可初始化一次')
    people = state['characters']
    require(changes.get('characters', {}).keys() <= people.keys(), '人物未登记')
    for person in people.values():
        private = person.get('intimacy')
        if private and private['willingness'] == 'willing':
            private['willingness'] = None
    patch(state, changes)
    scenes.finish(previous, state, changes)
    request.graph._apply(state['graph'])
    for payment in state['turn']['payments']:
        payer, receiver, amount = payment['from'], payment['to'], payment['amount']
        parties = [*people, 'external']
        require(payer in parties and receiver in parties and payer != receiver, '收支双方无效')
        require(payment['reason'].strip(), '需要收支事由')
        if payer in people:
            people[payer]['cash'] -= amount
            require(people[payer]['cash'] >= 0, '余额不足')
        if receiver in people:
            people[receiver]['cash'] += amount
    state = _validated(state, local=local)
    lifecycle.update(previous, state, request)
    if state['tracking']['stamps']:
        # Don't allow a sweep to hide invalid edits, even on expiring objects.
        worldgraph.WorldGraph._from_validated(state)
    report = lifecycle.collect(state)
    return (_validated(state, local=local) if report['removed'] else state), report, effects
