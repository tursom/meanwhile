"""Local, reversible cast changes. The source timeline is read only."""

from copy import deepcopy
import re

import setting
import scenes
from state import character, management_step, require


def arrive(previous, source, node, args):
    state = deepcopy(previous)
    home = setting.story(source['story_id'])
    source_player, target_player = source['controlled_id'], state['controlled_id']
    who, alias = args.who, args.alias
    require(who in home.cast and who != source_player, '只能邀请来源节点未由玩家控制的原生人物')
    require(re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', alias) and alias != 'external', '访客 ID 无效')
    require(alias not in state['characters'], '实例 ID 已被占用')
    require(args.mode == 'travel' or not (args.item or args.memories or args.relationship),
            '携带记忆、关系或物品需选择 travel')
    person = source['characters'][who]
    card = deepcopy(person['profile'])
    card['by_origin'] = {}
    guest = character(card, '刚抵达，等待互动。')
    guest['spatial'] = {'scene': scenes.where(state, target_player)}
    if args.mode == 'travel':
        for key in ('body', 'outfit', 'skills'):
            guest[key] = deepcopy(person[key])
    memories = []
    if args.memories:
        guest['knowledge'] = list(person['knowledge'])
        profile = next(p for p in setting.profiles(source) if p['instance_id'] == who)
        memories = [*profile['origin_memories'], source['memory']['long_term'], source['memory']['recent']]
    if args.relationship:
        require(source['characters'][source_player]['profile']['id'] == state['characters'][target_player]['profile']['id'],
                '两边当前控制的人物模板不同')
        relation = source['relationships'].get(f'{who}->{source_player}')
        require(relation, '来源档没有此人物对玩家的关系')
        # Extension references can point outside the selected cast or inventory.
        state['relationships'][f'{alias}->{target_player}'] = {**relation, 'extensions': {}}
    for key in args.item:
        require(key in person['inventory'], f'{key} 不属于来源人物')
        imported = f'{alias}__{key}'
        require(imported not in state['items'], '物品 ID 冲突')
        item = deepcopy(source['items'][key])
        item['extensions'] = {k: e for k, e in item['extensions'].items()
                              if 'property' not in e and e['type'] not in ('core.CharacterRef', 'core.ItemRef')}
        state['items'][imported] = item
        guest['inventory'].append(imported)
    state['characters'][alias] = guest
    state['visitors'][alias] = {
        'card': card['id'], 'mode': args.mode, 'source_slot': args.source, 'source_node': node,
        'source_story': source['story_id'], 'source_world': home.world, 'source_instance': who,
        'source_origin': source['origin'], 'memories': list(filter(None, memories)),
        'keep_memories': args.memories, 'keep_relationship': args.relationship,
        'brought_items': guest['inventory'].copy(),
    }
    return management_step(state, '[出场管理]', f"{card['identity']['name']}（{alias}）到访。")


def depart(previous, alias):
    state = deepcopy(previous)
    require(alias in state['visitors'], '该实例不是访客')
    require(alias != state['controlled_id'], '请先切换控制，再让该访客离场')
    del state['visitors'][alias]
    guest = state['characters'].pop(alias)
    leaving = set(guest['inventory'])
    while True:
        nested = {key for key, item in state['items'].items()
                  if (item['location'] or {}).get('target') in leaving} - leaving
        if not nested:
            break
        leaving.update(nested)
    for key in leaving:
        del state['items'][key]
    state['pending'] = [e for e in state['pending'] if not (
        (e['task']['kind'] == 'pose' and e['task']['target'] == alias) or
        (e['task']['kind'] == 'temperature' and e['task']['target'] in leaving))]
    for person in state['characters'].values():
        if person['gaze'] == alias:
            person['gaze'] = None
    state['relationships'] = {key: rel for key, rel in state['relationships'].items()
                              if alias not in key.split('->')}
    return management_step(state, '[出场管理]', f'访客 {alias} 离场。')
