"""Link package resources to the existing typed world. No package code is imported."""
import json
from copy import deepcopy
from secrets import randbits
from typing import Annotated, Literal

from pydantic import Field, JsonValue, model_validator

from domains import rulebook, rules as story_rules
from type_system.registry import Alias, Archetype, Package, Qualified, Strict
from type_system.values import capabilities, resolve_value, validate_value


Number = Annotated[int, Field(ge=-rulebook.LIMIT, le=rulebook.LIMIT)]


class System(Strict):
    capability: Qualified | None = None
    archetype: Qualified | None = None
    components: dict[Qualified, dict[Alias, JsonValue]] = Field(default_factory=dict, max_length=32)
    fields: dict[Alias, str] = Field(default_factory=dict, max_length=64)
    defaults: dict[Alias, Number] = Field(default_factory=dict, max_length=64)


class Condition(Strict):
    field: Alias
    op: Literal['lt', 'le', 'eq', 'ne', 'ge', 'gt', 'crosses_below', 'crosses_above']
    value: Number | Alias


class Write(Strict):
    field: Alias
    op: Literal['set', 'add']
    value: Number | Alias


class Emit(Strict):
    emit: Qualified


class Check(Strict):
    sides: int = Field(ge=2, le=1_000_000)
    target: Number | Alias
    success: Qualified
    failure: Qualified


class Action(Strict):
    system: Qualified
    when: list[Condition] = Field(default_factory=list, max_length=16)
    effects: list[Write | Emit | Check] = Field(min_length=1, max_length=32)


class Rule(Action):
    every: int | None = Field(default=None, ge=1, le=10_000_000)
    event: Qualified | None = None

    @model_validator(mode='after')
    def trigger(self):
        if (self.every is None) == (self.event is None):
            raise ValueError('规则须指定 every 或 event 之一')
        return self


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _entries(catalog, kind):
    seen = set()
    for key, entry in sorted(catalog['resources'].items()):
        if entry['type'] == kind:
            # Keep names available to explicit consumers, but never run a shared rule twice.
            uid = entry.get('resource_id')
            if uid and kind in ('core.Rule', 'core.RuleSet', 'narrative.Views', 'core.StudioViews',
                                'narrative.World', 'narrative.Story'):
                if uid in seen:
                    continue
                seen.add(uid)
            yield key, entry['data']


def type_packages(catalog):
    """Archetype-only packages use the same registry as full story.types/1 modules."""
    modules = {}
    for key, data in _entries(catalog, 'core.TypePackage'):
        namespace = key.partition('.')[0]
        p = Package.model_validate(data)
        _check(p.id == namespace and p.version == catalog['packages'][namespace]['version']
               and namespace not in modules, f'{key} 类型包 ID、版本或唯一性错误')
        modules[namespace] = p
    for key, data in _entries(catalog, 'core.Archetype'):
        namespace = key.partition('.')[0]
        if namespace not in modules:
            modules[namespace] = Package(ir='story.types/1', id=namespace, definitions={},
                                         version=catalog['packages'][namespace]['version'])
        table = modules[namespace].archetypes
        _check(key not in table, f'重复原型：{key}')
        table[key] = Archetype.model_validate(data)
    return list(modules.values())


def rulesets(catalog):
    packs = []
    for key, pack in _entries(catalog, 'core.RuleSet'):
        rulebook.validate_pack(pack)
        _check(pack['id'].partition('.')[0] == key.partition('.')[0], f'{key} 规则包命名空间错误')
        packs.append(pack)
    return packs


