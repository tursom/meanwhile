"""Spatial rules. A map is seeded once, then belongs to the timeline snapshot."""

import re

import yaml

import setting
from type_modules import extension_field
from profiles import CardLoader
from worldgraph import WorldGraph


def check(ok, message):
    if not ok:
        raise ValueError(message)


def seed(state):
    config = setting.story(state['story_id'])
    start = config.starts[state['origin']]
    path = setting.WORLDS / config.world / 'scenes.yaml'
    try:
        data = yaml.load(path.read_text(encoding='utf-8'), Loader=CardLoader) if path.exists() else {}
    except yaml.YAMLError as exc:
        raise ValueError(f'{path}: {exc}') from exc
    rooms, edges = data.get('scenes', {}), data.get('passages', {})
    position = start.scene
    check(position in rooms, f'未知初始场景：{position}')
    for room in rooms.values():
        room['last_updated'] = state['world']['elapsed_minutes']
    state.update(scenes=rooms, passages=edges, pending=[])
    for person in state['characters'].values():
        person.setdefault('spatial', {}).setdefault('scene', position)
    sync_location(state)
    holders = owners(state)
    for key, item in state['items'].items():
        if key not in holders:
            item.setdefault('location', {'relation': 'at', 'scene': position})


def where(state, who):
    check(who in state['characters'], f'未知人物：{who}')
    return state['characters'][who]['spatial']['scene']


def sync_location(state):
    here = where(state, state['controlled_id'])
    check(here in state['scenes'], f'未知场景：{here}')
    state['world']['location'] = state['scenes'][here]['name']


def owners(state):
    return {item: who for who, person in state['characters'].items() for item in person['inventory']}


def graph(state):
    rooms = state['scenes']
    links = {key: {} for key in rooms}
    for key, edge in state['passages'].items():
        a, b = edge.get('a'), edge.get('b')
        check(a in rooms and b in rooms and a != b, f'通道端点无效：{key}')
        check(b not in links[a], f'重复通道：{a} 与 {b}')
        check('door' in edge, f'通道缺少门状态：{key}')
        links[a][b] = links[b][a] = key
    return links


def item_rooms(state, holders=None):
    """Resolve nested containers to the room of the outer item or its carrier."""
    if holders is None:
        holders = owners(state)
    result = {}
    for item in state['items']:
        path = set()
        key = item
        while key not in result:
            check(key in state['items'] and key not in path, f'物品引用不存在或循环嵌套：{key}')
            path.add(key)
            loc = state['items'][key].get('location')
            if key in holders:
                check(not loc, f'{key} 同时在背包和场景中')
                result[key] = where(state, holders[key])
                break
            check(loc and bool(loc.get('scene')) != bool(loc.get('target')), f'{key} 必须有唯一位置')
            if loc.get('scene'):
                room = loc['scene']
                check(room in state['scenes'], f'{key} 所在场景不存在')
                if loc.get('anchor') is not None:
                    check(loc['anchor'] in (state['scenes'][room].get('facilities') or {}), f'{key} 设施不存在')
                else:
                    check(loc.get('relation') == 'at', f'{key} 缺少定位目标')
                result[key] = room
                break
            check(loc.get('anchor') is None and loc.get('relation') != 'at', f'{key} 容器位置无效')
            key = loc['target']
        for part in path:
            result[part] = result[key]
    return result


