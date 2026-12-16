"""One self-contained simulation snapshot per turn. No storage side effects."""

from copy import deepcopy
from datetime import time
from secrets import randbits
import re

from core import VERSION
from contracts import (for_registry, Decrease, Extension, ExtensionEdits, Increase, RegisteredExtension,
                       SetImportance, SetLife, SetValue)
from domains import lifecycle, property_lifecycle
import setting
import scenes
import timers
import creation
import casting as casting_engine
import opening
import portable
import worldgraph
import resource_runtime
import rewriting
import composition
import clothing
import generations
import type_modules
import narrative
import views
from type_system.capabilities import seed as seed_capabilities


WEEK = '一二三四五六日'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def character(profile, *, archetype='core.Entity', capabilities=()):
    return {'profile': profile, 'extensions': {}, 'archetype': archetype, 'capabilities': list(capabilities),
            **seed_capabilities(profile, capabilities)}


def initial(origin=None, story_id=setting.DEFAULT, *, template=None, answers=None, seed=None, control=None, casting=None):
    config = setting.story(story_id)
    origin = origin or config.default_start
    require(origin in config.starts, f'本故事没有起点：{origin}')
    plan = casting_engine.Casting.model_validate(casting) if casting is not None and casting != {} else None
    if plan and plan.packages:
        config = config.model_copy(update={'content': list(dict.fromkeys([*config.content, *plan.packages]))})
    catalog = setting.content(config)
    definitions = setting.type_definitions(config, catalog=catalog)
    portable.check_story(story_id, catalog, definitions)
    selected, waiting, mounts = {}, {}, []
    if plan:
        requested = plan
        if plan.openings:
            plan, mounts = portable.expand(plan, casting_engine.Entry)
        if seed is None:
            seed = randbits(53)
        config, selected, waiting = casting_engine.prepare(config, origin, catalog, definitions, plan, seed, control)
        if mounts:
            catalog['casting']['plan'] = requested.model_dump(exclude_defaults=True)
        if control is None:
            control = plan.control
    require(not (template and config.initial_control in selected), '创角卡和选角替换不能同时指定创角位')
    card, edits = creation.build(config, origin, template, {} if answers is None else answers, seed,
                                 definitions=definitions, catalog=catalog, cast_card=selected.get(config.initial_control))
    start = config.starts[origin]
    controlled = config.initial_control if control is None else control
    require(controlled in config.cast, f'未知人物：{controlled}')
    require(start.characters.keys() <= config.cast.keys(), '起点和故事的出场人物不一致')
    components = deepcopy(start.components)
    people = {}
    for instance, card_id in config.cast.items():
        base = card if instance == config.initial_control else selected.get(instance)
        if base is None:
            base = setting.cast_card(config, card_id, catalog=catalog)
        name, spec = setting.archetype(config, instance, base, definitions)
        person = character(setting.freeze_profile(base, story_id, origin), archetype=name, capabilities=spec.capabilities)
        if config.recognition and (mark := config.recognition.marks.get(base.id)):
            person['extensions']['visual_mark'] = dict(type='core.Text', label='辨认特征',
                                                      audience='observable', value=mark)
        initial_values = clothing.prepare_start(start.characters.get(instance, {}), person)
        require('profile' not in initial_values, '起点不能替换人物档案')
        invalid = initial_values.keys() - (person.keys() - {'profile', 'archetype', 'capabilities'})
        require(not invalid, f'{instance} 原型不支持起点字段：{sorted(invalid)}')
        setting.overlay(person, initial_values)
        if spec.components:
            owner = 'character:' + instance
            attached = deepcopy(spec.components)
            setting.overlay(attached, components.get(owner, {}))
            components[owner] = attached
        people[instance] = person
    if edits.get('components'):
        owner = 'character:' + config.initial_control
        setting.overlay(components.setdefault(owner, {}), edits['components'])
    state = {
        'schema_version': VERSION, 'story_id': story_id, 'world_id': config.world,
        'evolution': {},
        'tracking': lifecycle.Tracking().model_dump(),
        'timers': {},
        'controlled_id': controlled,
        'definitions': definitions, 'components': components,
        'view_widgets': {},
        'graph': start.graph.model_dump(),
        'rulesets': setting.load_rulesets(config.rulesets, catalog=catalog),
        'rewrites': setting.rewrite_library(config),
        'generations': {},
        'step': 0, 'origin': origin, 'characters': people, 'items': deepcopy(start.items), 'visitors': {},
        'world': {'day': start.day, 'clock': start.clock, 'elapsed_minutes': 0,
                  'weather': start.weather, 'weekday': start.weekday, 'occasion': start.occasion},
        'relationships': {key: {'impressions': [], 'promises': [], **deepcopy(relation)}
                          for key, relation in start.relationships.items()},
        'memory': {'long_term': start.long_term, 'recent': start.recent, 'next': start.next, 'accounts': start.accounts},
        'turn': {'input': '', 'narration': '', 'minutes': 0, 'payments': [], 'changes': {}},
    }
    clothing.prepare_items(state['items'])
    creation.apply(state, edits, player=config.initial_control)
    if catalog['packages']:
        resource_runtime.initialize(state, catalog, seed, setting.lore(config.world, catalog))
    type_modules.install_graph(state)
    scenes.seed(state, start, setting.world(config.world))
    if mounts:
        portable.assemble(state, mounts, waiting)
        resource_runtime.settle(state, [], [])
    base = setting.world(config.world)
    if 'resources' in state:
        import modeling
        state['resources']['modeling'] = modeling.policy(base, config, start)
    if base.domains or config.domains or base.bindings or config.bindings:
        from domains import evolution
        state['evolution'] = evolution.initialize(state, base, config)
    if plan and plan.initial:
        # Patches refer to the same defaulted values returned by inspect, even for optional fields.
        state = normalize(state)
        opening.apply(state, plan.initial)
        scenes.sync_location(state)
        state['generations'] = {}
        resource_runtime.settle(state, [], [])
    if state.get('resources'):
        casting_engine.interpolate(state)
    views.ViewRegistry(state, config=config)
    if 'resources' in state:
        import studio_views
        type_versions = {**definitions['stdlib'], **{k: v['version'] for k, v in definitions['modules'].items()}}
        studio_views.validate_catalog(state['resources']['catalog'], type_versions=type_versions)
    if waiting:
        state = normalize(state)
        casting_engine.defer(state, waiting)
    if 'resources' in state:
        import building_catalog
        building_catalog.initialize(state)
    return normalize(state)


