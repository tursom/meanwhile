"""Story-defined questionnaires, used only when constructing step zero."""

from copy import deepcopy
import random
import re

from pydantic import TypeAdapter

import contracts
from creation_forms import CONTROLS, LANGUAGE_LABELS, bind, checked, component_target
from profiles import Card
import setting
from type_modules import extension_field


EDITABLE = {'optional', 'required', 'default'}
STATE_FIELDS = {'cash': 'cash', 'skills': 'skills', 'equipment': 'inventory'}
PROFILE_FIELDS = {
    'appearance': 'body', 'identity.age_years': 'body', 'identity.age_approximate': 'body',
    'identity.sex': 'body', 'identity.presentation': 'body', 'personality': 'mind', 'intimacy': 'intimacy',
    'identity.major': 'knowledge', 'background': 'knowledge', 'background.livelihood': 'cash', 'languages': 'skills',
}


def fields(config, origin, *, definitions=None):
    if origin not in config.starts:
        raise ValueError(f'未知起点：{origin}')
    if definitions is None:
        definitions = setting.type_definitions(config)
    rules = {**config.creation, **config.starts[origin].creation}
    paths = set()
    for key, rule in rules.items():
        path = rule.field
        if key.startswith('_') or path in paths:
            raise ValueError(f'重复或保留的创角字段：{key}')
        paths.add(path)
        if not (path == 'supplement' or path.startswith('components.') or
                (path.startswith('state.') and path.removeprefix('state.') in STATE_FIELDS) or
                re.fullmatch(r'(identity|appearance|personality|background|languages|intimacy\.preferences|'
                             r'state\.extensions)\.[a-z][a-z0-9_]*', path)):
            raise ValueError(f'不允许的创角路径：{path}')
        if rule.mode == 'hidden' and not path.startswith('state.extensions.'):
            raise ValueError('隐藏属性只能写入非公开扩展')
        if path in ('state.skills', 'state.equipment') and rule.type != 'List':
            raise ValueError('技能和装备必须是列表')
        if path == 'state.cash' and rule.type != 'Integer':
            raise ValueError('初始资金必须是整数')
        rules[key] = bind(rule, definitions)
    return rules


def available_fields(config, card, rules, definitions=None):
    native = setting.native_fields(config, config.initial_control, card, definitions)
    disabled = set()
    for key, rule in rules.items():
        group, _, field = rule.field.partition('.')
        required = (STATE_FIELDS.get(field) if group == 'state' else
                    PROFILE_FIELDS.get(rule.field, PROFILE_FIELDS.get(group)))
        if required and required not in native:
            disabled.add(key)
    # A disabled source also removes its dependants, not unrelated broken references or cycles.
    while more := {k for k, r in rules.items() if r.mode == 'derived' and r.source in disabled} - disabled:
        disabled.update(more)
    return {k: r for k, r in rules.items() if k not in disabled}


def questionnaire(config, origin, template=None, *, definitions=None):
    catalog = setting.content(config)
    card = setting.player_template(config, template, catalog=catalog)
    if definitions is None:
        definitions = setting.type_definitions(config, catalog=catalog)
    declared = fields(config, origin, definitions=definitions)
    questions, generated, types, controls = [], {}, {}, {}
    for key, rule in available_fields(config, card, declared, definitions).items():
        if rule.mode == 'generated':
            generated[key] = {'label': rule.label, 'detail': rule.detail, 'type': rule.type}
        if rule.mode not in EDITABLE:
            continue
        hints = ['必填' if rule.mode == 'required' else '可跳过', rule.detail]
        if rule.default is not None:
            hints.append(f'默认：{rule.default}')
        if rule.min is not None:
            hints.append(f'最小 {rule.min}')
        if rule.max is not None:
            hints.append(f'最大 {rule.max}')
        control = CONTROLS[rule.type]
        controls[key] = {**control.describe(), 'min': rule.min, 'max': rule.max, 'required': rule.mode == 'required'}
        labels = LANGUAGE_LABELS if rule.field.startswith('languages.') else {}
        if rule.field.startswith('components.'):
            prop, spec, _ = component_target(definitions, rule.field)
            labels = spec.get('labels', {})
            controls[key]['value_type'] = prop['type']
            if spec['type'] == 'Decimal':
                controls[key]['places'] = spec.get('places', 2)
        options = rule.options or controls[key]['choices']
        questions.append({'id': key, 'question': rule.label, 'detail': '；'.join(filter(None, hints)),
                          'multiple': control.encoding == 'array',
                          'options': [{'label': labels.get(v, v),
                                       'value': v, 'detail': ''} for v in options]})
        types[key] = rule.type
    return {'player': card.id, 'templates': setting.card_ids(catalog),
            'questions': questions, 'types': types, 'controls': controls, 'generated': generated}