def _compile(catalog):
    systems = {k: System.model_validate(d) for k, d in _entries(catalog, 'core.System')}
    actions = {k: Action.model_validate(d) for k, d in _entries(catalog, 'core.Action')}
    rules = {k: Rule.model_validate(d) for k, d in _entries(catalog, 'core.Rule')}
    for key, spec in systems.items():
        _check(spec.defaults.keys() <= spec.fields.keys(), f'{key} 默认值字段未注册')
        for path in spec.fields.values():
            if path.startswith('components.'):
                component, _, field = path[11:].rpartition('.')
                rulebook.graph_selector('component', component)
                rulebook.property_key(field, component=True)
            else:
                rulebook.native_path(path)
    for key, behavior in {**actions, **rules}.items():
        namespace = key.partition('.')[0]
        allowed = {namespace, *catalog['packages'][namespace]['requires']}
        _check(behavior.system in systems and behavior.system.partition('.')[0] in allowed,
               f'{key} 系统不存在或未声明依赖：{behavior.system}')
        fields = systems[behavior.system].fields
        for part in [*behavior.when, *behavior.effects]:
            if isinstance(part, (Write, Condition)):
                _check(part.field in fields, f'{key} 未声明字段：{part.field}')
                if part.op in ('crosses_below', 'crosses_above'):
                    _check(isinstance(behavior, Rule) and behavior.event == 'core.Changed',
                           f'{key} 跨阈值条件只适用于 core.Changed')
                value = part.value
            elif isinstance(part, Check):
                value = part.target
            else:
                continue
            _check(type(value) is int or value in fields, f'{key} 未声明字段：{value}')
        for effect in behavior.effects:
            names = ([effect.emit] if isinstance(effect, Emit) else
                     [effect.success, effect.failure] if isinstance(effect, Check) else [])
            _check(all(event.partition('.')[0] == namespace for event in names), f'{key} 不能伪造外部事件')
    return systems, actions, rules


def validate(catalog):
    import studio_views

    type_packages(catalog)
    rulesets(catalog)
    _compile(catalog)
    studio_views.validate_catalog(catalog)
    for key, entry in catalog['resources'].items():
        if entry['type'] in ('core.Action', 'core.Rule'):
            refs = catalog['references'].setdefault(key, [])
            target = entry['data']['system']
            if target not in refs:
                refs.append(target)
                refs.sort()


def _slot(state, actor, path):
    definitions = state['definitions']
    if path.startswith('components.'):
        component, _, key = path[11:].rpartition('.')
        props = state['components'].get('character:' + actor, {}).get(component)
        prop = definitions['components'].get(component, {}).get('properties', {}).get(key)
        _check(props is not None and prop, f'{actor} 缺少组件属性 {path}')
        spec = resolve_value(definitions, definitions['properties'][prop]['type'])
    else:
        spec = story_rules.native_spec(definitions, path, True)
        *prefix, key = path.split('.')
        props = state['characters'][actor]
        for name in prefix:
            props = props.get(name)
            _check(isinstance(props, dict), f'{actor} 缺少能力 {path}')
    _check(spec and 'numeric' in capabilities(spec), f'{path} 必须是已注册数值属性')
    return props, key, spec


def initialize(state, catalog, seed, lore):
    if not catalog['packages']:
        return
    systems, _, _ = _compile(catalog)
    runtime = state['resources'] = {'catalog': {**catalog, 'lore': deepcopy(lore)},
                                    'seed': randbits(53) if seed is None else seed,
                                    'serial': 0, 'bindings': {}, 'events': []}
    for actor, person in sorted(state['characters'].items()):
        bindings = runtime['bindings'][actor] = []
        owner = 'character:' + actor
        attached = set()
        for key, system in systems.items():
            if (system.capability and system.capability not in person['capabilities'] or
                    system.archetype and system.archetype != person['archetype']):
                continue
            bindings.append(key)
            for name, values in system.components.items():
                _check(name not in attached, f'{actor} 重复装配组件：{name}')
                attached.add(name)
                components = state['components'].setdefault(owner, {})
                components[name] = {**deepcopy(values), **components.get(name, {})}
        initialized = set()
        for key in bindings:
            system = systems[key]
            for alias, path in system.fields.items():
                props, field, spec = _slot(state, actor, path)
                if alias in system.defaults:
                    _check(path not in initialized, f'{actor} 重复声明默认值：{path}')
                    initialized.add(path)
                    if props.get(field) is None:
                        props[field] = system.defaults[alias]
                validate_value(spec, props.get(field))
    settle(state, [], [], initial=True)


def projected_text(catalog, query):
    matches = []
    entries = catalog['resources']
    for key, entry in entries.items():
        spec = entries.get(entry['type'], {}).get('data', {}).get('projection')
        if not spec:
            continue
        data = entry['data']
        keywords = data.get(spec.get('keywords'), [])
        text = data.get(spec['text'])
        if text and (not keywords or any(k.casefold() in query for k in keywords)):
            label = entry.get('metadata', {}).get('name') or key
            matches.append((-spec.get('priority', 0), key, f'【{label}】{text}'))
    return [text for _, _, text in sorted(matches)]


