"""Local, reversible cast changes. The source timeline is read only."""

from copy import deepcopy
import re

import composition
import setting
import scenes
from state import character, management_step, require
from type_system.values import reference_target


def arrive(previous, source, node, args):
    state = deepcopy(previous)
    home = setting.pinned_story(source)
    source_player, target_player = source['controlled_id'], state['controlled_id']
    who, alias = args.who, args.alias
    require(who in home.cast and who in source['characters'] and who != source_player,
            '只能邀请来源节点已出场且未由玩家控制的原生实体')
    require(not composition.parts(source, 'character:' + who), '暂不支持携带组合部件跨档来访')
    require(re.fullmatch(r'[a-z][a-z0-9_-]{0,47}', alias) and alias != 'external', '访客 ID 无效')
    require(alias not in state['characters'] and alias not in setting.pinned_story(state).cast, '实例 ID 已被占用')
    require(args.mode == 'travel' or not (args.item or args.memories or args.relationship),
            '携带记忆、关系或物品需选择 travel')
    person = source['characters'][who]
    card = deepcopy(person['profile'])
    if 'by_origin' in card:
        card['by_origin'] = {}
    # Rebuild native defaults; source observation links and private state stay local.
    guest = character(card, archetype=person['archetype'], capabilities=person['capabilities'].copy())
    if 'spatial' in guest:
        scene = scenes.where(state, target_player)
        require(scene in state['scenes'], '目标受控实体没有有效位置，无法安置有空间能力的访客')
        guest['spatial'] = {'scene': scene}
    if 'pose' in guest:
        guest['pose'] = '刚抵达，等待互动。'
    if args.mode == 'travel':
        for key in ('body', 'outfit', 'skills'):
            if key in guest and key in person:
                guest[key] = deepcopy(person[key])
    memories = []
    if args.memories:
        if 'knowledge' in guest and 'knowledge' in person:
            guest['knowledge'] = deepcopy(person['knowledge'])
        origin = setting.origin_key(source['story_id'], source['origin'])
        past = (person['profile'].get('by_origin') or {}).get(origin, [])
        memories = [*past, source['memory']['long_term'], source['memory']['recent']]
    if args.relationship:
        require(source['characters'][source_player]['profile']['id'] == state['characters'][target_player]['profile']['id'],
                '两边当前控制的实体模板不同')
        relation = source['relationships'].get(f'{who}->{source_player}')
        require(relation, '来源档没有此实体对玩家的关系')
        # Extension references can point outside the selected cast or inventory.
        state['relationships'][f'{alias}->{target_player}'] = deepcopy({**relation, 'extensions': {}})
    for key in args.item:
        require('inventory' in guest and key in person.get('inventory', ()), f'{key} 不属于来源实体')
        imported = f'{alias}__{key}'
        require(imported not in state['items'], '物品 ID 冲突')
        item = deepcopy(source['items'][key])
        item['extensions'] = {k: e for k, e in item['extensions'].items()
                              if 'property' not in e and e.get('audience') in ('public', 'observable')
                              and reference_target(source['definitions'], e['type']) is None}
        state['items'][imported] = item
        guest['inventory'].append(imported)
    state['characters'][alias] = guest
    # Even a default cast may come from an uninstalled combination or a different version.
    if 'resources' in state:
        state['resources'].setdefault('visitor_cast', {})[alias] = {
            'world': home.world, 'story': source['story_id'], 'instance': who, 'card': card['id']}
    state['visitors'][alias] = {
        'card': card['id'], 'mode': args.mode, 'source_slot': args.source, 'source_node': node,
        'source_story': source['story_id'], 'source_world': home.world, 'source_instance': who,
        'source_origin': source['origin'], 'memories': list(filter(None, memories)),
        'keep_memories': args.memories, 'keep_relationship': args.relationship,
        'brought_items': guest.get('inventory', []).copy(),
    }
    return management_step(state, '[出场管理]', f"{card['identity']['name']}（{alias}）到访。", previous=previous)


def depart(previous, alias):
    state = deepcopy(previous)
    require(alias in state['visitors'], '该实例不是访客')
    require(alias != state['controlled_id'], '请先切换控制，再让该访客离场')
    require(not composition.parts(state, 'character:' + alias), '请先迁出或删除访客的组合部件')
    del state['visitors'][alias]
    state.get('resources', {}).get('visitor_cast', {}).pop(alias, None)
    guest = state['characters'].pop(alias)
    leaving = set(guest.get('inventory', ()))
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
        if person.get('gaze') == alias:
            person['gaze'] = None
        if alias in person.get('observation_sources', ()):
            person['observation_sources'].remove(alias)
    state['relationships'] = {key: rel for key, rel in state['relationships'].items()
                              if alias not in key.split('->')}
    return management_step(state, '[出场管理]', f'访客 {alias} 离场。', previous=previous)