def resolve(rules, answers, seed, definitions):
    if not isinstance(answers, dict) or not all(isinstance(k, str) for k in answers):
        raise ValueError('开局答案应为对象')
    generated = answers.get('_generated', {})
    if not isinstance(generated, dict) or any(k not in rules or rules[k].mode != 'generated' for k in generated):
        raise ValueError('AI 补全字段无效')
    for key in answers.keys() - {'_generated', '_extensions'}:
        if key not in rules or rules[key].mode not in EDITABLE:
            raise ValueError(f'未开放或不可填写的字段：{key}')
    rng = random.Random(seed)
    values, visiting = {}, set()

    def get(key):
        if key in values:
            return values[key]
        if key not in rules or key in visiting:
            raise ValueError(f'派生字段循环或来源不存在：{key}')
        visiting.add(key)
        rule = rules[key]
        value = rule.default
        if rule.mode in EDITABLE:
            if key in answers and answers[key] not in (None, ''):
                value = answers[key]
            elif rule.mode == 'required':
                raise ValueError(f'缺少必填项：{rule.label}')
        elif rule.mode == 'random':
            value = rng.choice(rule.options) if rule.options else rng.randint(rule.min, rule.max)
            if rule.type == 'List':
                value = [value]
        elif rule.mode == 'generated':
            value = generated.get(key, value)
        elif rule.mode == 'derived':
            source = get(rule.source)
            if source is not None:
                if rule.mapping and str(source) not in rule.mapping:
                    raise ValueError(f'没有对应的派生值：{key}')
                value = rule.mapping[str(source)] if rule.mapping else source
        visiting.remove(key)
        values[key] = checked(rule, value, definitions) if value is not None else None
        return values[key]

    for key in rules:
        get(key)
    return values


def build(config, origin, template, answers, seed, *, definitions=None, catalog=None, cast_card=None):
    """Return a validated card and a small allowlisted set of initial state edits."""
    card = cast_card if cast_card is not None else setting.player_template(config, template, catalog=catalog)
    if definitions is None:
        definitions = setting.type_definitions(config)
    rules = contracts.for_registry(definitions)
    declared = fields(config, origin, definitions=definitions)
    active = available_fields(config, card, declared, definitions)
    if cast_card is not None:
        # Authored defaults describe the original role, not the replacement's identity.
        active = {key: rule.model_copy(update={'default': None})
                  if rule.mode in ('default', 'optional') and not rule.field.startswith(('components.', 'state.'))
                  else rule for key, rule in active.items()}
    values = resolve(active, answers, seed, definitions)
    data = card.model_dump(exclude_unset=True)
    state = {'extensions': {}}
    for key, rule in active.items():
        value = values[key]
        if value is None:
            continue
        path = rule.field.split('.')
        if path[0] == 'components':
            component = '.'.join(path[1:-1])
            state.setdefault('components', {}).setdefault(component, {})[path[-1]] = value
        elif path[:2] == ['state', 'extensions']:
            extension = {'type': CONTROLS[rule.type].extension, 'label': rule.label, 'value': value}
            if rule.type == 'Enum':
                extension['values'] = rule.options
            state['extensions'][path[-1]] = extension
        elif path[0] == 'state':
            state[path[-1]] = value
        else:
            parent = data
            for part in path[:-1]:
                if parent.get(part) is None:
                    parent[part] = {}
                parent = parent[part]
            parent[path[-1]] = value
    if '_extensions' in answers:
        if not any(r.field == 'supplement' and values[k] for k, r in active.items()):
            raise ValueError('自由扩展必须有玩家补充设定作为依据')
        extra = TypeAdapter(contracts.Extensions).validate_python(answers['_extensions'], strict=True)
        reserved = {r.field.split('.')[-1] for r in declared.values()} | rules.reserved_for('character')
        for key, entry in extra.items():
            record = entry.model_dump()
            if key in reserved or extension_field(definitions, record)['audience'] != 'hidden':
                raise ValueError(f'扩展冲突或公开：{key}')
            state['extensions'][key] = record
    return Card.model_validate(data), state


def apply(state, edits, *, player=None):
    if player is None:
        player = setting.pinned_story(state).initial_control
    person = state['characters'][player]
    for key in edits.keys() - {'extensions', 'components'}:
        if key not in STATE_FIELDS or STATE_FIELDS[key] not in person:
            raise ValueError(f'人物 {player} 不支持创角字段：state.{key}')
    extensions = edits.get('extensions', {})
    if person['extensions'].keys() & extensions.keys():
        raise ValueError('初始扩展冲突')
    if 'cash' in edits:
        person['cash'] = edits['cash']
    if 'skills' in edits:
        person['skills'] = list(dict.fromkeys(person['skills'] + edits['skills']))
    for index, name in enumerate(edits.get('equipment', [])):
        key = f'{player}_gear_{index}'
        if key in state['items']:
            raise ValueError('初始装备 ID 冲突')
        state['items'][key] = {'name': name}
        person['inventory'].append(key)
    person['extensions'].update(deepcopy(extensions))
