"""Story Rules v1: portable JSON contract. No engine, SDK or third-party imports."""
import json
import re
from graphlib import TopologicalSorter


IR = 'story.rules/1'
ID = r'^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$'
VERSION = r'^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
LIMIT = 2**53 - 1
MAX_PACKS, MAX_RULES, MAX_EFFECTS = 16, 32, 8
MAX_BYTES, MAX_DEPTH, MAX_NODES = 131072, 16, 2048
TARGETS = ('body.stamina.current', 'body.satiety', 'body.hydration', 'body.sleepiness', 'body.thermal_comfort')
READS = {'person.' + field: 'int' for field in TARGETS}
READS.update({'event.minutes': 'int', 'person.body.stamina.capacity': 'int', 'person.posture': 'str',
              'room.temperature': 'int', 'room.humidity': 'int'})
# (operand type, result type); equality is homogeneous but polymorphic.
OPS = {name: ('int', 'int') for name in ('add', 'sub', 'mul', 'min', 'max')}
OPS.update({name: ('int', 'bool') for name in ('lt', 'le', 'gt', 'ge')})
OPS.update({name: ('bool', 'bool') for name in ('and', 'or', 'not')})
OPS.update({'eq': (None, 'bool'), 'ne': (None, 'bool')})


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _keys(obj, *names):
    _check(type(obj) is dict and obj.keys() == set(names), f'规则对象必须且只能包含 {names}')


def identifier(value):
    _check(type(value) is str and len(value) <= 64 and re.fullmatch(ID, value), '无效的规则标识符')
    return value


def _version(value):
    _check(type(value) is str and len(value) <= 32 and re.fullmatch(VERSION, value), '规则版本须为 x.y.z')


def _expr(expr, depth, budget):
    budget[0] -= 1
    _check(depth <= MAX_DEPTH and budget[0] >= 0, '规则表达式过深或过大')
    if type(expr) is bool:
        return 'bool'
    if type(expr) is int:
        _check(abs(expr) <= LIMIT, '规则整数越界')
        return 'int'
    if type(expr) is str:
        _check(len(expr) <= 64 and expr.isascii(), '规则字符串须为至多 64 个 ASCII 字符')
        return 'str'
    if type(expr) is dict and 'get' in expr:
        _keys(expr, 'get')
        path = expr['get']
        _check(type(path) is str and path in READS, f'不允许读取规则字段 {path}')
        return READS[path]
    _keys(expr, 'op', 'args')
    op, args = expr['op'], expr['args']
    _check(type(op) is str and op in OPS, '未知规则运算符')
    _check(type(args) is list and len(args) == (1 if op == 'not' else 2), f'{op} 参数数量错误')
    operand, result = OPS[op]
    types = [_expr(arg, depth + 1, budget) for arg in args]
    _check(all(t == (operand or types[0]) for t in types), f'{op} 参数类型错误')
    return result


def validate_pack(pack):
    _keys(pack, 'ir', 'id', 'version', 'requires', 'rules')
    _check(pack['ir'] == IR, '不支持的规则 IR 版本')
    identifier(pack['id'])
    _version(pack['version'])
    deps = pack['requires']
    _check(type(deps) is dict and len(deps) < MAX_PACKS and pack['id'] not in deps, '规则包依赖无效')
    for key, version in deps.items():
        identifier(key)
        _version(version)
    rules = pack['rules']
    _check(type(rules) is list and 1 <= len(rules) <= MAX_RULES, '规则数量越界')
    seen, budget = set(), [MAX_NODES]
    for rule in rules:
        _keys(rule, 'id', 'on', 'select', 'effects')
        key = identifier(rule['id'])
        _check(key not in seen, f'规则 ID 重复：{key}')
        seen.add(key)
        _check(rule['on'] == 'time_elapsed' and rule['select'] == 'Character', '未知触发器或选择器')
        effects = rule['effects']
        _check(type(effects) is list and 1 <= len(effects) <= MAX_EFFECTS, '规则效果数量越界')
        for effect in effects:
            _keys(effect, 'op', 'field', 'when', 'value')
            _check(effect['op'] == 'adjust' and effect['field'] in TARGETS, '无效的规则效果或只读字段')
            _check(_expr(effect['when'], 1, budget) == 'bool', '规则条件必须为布尔值')
            _check(_expr(effect['value'], 1, budget) == 'int', '规则增量必须为整数')
    return pack


def validate_bundle(packs):
    _check(type(packs) is list and len(packs) <= MAX_PACKS, '规则包数量越界')
    versions = {validate_pack(p)['id']: p['version'] for p in packs}
    _check(len(versions) == len(packs), '规则包 ID 重复')
    for pack in packs:
        for key, version in pack['requires'].items():
            _check(versions.get(key) == version, f"{pack['id']} 需要 {key}@{version}")
    TopologicalSorter({p['id']: p['requires'] for p in packs}).prepare()
    return sorted(packs, key=lambda p: p['id'])


def _unique(pairs):
    result = dict(pairs)
    _check(len(result) == len(pairs), '规则 JSON 键重复')
    return result


def parse(raw):
    _check(len(raw) <= MAX_BYTES, '规则包文件过大')
    try:
        return validate_pack(json.loads(raw.decode('utf-8'), object_pairs_hook=_unique))
    except RecursionError as exc:
        raise ValueError('规则 JSON 嵌套过深') from exc


def schema():
    """Structural contract. Type inference and cross-record constraints are additional checks."""
    def record(**fields):
        return {'type': 'object', 'additionalProperties': False, 'properties': fields, 'required': list(fields)}

    def array(item, upper, lower=1):
        return {'type': 'array', 'items': item, 'minItems': lower, 'maxItems': upper}

    name = {'type': 'string', 'maxLength': 64, 'pattern': ID}
    version = {'type': 'string', 'maxLength': 32, 'pattern': VERSION}
    expr = {'$ref': '#/$defs/expr'}
    options = [{'type': 'integer', 'minimum': -LIMIT, 'maximum': LIMIT}, {'type': 'boolean'},
               {'type': 'string', 'maxLength': 64, 'pattern': r'^[\x00-\x7f]*$'},
               record(get={'enum': sorted(READS)}),
               record(op={'const': 'not'}, args=array(expr, 1)),
               record(op={'enum': sorted(OPS.keys() - {'not'})}, args=array(expr, 2, 2))]
    effect = record(op={'const': 'adjust'}, field={'enum': list(TARGETS)}, when=expr, value=expr)
    rule = record(id=name, on={'const': 'time_elapsed'}, select={'const': 'Character'},
                  effects=array(effect, MAX_EFFECTS))
    deps = {'type': 'object', 'propertyNames': name, 'additionalProperties': version, 'maxProperties': MAX_PACKS - 1}
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$defs': {'expr': {'anyOf': options}},
            **record(ir={'const': IR}, id=name, version=version, requires=deps, rules=array(rule, MAX_RULES))}
