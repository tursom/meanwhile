"""Resolve a cast once, without installing another world's runtime in this story."""

import random
import re
from secrets import randbits
from typing import Annotated, Literal

from pydantic import Field, model_validator

from contracts import Nonblank, Strict
import opening
import portable
from profiles import Card
from resource_catalog import PackageId
import setting
from setting import Identifier
from type_system.registry import Qualified


Label = Annotated[Nonblank, Field(max_length=120)]
Pair = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]{0,47}->[a-z][a-z0-9_-]{0,47}$')]


class Entry(Strict):
    card: Qualified | None = None
    pool: list[Qualified] = Field(default_factory=list, max_length=64)
    adaptation: Literal['original', 'role', 'custom'] | None = None
    name: Label | None = None
    occupation: Label | None = None
    scene: Identifier | None = None
    relation: Label | None = None
    supplement: Annotated[Nonblank, Field(max_length=4000)] | None = None
    arrival: Literal['immediate', 'delayed', 'trigger', 'natural'] = 'immediate'
    after: int | None = Field(default=None, ge=1, le=525600)
    trigger: Annotated[Nonblank, Field(max_length=500)] | None = None

    @model_validator(mode='after')
    def check(self):
        if bool(self.card) == bool(self.pool) or len(set(self.pool)) != len(self.pool):
            raise ValueError('指定一张人物卡或非空、无重复的随机候选池')
        if (self.arrival == 'delayed') != (self.after is not None):
            raise ValueError('仅延迟出场需要 after 分钟数')
        if (self.arrival == 'trigger') != (self.trigger is not None):
            raise ValueError('仅剧情触发需要 trigger 条件')
        return self


class Casting(Strict):
    openings: dict[portable.Prefix, portable.Mount] = Field(default_factory=dict, max_length=8)
    packages: list[PackageId] = Field(default_factory=list, max_length=128)
    initial: opening.Patch = Field(default_factory=dict)
    control: Identifier | None = None
    replace: dict[Identifier, Entry] = Field(default_factory=dict, max_length=64)
    add: dict[Identifier, Entry] = Field(default_factory=dict, max_length=64)
    remove: list[Identifier] = Field(default_factory=list, max_length=64)
    relationships: dict[Pair, Label] = Field(default_factory=dict, max_length=256)

    @model_validator(mode='after')
    def check(self):
        opening.check(self.initial)
        if len(set(self.packages)) != len(self.packages):
            raise ValueError('资源包重复')
        ids = [*self.add, *self.replace, *self.remove]
        if 'external' in ids or len(ids) != len(set(ids)):
            raise ValueError('选角实例 ID 冲突、重复或使用了保留名 external')
        if any(e.arrival != 'immediate' for e in self.replace.values()):
            raise ValueError('只有追加人物可以另选出场时间')
        for pair in self.relationships:
            a, b = pair.split('->')
            if a == b or {a, b} & {'external', *self.remove}:
                raise ValueError(f'关系端点无效：{pair}')
        return self


def validate(data):
    return Casting.model_validate(data).model_dump(exclude_defaults=True)


def options(story_id, start=None):
    config = setting.story(story_id)
    if (start or config.default_start) not in config.starts:
        raise ValueError(f'未知起点：{start}')
    library = setting.library()
    world = setting.world(config.world)
    rooms = library['resources'][world.layout]['data'].get('scenes', {}) if world.layout else {}
    slots = {}
    for who, key in config.cast.items():
        rule = config.cast_rules.get(who, setting.CastRule())
        slots[who] = {'card': key, 'name': setting.cast_card(config, key, catalog=library).identity.name,
                      'required': not rule.optional, 'min_age': rule.min_age, 'max_age': rule.max_age}
    cards = {}
    for key in setting.card_ids(library):
        ident = setting.load_card(key, library).identity
        cards[key] = {'name': ident.name, 'age_years': ident.age_years, 'occupation': ident.occupation}
    loaded = setting.content(config)['packages']
    packages = {key: {'version': p['version'], 'requires': p['requires'], 'included': key in loaded,
                      'types': sorted({entry['type'] for name, entry in library['resources'].items()
                                       if name.partition('.')[0] == key})}
                for key, p in library['packages'].items()}
    return {'cards': cards, 'slots': slots, 'initial_control': config.initial_control, 'packages': packages,
            'openings': portable.options(library),
            'scenes': {key: room['name'] for key, room in rooms.items()}}


