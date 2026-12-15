"""One self-contained simulation snapshot per turn. No storage side effects."""

from copy import deepcopy
from datetime import time
from secrets import randbits
import re

from core import VERSION
from contracts import (for_registry, Decrease, Extension, ExtensionEdits, Increase, RegisteredExtension,
                       SetImportance, SetLife, SetValue)
import lifecycle
import property_lifecycle
import setting
import stdlib
import scenes
import timers
import creation
import casting as casting_engine
import opening
import portable
import worldgraph
import rules_runtime
import resource_runtime
import rewriting
import composition
import generations
import type_modules
import narrative
import views
from type_system.registry import TypeRegistry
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
        initial_values = start.characters.get(instance, {})
        require('profile' not in initial_values, '起点不能替换人物档案')
        invalid = initial_values.keys() - (person.keys() - {'profile', 'archetype', 'capabilities'})
        require(not invalid, f'{instance} 原型不支持起点字段：{sorted(invalid)}')
        setting.overlay(person, deepcopy(initial_values))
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
    creation.apply(state, edits, player=config.initial_control)
    if catalog['packages']:
        resource_runtime.initialize(state, catalog, seed, setting.lore(config.world, catalog))
    type_modules.install_graph(state)
    scenes.seed(state, start, setting.world(config.world))
    if mounts:
        portable.assemble(state, mounts, waiting)
        resource_runtime.settle(state, [], [])
    base = setting.world(config.world)
    if base.domains or config.domains or base.bindings or config.bindings:
        import evolution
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
        import evolution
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
        import evolution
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
    request = for_registry(previous['definitions']).turn.model_validate(turn)
    require('simulation' not in request.model_fields_set, '模拟变更须通过时间线提交或预演')
    state = deepcopy(previous)
    state['step'] += 1
    if 'advance' in request.model_fields_set:
        import evolution
        require(bool(state['evolution']), '本世界未配置独立演化域')
        state['turn'] = evolution.play(state, request)
        if 'resources' in state:
            state['resources']['events'] = []
        narrative.settle(state, views.blocks_for_turn(state, request))
        return _validated(state), {}, []
    domain_report = None
    if state['evolution']:
        import evolution
        from simulation import InterruptedDraft
        domain_report = evolution.native(state['evolution'], request.minutes)
        if domain_report['interrupted'] and not isinstance(turn, InterruptedDraft):
            draft = {'input': request.input, 'minutes': domain_report['actual_until'] - domain_report['from'],
                     'narration': domain_report['reason']}
            if request.start_clock is not None:
                draft['start_clock'] = request.start_clock
            request = for_registry(previous['definitions']).turn.model_validate(draft)
    state['tracking']['turn'] += int(count_turn)
    state['turn'] = {'payments': [], 'changes': {}, 'routes': {}, 'schedule': [],
                     **request.model_dump(mode='json', exclude_unset=True)}
    if domain_report is not None:
        state['turn']['evolution_report'] = domain_report
    changes = request.changes
    for who, edit in changes.get('characters', {}).items():
        require(who in state['characters'], '人物未登记')
        invalid = edit.keys() - state['characters'][who].keys()
        require(not invalid, f'{who} 未挂载对应能力：{sorted(invalid)}')
    world = state['world']
    property_lifecycle.expire(state, lifecycle.Clock(state['tracking']['turn'], world['elapsed_minutes'] + request.minutes))
    effects = rules_runtime.settle(state, request.minutes, changes.get('characters', {}))
    computed = worldgraph.settle(graph, state, request.minutes)
    for effect in effects:
        owner, field = effect['actor'], effect['field']
        if owner.startswith(('node:', 'edge:')):
            kind, key = owner.split(':')
            require((owner, field) not in computed and key not in getattr(request.graph, kind + 's')
                    and field not in request.graph.property_edits.get(owner, {}),
                    f'{owner}.{field} 已由规则包结算，不能重复修改')
    tick(world, request.minutes, request.start_clock)
    plan = rewriting.Plan(state, request, computed, effects)
    require(plan.balance == rewriting.protected(previous), '规则和期限不能改写受管存量')
    timed = timers.settle(state, request, computed, effects, run_action=plan.run_action)
    computed.update(timed)
    computed.update(plan.finish(timed))
    identities = dict(generations.identities(state))
    baseline = deepcopy(state) if request.actions else previous
    scene = changes.get('world', {})
    if 'weekday' in scene:
        require(world['weekday'] is None and scene['weekday'] in list(WEEK), '星期仅可初始化一次')
    people = state['characters']
    if request.definitions:
        TypeRegistry(state['definitions']).declare(request.definitions)
        type_modules.install_graph(state)
    patch(state, changes, state['definitions'])
    scenes.finish(baseline, state, changes)
    for who, person in people.items():
        edit = changes.get('characters', {}).get(who, {})
        if 'pose' in person and 'pose_brief' not in edit and ('pose' in edit or person['pose'] != previous['characters'][who]['pose']):
            person['pose_brief'] = None
    request.graph._apply(state['graph'], state['definitions'])
    type_modules.remove_orphans(state)
    type_modules.apply_components(state, request.components, effects)
    standard_clock = stdlib.settle_time(state, request.minutes, effects)
    computed.update(standard_clock)
    resource_runtime.settle(state, state['turn'].get('invoke', []), effects, timed=standard_clock)
    computed.update(stdlib.settle_time(state, 0))
    composition.finish(previous, state, request)
    if state['rewrites']['constraints']:
        import relation_constraints
        relation_constraints.finish(previous, state, request, plan=plan)
    generations.advance(state, identities)
    timers.finish(previous, state, request.timers)
    for key, widget in request.view_widgets.items():
        require(key not in state['view_widgets'], f'临场视图不能重复定义：{key}')
        state['view_widgets'][key] = widget.model_dump(exclude_defaults=True)
    if state['rewrites']['projections']:
        import action_projection
        old_events = set(state['graph']['events'])
        action_projection.project(state)
        for key in state['graph']['events'].keys() - old_events:
            ref = 'event:' + key
            state['generations'][ref] = state['generations'].get(ref, 0) + 1
    if 'author' in state:
        import authoring
        computed.update(authoring.settle(previous, state, request.status_values))
    else:
        require(not request.status_values, '本线没有可编辑的创世状态')
    plan.guard()
    narrative.settle(state, views.blocks_for_turn(state, request))
    if state.get('resources', {}).get('waiting') or 'arrivals' in state['turn']:
        casting_engine.arrive(state, state['turn'].get('arrivals', []))
    writes = {}
    for owner, field in computed:
        writes.setdefault(owner, set()).add(field)
    for effect in effects:
        writes.setdefault(effect['actor'], set()).add(effect['field'])
    state = _validated(state, local=local, writes=writes)
    lifecycle.update(previous, state, request)
    if state['tracking']['stamps']:
        # Don't allow a sweep to hide invalid edits, even on expiring objects.
        worldgraph.WorldGraph._from_validated(state)
    report = lifecycle.collect(state, previous=previous, request=request, plan=plan)
    require(plan.balance == rewriting.protected(state), '回收不能丢失受管存量')
    return (_validated(state, local=local) if report['removed'] else state), report, effects
