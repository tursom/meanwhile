"""Story-defined questionnaires, used only when constructing step zero."""

from copy import deepcopy
from decimal import Decimal
import random
import re

from pydantic import TypeAdapter

from contracts import Extensions, RegisteredExtension, RULES
from profiles import Card, TEMPLATES
import setting
from type_modules import extension_field


EDITABLE = {'optional', 'required', 'default'}
LANGUAGES = {'none': '不会', 'basic': '基础', 'intermediate': '中等', 'fluent': '流利', 'native': '母语'}
CONTROL_TYPES = {'Text': 'core.Text', 'Enum': 'core.Enum', 'Boolean': 'core.Boolean', 'Integer': 'core.Integer',
                 'Height': 'biology.Height', 'Weight': 'biology.Weight', 'List': 'List<core.Text>'}


def fields(config, origin):
    if origin not in config.starts:
        raise ValueError(f'未知起点：{origin}')
    rules = {**config.creation, **config.starts[origin].creation}
    paths = set()
    for key, rule in rules.items():
        path = rule.field
        if key.startswith('_') or path in paths:
            raise ValueError(f'重复或保留的创角字段：{key}')
        paths.add(path)
        if not (path in ('supplement', 'state.cash', 'state.skills', 'state.equipment') or
                re.fullmatch(r'(identity|appearance|personality|background|languages|intimacy.preferences|state.extensions)\.[a-z][a-z0-9_]*', path)):
            raise ValueError(f'不允许的创角路径：{path}')
        if rule.mode == 'hidden' and not path.startswith('state.extensions.'):
            raise ValueError('隐藏属性只能写入非公开扩展')
        if path in ('state.skills', 'state.equipment') and rule.type != 'List':
            raise ValueError('技能和装备必须是列表')
        if path == 'state.cash' and rule.type != 'Integer':
            raise ValueError('初始资金必须是整数')
    return rules


def questionnaire(config, origin, template=None):
    card = setting.player_template(config, template)
    questions, generated, types = [], {}, {}
    for key, rule in fields(config, origin).items():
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
        options = rule.options or (['true', 'false'] if rule.type == 'Boolean' else [])
        questions.append({'id': key, 'question': rule.label, 'detail': '；'.join(filter(None, hints)),
                          'multiple': rule.type == 'List',
                          'options': [{'label': LANGUAGES.get(v, v) if rule.field.startswith('languages.') else v,
                                       'value': v, 'detail': ''} for v in options]})
        types[key] = rule.type
    return {'player': card.id, 'templates': list(TEMPLATES),
            'questions': questions, 'types': types, 'generated': generated}


def checked(rule, value):
    try:
        value = TypeAdapter(RULES.resolve(CONTROL_TYPES[rule.type])).validate_python(value, strict=True)
    except ValueError as exc:
        raise ValueError(f'{rule.label} 需要 {rule.type}') from exc
    choices = value if isinstance(value, list) else [value]
    if any(isinstance(v, str) and not v.strip() for v in choices) or (rule.mode == 'required' and value == []):
        raise ValueError(f'{rule.label} 需要 {rule.type}')
    if rule.options and any(v not in rule.options for v in choices):
        raise ValueError(f'{rule.label} 超出可选范围')
    if rule.min is not None or rule.max is not None:
        if rule.type not in ('Integer', 'Height', 'Weight'):
            raise ValueError(f'{rule.label} 不支持数值范围')
        number = Decimal(value)
        if (rule.min is not None and number < rule.min) or (rule.max is not None and number > rule.max):
            raise ValueError(f'{rule.label} 超出数值范围')
    return value


def resolve(rules, answers, seed):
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
        elif rule.mode == 'generated':
            value = generated.get(key, value)
        elif rule.mode == 'derived':
            source = get(rule.source)
            if source is not None:
                if rule.mapping and str(source) not in rule.mapping:
                    raise ValueError(f'没有对应的派生值：{key}')
                value = rule.mapping[str(source)] if rule.mapping else source
        visiting.remove(key)
        values[key] = checked(rule, value) if value is not None else None
        return values[key]

    for key in rules:
        get(key)
    return values


def build(config, origin, template, answers, seed):
    """Return a validated card and a small allowlisted set of initial state edits."""
    rules = fields(config, origin)
    values = resolve(rules, answers, seed)
    data = setting.player_template(config, template).model_dump()
    state = {'extensions': {}}
    for key, rule in rules.items():
        value = values[key]
        if value is None:
            continue
        path = rule.field.split('.')
        if path[:2] == ['state', 'extensions']:
            if rule.type not in ('Text', 'Integer', 'Boolean', 'Enum'):
                raise ValueError('扩展属性类型不受支持')
            extension = {'type': CONTROL_TYPES[rule.type], 'label': rule.label, 'value': value}
            if rule.type == 'Enum':
                extension['values'] = rule.options
            state['extensions'][path[-1]] = extension
        elif path[0] == 'state':
            state[path[-1]] = value
        else:
            parent = data
            for part in path[:-1]:
                parent = parent[part]
            parent[path[-1]] = value
    if '_extensions' in answers:
        if not any(r.field == 'supplement' and values[k] for k, r in rules.items()):
            raise ValueError('自由扩展必须有玩家补充设定作为依据')
        extra = TypeAdapter(Extensions).validate_python(answers['_extensions'], strict=True)
        reserved = {r.field.split('.')[-1] for r in rules.values()} | RULES.reserved
        definitions = None
        for key, entry in extra.items():
            if isinstance(entry, RegisteredExtension) and definitions is None:
                definitions = setting.type_definitions(config)
            record = entry.model_dump()
            if key in reserved or extension_field(definitions, record)['audience'] != 'hidden':
                raise ValueError(f'扩展冲突或公开：{key}')
            state['extensions'][key] = record
    return Card.model_validate(data), state


def apply(state, edits):
    player = setting.story(state['story_id']).initial_control
    person = state['characters'][player]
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
    if person['extensions'].keys() & edits['extensions'].keys():
        raise ValueError('初始扩展冲突')
    person['extensions'].update(deepcopy(edits['extensions']))