def _adapt(config, who, entry, key, original, definitions, controlled, warnings):
    source = setting.cast_card(config, key, catalog=setting.library())
    rule = config.cast_rules.get(who, setting.CastRule())
    age = source.identity.age_years
    if (rule.min_age and (age is None or age < rule.min_age) or
            rule.max_age and (age is None or age > rule.max_age)):
        message = f'{who}：{key} 年龄未知或不符合要求（{rule.min_age or 1} 至 {rule.max_age or "不限"} 岁）'
        if who != controlled:
            raise ValueError(message)
        warnings.append(message)
    mode = entry.adaptation or ('role' if original and who != config.initial_control else 'original')
    data = source.model_dump(exclude_unset=True)
    # Never import a foreign opening, user-specific instructions or a second world's memories.
    data.pop('by_origin', None)
    if original and original.by_origin:
        data['by_origin'] = original.by_origin
    if mode != 'original':
        for field in ('background', 'supplement', 'portrayal', 'intimacy', 'tags'):
            data.pop(field, None)
        if original:
            data['identity']['occupation'] = original.identity.occupation
            if original.background:
                data['background'] = original.background.model_dump(exclude_unset=True)
            if original.languages:
                languages = data.setdefault('languages', {})
                for lang, level in original.languages.items():
                    if level != 'none':
                        languages[lang] = level
    elif data.get('portrayal'):
        for field in ('scenario', 'examples', 'first_message'):
            data['portrayal'].pop(field, None)
    for field in ('name', 'occupation'):
        if value := getattr(entry, field):
            data['identity'][field] = value
    if entry.supplement:
        data['supplement'] = entry.supplement
    _, spec = setting.archetype(config, who, source, definitions)
    if 'social.Intimacy' not in spec.capabilities:
        data.pop('intimacy', None)
    if 'biology.Body' in spec.capabilities and 'social.Intimacy' not in spec.capabilities:
        # Family-oriented worlds use only the portable, everyday parts of a foreign card.
        if key.partition('.')[0] != config.content[0]:
            data.pop('portrayal', None)
            if data.get('personality'):
                data['personality'] = {'traits': data['personality'].get('traits', [])}
    return Card.model_validate(data)


def prepare(config, origin, catalog, definitions, plan, seed, control=None):
    """Modify only a new game's private story copy. Source manifests stay immutable."""
    controlled = control or plan.control or config.initial_control
    bad = ((plan.replace.keys() | set(plan.remove)) - config.cast.keys() | (plan.add.keys() & config.cast.keys()))
    if bad:
        raise ValueError(f'选角位不存在或已占用：{sorted(bad)}')
    config = config.model_copy(deep=True)
    start = config.starts[origin]
    for who in plan.remove:
        if not config.cast_rules.get(who, setting.CastRule()).optional:
            raise ValueError(f'不能移除必要人物：{who}')
        del config.cast[who], config.cast_rules[who]
        config.cast_archetypes.pop(who, None)
        start.characters.pop(who, None)
        start.components.pop('character:' + who, None)
        for pair in list(start.relationships):
            if who in pair.split('->'):
                del start.relationships[pair]
                start.components.pop('relationship:' + pair, None)
    profiles, waiting, warnings = {}, {}, []
    relations = dict(plan.relationships)
    for who, entry in {**plan.replace, **plan.add}.items():
        original = setting.cast_card(config, config.cast[who], catalog=catalog) if who in config.cast else None
        if original:
            config.cast_archetypes[who] = setting.archetype(config, who, original, definitions)[0]
        choices = entry.pool or [entry.card]
        candidates = [_adapt(config, who, entry, key, original, definitions, controlled, warnings) for key in choices]
        selected = random.Random(f'{seed}:{who}').choice(candidates)
        config.cast[who] = selected.id
        profiles[who] = selected
        _, spec = setting.archetype(config, who, selected, definitions)
        if 'spatial.Located' not in spec.capabilities and (entry.scene or entry.arrival != 'immediate'):
            raise ValueError(f'{who} 没有空间能力，不能指定地点或候场')
        if not original and not spec.capabilities and not selected.archetype:
            raise ValueError(f'{who} 在目标世界中没有可用原型')
        if entry.scene:
            person = start.characters.setdefault(who, {})
            if entry.scene != person.get('spatial', {}).get('scene', start.scene):
                for field in ('pose', 'pose_brief', 'gaze', 'gaze_scene', 'posture'):
                    person.pop(field, None)
                person['spatial'] = {'scene': entry.scene}
        if entry.relation:
            if who == config.initial_control:
                raise ValueError('创角位不能指定与自己的关系，请用 relationships 指定目标')
            pair = f'{config.initial_control}->{who}'
            if pair in relations:
                raise ValueError(f'重复指定关系：{pair}')
            relations[pair] = entry.relation
        if entry.arrival != 'immediate' and who == controlled:
            warnings.append(f'{who} 是初始控制对象，改为立即登场。')
        elif entry.arrival != 'immediate':
            waiting[who] = entry.model_dump(include={'arrival', 'trigger', 'after'}, exclude_none=True)
        if original and entry.adaptation == 'original' and selected.identity.occupation != original.identity.occupation:
            warnings.append(f'{who} 保留原职业，与剧情身份「{original.identity.occupation}」可能不同。')
    for pair, identity in relations.items():
        if not set(pair.split('->')) <= config.cast.keys():
            raise ValueError(f'未知关系端点：{pair}')
        start.relationships.setdefault(pair, {})['identity'] = identity
    # A card is a validated value, not an extra dependency on its source story or rules.
    config.starts = {origin: start}
    config.default_start = origin
    catalog['casting'] = {'story': config.model_dump(exclude_defaults=True),
                          'plan': plan.model_dump(exclude_defaults=True), 'warnings': warnings}
    return config, profiles, waiting