def management_step(state, action, message, *, previous):
    generations.advance(state, dict(generations.identities(previous)))
    if previous.get('author', {}).get('avatars'):
        import author_actors
        author_actors.detach_missing(previous, state)
    type_modules.remove_orphans(state)
    timers.prune(state)
    state['step'] += 1
    state['turn'] = {'input': action, 'narration': message, 'minutes': 0, 'payments': [], 'changes': {}}
    if state.get('resources'):
        state['resources']['events'] = []
    return normalize(state)


def switch_control(previous, who):
    require(who in previous['characters'], f'未知人物：{who}')
    old = previous['controlled_id']
    require(who != old, '已经在控制该人物')
    state = deepcopy(previous)
    state['controlled_id'] = who
    if state['evolution']:
        from domains import evolution
        evolution.control(state['evolution'], who)
    scenes.sync_location(state)
    state['pending'] = [event for event in state['pending'] if not (
        event['task']['kind'] == 'pose' and event['task']['target'] == who)]
    return management_step(state, '[切换控制]', f'控制权：{old} → {who}', previous=previous)


def normalize(state):
    return worldgraph.WorldGraph(state)._facts


def _validated(state, *, local=False, writes=None):
    require(isinstance(state, dict), '快照必须是对象')
    require(state.get('schema_version') == VERSION, '不支持的快照版本')
    refs = {key: set(value) for key, value in state.items() if isinstance(value, dict)}
    rules = for_registry(state.get('definitions'))
    result = rules.snapshot.model_validate(state, context=refs).model_dump(mode='json')
    type_modules.validate(result)
    for owner, entries in lifecycle.extensions(result):
        conflicts = entries.keys() & rules.reserved_for(owner)
        require(not conflicts, f'{owner} 扩展不能使用本主体的核心字段名或保留字：{sorted(conflicts)}')
        for entry in entries.values():
            field = type_modules.extension_field(result['definitions'], entry)
            type_modules.validate_property(result, owner, field, entry['value'])
    people = result['characters']
    config = setting.pinned_story(result)
    if result['evolution']:
        from domains import evolution
        evolution.check_state(result)
    require(result['world_id'] == config.world and result['origin'] in config.starts, '世界或起点不匹配')
    narrative.validate(result)
    visitors = result['visitors']
    waiting = result.get('resources', {}).get('waiting', {})
    require(waiting.keys() <= config.cast.keys() and not waiting.keys() & people.keys(), '候场人物与本档不匹配')
    expected = (config.cast.keys() - waiting.keys()) | visitors.keys() | result.get('author', {}).get('avatars', {}).keys()
    require(not config.cast.keys() & visitors.keys() and
            (people.keys() <= expected if local else people.keys() == expected), '存档与出场人物不匹配')
    for instance, visit in visitors.items():
        pinned = result.get('resources', {}).get('visitor_cast', {}).get(instance)
        if pinned:
            require(pinned == {'world': visit['source_world'], 'story': visit['source_story'],
                               'instance': visit['source_instance'], 'card': visit['card']}, '访客选角来源无效')
        else:
            source = setting.story(visit['source_story'])
            require(source.world == visit['source_world'] and visit['source_instance'] in source.cast, '访客来源无效')
        require(people[instance]['profile']['id'] == visit['card'] and instance != 'external', '访客来源无效')
    location = result['world']['location']
    require(location is None or location.strip(), '地点不能为空')
    owned = set()
    for key, person in people.items():
        require(not (person.get('gaze') and person.get('gaze_scene')), '不能同时注视人物和场景')
        inventory = person.get('inventory', ())
        for item in inventory:
            require(item not in owned, f'{item} 被重复持有')
            owned.add(item)
        held = [v for v in person.get('hands', {}).values() if v is not None]
        require(len(held) == len(set(held)), '同一物品不能重复占用两只手')
        require(set(held) <= set(inventory), f'{key} 手中物品不在随身物品中')
        clothing.validate(result, person)
    for pair in result['relationships']:
        participants = pair.split('->')
        require(len(participants) == 2 and set(participants) <= people.keys(), f'关系目标无效：{pair}')
        require(all('social.Relations' in people[p]['capabilities'] for p in participants), f'关系端点缺少社交能力：{pair}')
    scenes.validate(result)
    composition.validate(result)
    generations.validate(result)
    if result['rewrites']['constraints']:
        import relation_constraints
        relation_constraints.validate(result)
    rewriting.validate(result)
    timers.validate(result)
    lifecycle.sync(result)
    property_lifecycle.sync(result, writes)
    if 'author' in result:
        import authoring
        authoring.validate(result)
    return result