def summary(runtime, actors):
    catalog = runtime['catalog']
    calls = {key: data['system'] for key, data in _entries(catalog, 'core.Action')}
    staged = {who: {**entry['plan'], 'name': entry['person']['profile']['identity']['name'],
                    'scene': entry['person']['spatial']['scene']} for who, entry in runtime.get('waiting', {}).items()}
    return {**({'waiting': staged} if staged else {}),
            **({'type_installs': {k: p['version'] for k, p in catalog['type_installs'].items()}}
               if catalog.get('type_installs') else {}),
            'packages': {k: p['version'] for k, p in catalog['packages'].items()},
            'actions': {actor: [key for key, system in calls.items() if system in bindings]
                        for actor, bindings in runtime['bindings'].items() if actor in actors},
            'events': [e for e in runtime['events'] if e['actor'] in actors]}


def _bind(state, systems, effects, timed):
    """Project only linked numeric slots. Aliases and systems share one slot per path."""
    actors, targets = {}, {}
    turn = state['turn']
    edits = turn.get('changes', {}).get('characters', {})
    before = {(e['actor'], e['field']) for e in effects}
    for actor, attached in state['resources']['bindings'].items():
        slots = {}
        actors[actor] = dict(systems=attached, slots=slots)
        for key in attached:
            _check(key in systems and actor in state['characters'], f'资源绑定无效：{actor}.{key}')
            for path in systems[key].fields.values():
                if path in slots:
                    continue
                if path.startswith('components.'):
                    owner, name = 'character:' + actor, path[11:]
                    comp, _, alias = name.rpartition('.')
                    patch = turn.get('components', {}).get(owner, {})
                    conflict = comp in patch and (not isinstance(patch[comp], dict) or alias in patch[comp])
                else:
                    owner, name = actor, path
                    conflict = story_rules.conflicts(edits.get(actor, {}), name)
                address = owner, name
                slot = slots[path] = dict(conflict=conflict or address in before, timed=address in timed)
                try:
                    props, field, spec = _slot(state, actor, path)
                except ValueError as exc:
                    # A lost native capability fails only if the program actually uses it.
                    if path.startswith('components.'):
                        raise
                    slot['error'] = str(exc)
                    continue
                value = props.get(field)
                if value is not None:
                    validate_value(spec, value)
                targets[address] = props, field, spec
                slot.update(kind=spec['type'], operations=spec.get('operations', ['set']),
                            min=spec.get('min'), max=spec.get('max'), value=value)
                if isinstance(value, dict):
                    slot.update(value=value['current'], min=spec.get('min', 0), max=value['capacity'])
    return actors, targets


def settle(state, calls, effects, *, initial=False, timed=()):
    runtime = state.get('resources')
    if not runtime:
        _check(not calls, '本档没有资源动作')
        return
    systems, actions, rules = _compile(runtime['catalog'])
    actors, targets = _bind(state, systems, effects, timed)
    end = state['world']['elapsed_minutes']
    request = dict(fields={k: v.fields for k, v in systems.items()},
                   actions={k: v.model_dump() for k, v in actions.items()},
                   rules={k: v.model_dump() for k, v in rules.items()},
                   actors=actors, calls=calls, start=end - state['turn']['minutes'], end=end,
                   initial=initial, seed=str(runtime['seed']), serial=runtime['serial'],
                   budget=rulebook.MAX_GRAPH_WORK, remaining=max(0, rulebook.MAX_GRAPH_CHANGES - len(effects)))
    from meanwhile_native import resources
    result = json.loads(resources(json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':'))))

    # Resolve the whole write set before publishing anything, including rolls and events.
    pending = {}
    for row in result['effects']:
        address = row['actor'], row['field']
        props, field, spec = targets[address]
        old, new = props.get(field), row['after']
        if isinstance(old, dict):
            new = {**old, 'current': new}
        validate_value(spec, new)
        pending[address] = props, field, new
    serial, events = result['serial'], result['events']
    for props, field, new in pending.values():
        props[field] = new
    effects.extend(result['effects'])
    runtime.update(serial=serial, events=events)