_NAME = re.compile(r'\{\{([a-z][a-z0-9_-]{0,47})\.name\}\}')


def interpolate(state):
    people = state['characters']

    def expand(text):
        def name(match):
            who = match[1]
            if who not in people:
                raise ValueError(f'剧情引用了未出场的人物：{who}')
            return people[who]['profile']['identity']['name']
        return _NAME.sub(name, text)

    for key, text in state['memory'].items():
        state['memory'][key] = expand(text)
    for person in people.values():
        for field in ('pose', 'pose_brief'):
            if person.get(field):
                person[field] = expand(person[field])
        for key, lines in person['profile'].get('by_origin', {}).items():
            person['profile']['by_origin'][key] = [expand(line) for line in lines]
    for entry in state['resources']['catalog']['lore']:
        entry['content'] = expand(entry['content'])
        entry['key'] = [expand(key) for key in entry['key']]


def preview(story_id, start=None, player=None, answers=None, seed=None, casting=None, inspect=False):
    from state import initial
    seed = randbits(53) if seed is None else seed
    snap = initial(start, story_id, template=player, answers=answers, seed=seed, casting=casting)
    runtime = snap['resources']
    waiting = runtime.get('waiting', {})
    cast = {}
    for who, person in {**snap['characters'], **{k: v['person'] for k, v in waiting.items()}}.items():
        profile = person['profile']
        ident = profile['identity']
        cast[who] = {'name': ident['name'], 'card': profile['id'], 'occupation': ident.get('occupation'),
                     'age_years': ident.get('age_years'), 'scene': person.get('spatial', {}).get('scene'),
                     'arrival': waiting[who]['plan'] if who in waiting else {'arrival': 'immediate'}}
    result = {'cast': cast, 'warnings': runtime['catalog'].get('casting', {}).get('warnings', []), 'seed': seed,
              'packages': {name: p['version'] for name, p in runtime['catalog']['packages'].items()},
              'controlled_id': snap['controlled_id']}
    if 'modeling' in runtime:
        result['modeling'] = {**runtime['modeling'], 'modules': sorted(snap['definitions']['stdlib']),
                              'rules': sorted(k for k, v in runtime['catalog']['resources'].items()
                                              if v['type'] == 'core.Rule')}
    if plan := runtime['catalog'].get('casting', {}).get('openings'):
        result['openings'] = {}
        for prefix, report in plan.items():
            growth = {who: {k: snap['components']['character:' + who][k] for k in names}
                      for who, names in report['growth_fields'].items()}
            result['openings'][prefix] = {**report, 'growth': growth}
    if inspect:
        result['initial'] = opening.editable(snap)
    return result


def defer(state, plans):
    runtime = state['resources']
    waiting = runtime['waiting'] = {}
    for who, plan in plans.items():
        waiting[who] = {'person': state['characters'].pop(who), 'plan': plan,
                        'bindings': runtime['bindings'].pop(who),
                        'components': state['components'].pop('character:' + who, {})}
    runtime['waiting_relations'] = {pair: state['relationships'].pop(pair)
                                    for pair in list(state['relationships']) if plans.keys() & set(pair.split('->'))}


def arrive(state, requested):
    runtime = state.get('resources', {})
    waiting = runtime.get('waiting', {})
    if len(set(requested)) != len(requested) or set(requested) - waiting.keys():
        raise ValueError('出场请求重复或人物不在候场名单')
    for who, entry in list(waiting.items()):
        plan = entry['plan']
        if plan['arrival'] == 'delayed':
            if state['world']['elapsed_minutes'] < plan['after']:
                if who in requested:
                    raise ValueError(f'{who} 尚未到出场时间')
                continue
        elif who not in requested:
            continue
        state['characters'][who] = entry['person']
        runtime['bindings'][who] = entry['bindings']
        if entry['components']:
            state['components']['character:' + who] = entry['components']
        del waiting[who]
    relations = runtime.get('waiting_relations', {})
    for pair in list(relations):
        if set(pair.split('->')) <= state['characters'].keys():
            state['relationships'][pair] = relations.pop(pair)