def edit_extensions(entries, edits, definitions):
    for key, edit in edits.root.items():
        if edit is None:
            entries.pop(key, None)
        elif isinstance(edit, (Extension, RegisteredExtension)):
            require(key not in entries, f'{key} 已声明，更新请只提交 value 或增减量')
            entries[key] = edit.model_dump(mode='json')
        else:
            require(key in entries, f'{key} 不存在或已到期，需先声明')
            if isinstance(edit, SetImportance):
                require('property' not in entries[key], '注册属性的重要性由定义指定')
                entries[key]['importance'] = edit.importance
            elif isinstance(edit, SetLife):
                entries[key]['lifecycle'] = edit.lifecycle.model_dump() if edit.lifecycle else None
                entries[key]['remaining_minutes'] = None
            elif 'property' in entries[key]:
                entry = entries[key]
                field = type_modules.extension_field(definitions, entry)
                change = edit.value if isinstance(edit, SetValue) else edit.model_dump()
                entry['value'] = type_modules.edit_property(definitions, field, entry['value'], change)
            elif isinstance(edit, SetValue):
                entries[key]['value'] = edit.value
            else:
                patch(entries[key], {'value': edit}, definitions)


def patch(target, changes, definitions):
    for key, value in changes.items():
        if isinstance(value, ExtensionEdits):
            edit_extensions(target.setdefault(key, {}), value, definitions)
        elif isinstance(value, lifecycle.DetailEdits):
            value.apply(target.setdefault(key, {}))
        elif isinstance(value, lifecycle.EntityLife):
            target[key] = value.model_dump()
        elif isinstance(value, dict):
            if target.get(key) is None:
                target[key] = {}
            patch(target[key], value, definitions)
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
    start = time.fromisoformat(world['clock']) if world['clock'] is not None else None
    world.update(timers.world_time('tick', minutes=minutes, elapsed_minutes=world['elapsed_minutes'],
                                   day=world['day'], weekday=world.get('weekday'),
                                   clock=(start.hour, start.minute) if start else None))


def advance(previous, turn, *, count_turn=True, recorder=None):
    return worldgraph.WorldGraph._from_validated(previous).commit(turn, count_turn=count_turn, recorder=recorder)._facts