def validate(state):
    rooms = state['scenes']
    graph(state)
    for key in (*rooms, *state['passages']):
        check(re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', key), f'无效场景或通道 ID：{key}')
    for key, room in rooms.items():
        check(room['name'].strip(), '场景名称不能为空')
        check(room['last_updated'] <= state['world']['elapsed_minutes'], '场景时间超前')
        seen = {key}
        parent = room['parent']
        while parent is not None:
            check(parent not in seen, f'场景层级循环：{key}')
            seen.add(parent)
            parent = rooms[parent]['parent']
    for who, person in state['characters'].items():
        here = where(state, who)
        for field in ('anchor', 'covered_by'):
            value = person['spatial'][field]
            check(value is None or value in (rooms[here]['facilities'] or {}), f'{who} 的 {field} 不在当前场景')
        check(not person['gaze'] or here == where(state, person['gaze']), '不能隔着房间直视人物')
    player = state['controlled_id']
    check(state['world']['location'] == rooms[where(state, player)]['name'], '玩家位置与场景不一致')
    item_rooms(state)


def move(previous, state, routes, changes):
    links = graph(state)
    for key, old in previous['passages'].items():
        edge = state['passages'][key]
        check((old['a'], old['b']) == (edge['a'], edge['b']), '已有通道不能改接')
        check(not (old['door'] == 'locked' and edge['door'] == 'open'), '锁门需先解锁至 closed')
    for who, route in routes.items():
        here = where(state, who)
        check(route, '移动路线不能为空')
        for dest in route:
            key = links[here].get(dest)
            check(key and state['passages'][key]['door'] == 'open', f'{here} 到 {dest} 没有打开的通道')
            here = dest
        person = state['characters'][who]
        edits = changes.get('characters', {}).get(who, {})
        person['spatial'] = {'scene': here, **edits.get('spatial', {})}
        for field in ('posture', 'gaze_scene'):
            if field not in edits:
                person[field] = None
        if 'pose' not in edits:
            person['pose'] = '刚刚抵达。'
    for who, person in state['characters'].items():
        if person['gaze'] and 'gaze' not in changes.get('characters', {}).get(who, {}):
            if where(state, who) != where(state, person['gaze']):
                person['gaze'] = None
    sync_location(state)


def relocate_items(previous, state, changes):
    # Movement precedes handoff. A carried container moves all its contents.
    before, after = owners(previous), owners(state)
    carried = {**previous, 'characters': state['characters']}
    original = item_rooms(carried, before)
    for key, item in state['items'].items():
        edit = changes.get('items', {}).get(key, {})
        if 'location' in edit:
            item['location'] = edit['location']
        elif key in after:
            item['location'] = None
        elif key in before:
            item['location'] = {'scene': original[key], 'relation': 'at'}
        elif key not in original:
            player = state['controlled_id']
            item['location'] = {'scene': where(state, player), 'relation': 'at'}
    final = item_rooms(state, after)
    for key, room in original.items():
        check(room == final[key], f'{key} 不能跨场景取放，请先随身携带再移动')


def schedule(state, tasks):
    now = state['world']['elapsed_minutes']
    for task in tasks:
        room, kind, target = task['scene'], task['kind'], task.get('target')
        check(room in state['scenes'] and task['value'].strip(), '定时任务缺少有效场景或结果')
        if kind == 'facility':
            check(target in (state['scenes'][room].get('facilities') or {}), '设施不在任务场景')
        elif kind == 'pose':
            check(target != state['controlled_id'], '不得自动替玩家行动')
            check(where(state, target) == room, '人物不在任务场景')
        elif kind == 'temperature':
            check(item_rooms(state).get(target) == room, '物品不在任务场景')
            check(re.fullmatch(r'-?[0-9]{1,4}', task['value']), '温度须填整数文本')
        else:
            check(target is None, '灯光任务无需指定目标')
        state['pending'].append({'due': now + task['after'], 'task': task})
    state['pending'].sort(key=lambda entry: entry['due'])


def settle(state):
    """Jump directly to due events, including off-screen scenes, before this turn's edits."""
    now = state['world']['elapsed_minutes']
    pending = []
    for event in state['pending']:
        if event['due'] > now:
            pending.append(event)
            continue
        task = event['task']
        key, kind, target, value = (task[k] for k in ('scene', 'kind', 'target', 'value'))
        room = state['scenes'][key]
        if kind == 'facility':
            if target in (room['facilities'] or {}):
                room['facilities'][target] = value
        elif kind == 'lighting':
            room['environment'] = {**(room['environment'] or {}), 'lighting': value}
        elif kind == 'pose':
            if target != state['controlled_id'] and target in state['characters'] and where(state, target) == key:
                state['characters'][target]['pose'] = value
        elif kind == 'temperature' and item_rooms(state).get(target) == key:
            state['items'][target]['temperature'] = int(value)
        room['last_updated'] = event['due']
    state['pending'] = pending


def finish(previous, state, changes):
    turn = state['turn']
    now = state['world']['elapsed_minutes']
    touched = {where(state, who) for who in state['characters']}
    for key in changes.get('scenes', {}):
        check(state['scenes'][key].get('name', '').strip(), '新场景需要名称')
        touched.add(key)
    move(previous, state, turn['routes'], changes)
    relocate_items(previous, state, changes)
    for route in turn['routes'].values():
        touched.update(route)
    for key in changes.get('passages', {}):
        edge = state['passages'][key]
        touched.update((edge['a'], edge['b']))
    for room in touched:
        state['scenes'][room]['last_updated'] = now
    # A pending activity belongs to the original room, not a later return to it.
    positions = item_rooms(state)
    def still_here(task):
        target = task['target']
        if task['kind'] == 'pose':
            return where(state, target) == task['scene']
        if task['kind'] == 'temperature':
            return positions.get(target) == task['scene']
        return True
    state['pending'] = [e for e in state['pending'] if still_here(e['task'])]
    schedule(state, turn['schedule'])


def signals(state, here, world, sense):
    projection = 'sound' if sense == 'noise' else 'smell'
    costs = world.distances(projection, 'scene:' + here, 8)
    result = []
    for cost, key in sorted((cost, ref.removeprefix('scene:')) for ref, cost in costs.items()):
        env = state['scenes'][key]['environment'] or {}
        if key != here and env.get(sense) and cost <= (env.get(sense + '_range') or 0):
            result.append(env[sense])
    return result


def view(state, who, world=None):
    world = world or WorldGraph._from_validated(state)
    here = where(state, who)
    room = state['scenes'][here]
    links = graph(state)
    occupants = {key: person['pose'] for key, person in state['characters'].items()
                 if where(state, key) == here}
    positions = {key: state['characters'][key]['spatial'] for key in occupants}
    objects = {}
    for key, item in state['items'].items():
        loc = item['location']
        if loc and loc['scene'] == here and loc['relation'] not in ('inside', 'under'):
            objects[key] = item['name']
    return {
        'observer': who, 'scene': here, 'name': room['name'], 'environment': room['environment'],
        'facilities': room['facilities'], 'people': occupants, 'items': objects, 'details': room['details'].copy(),
        'positions': positions, 'locals': room['locals'], 'menu': room['menu'],
        'exits': {dest: {'passage': key, 'door': state['passages'][key]['door']}
                  for dest, key in links[here].items()},
        'heard': signals(state, here, world, 'noise'), 'smelled': signals(state, here, world, 'smell'),
        'signals': world.perceive(who, here),
        'extensions': {key: e['value'] for key, e in room['extensions'].items()
                       if extension_field(state['definitions'], e)['audience'] in ('public', 'observable')},
    }
