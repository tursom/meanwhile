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
MAX_GRAPH_WORK, MAX_GRAPH_CHANGES = 65536, 4096
# Mirror worldgraph.Kind, lifecycle.Key and both native namespaces without importing the engine.
QUALIFIED = r'^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$'
GRAPH_TYPE = r'^([A-Z][A-Za-z0-9]{0,47}|' + QUALIFIED[1:-1] + r')$'
PROPERTY = r'^[a-z][a-z0-9_-]{0,47}$'
ALIAS = r'^[a-z][a-z0-9_]{0,47}$'
NATIVE_TYPES = {'Character', 'Item', 'Scene', 'Facility', 'Event', 'LocatedIn', 'PartOf', 'Passage',
                'Carries', 'Placed', 'Feelings', 'Gaze', 'Participated', 'Witnessed'}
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


def graph_selector(kind, name):
    _check(type(name) is str and len(name) <= 81, '无效的规则选择器类型')
    if kind == 'component':
        _check(re.fullmatch(QUALIFIED, name), '组件选择器需要带命名空间的组件类型')
        return {'kind': kind, 'type': name}
    _check(kind in ('node', 'edge') and re.fullmatch(GRAPH_TYPE, name)
           and name not in NATIVE_TYPES, '规则只能选择明确的自定义节点或边类型')
    return {'kind': kind, 'type': name}


def property_key(name, *, component=False):
    _check(type(name) is str and re.fullmatch(ALIAS if component else PROPERTY, name), '无效的图属性名或组件别名')
    return name


def _expr(expr, depth, budget, properties):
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
        if properties is not None:
            if path != 'event.minutes':
                _check(type(path) is str and path.startswith('properties.'), '图和组件规则只能读取自身属性和经过分钟')
                properties.add(property_key(path[len('properties.'):]))
            return 'int'
        _check(type(path) is str and path in READS, f'不允许读取规则字段 {path}')
        return READS[path]
    _keys(expr, 'op', 'args')
    op, args = expr['op'], expr['args']
    _check(type(op) is str and op in OPS, '未知规则运算符')
    _check(type(args) is list and len(args) == (1 if op == 'not' else 2), f'{op} 参数数量错误')
    operand, result = OPS[op]
    types = [_expr(arg, depth + 1, budget, properties) for arg in args]
    _check(all(t == (operand or types[0]) for t in types), f'{op} 参数类型错误')
    return result


def validate_rule(rule):
    """Return local property keys (None for Character) and worst-case expression cost."""
    _keys(rule, 'id', 'on', 'select', 'effects')
    identifier(rule['id'])
    _check(rule['on'] == 'time_elapsed', '未知触发器')
    select = rule['select']
    properties = None
    if select != 'Character':
        _keys(select, 'kind', 'type')
        graph_selector(select['kind'], select['type'])
        properties = set()
    effects = rule['effects']
    _check(type(effects) is list and 1 <= len(effects) <= MAX_EFFECTS, '规则效果数量越界')
    budget = [MAX_NODES]
    for effect in effects:
        _keys(effect, 'op', 'field', 'when', 'value')
        _check(effect['op'] == 'adjust', '无效的规则效果')
        if properties is None:
            _check(effect['field'] in TARGETS, '只读或未知的人物字段')
        else:
            properties.add(property_key(effect['field']))
        _check(_expr(effect['when'], 1, budget, properties) == 'bool', '规则条件必须为布尔值')
        _check(_expr(effect['value'], 1, budget, properties) == 'int', '规则增量必须为整数')
    if properties is not None and select['kind'] == 'component':
        for key in properties:
            property_key(key, component=True)
    return properties, MAX_NODES - budget[0]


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
    seen, budget = set(), MAX_NODES
    for rule in rules:
        _, cost = validate_rule(rule)
        budget -= cost
        _check(budget >= 0, '规则表达式过深或过大')
        key = rule['id']
        _check(key not in seen, f'规则 ID 重复：{key}')
        seen.add(key)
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
    defs = {}

    def rule(key, select, field, reads):
        expr = {'$ref': '#/$defs/' + key}
        defs[key] = {'anyOf': [
            {'type': 'integer', 'minimum': -LIMIT, 'maximum': LIMIT}, {'type': 'boolean'},
            {'type': 'string', 'maxLength': 64, 'pattern': r'^[\x00-\x7f]*$'}, record(get=reads),
            record(op={'const': 'not'}, args=array(expr, 1)),
            record(op={'enum': sorted(OPS.keys() - {'not'})}, args=array(expr, 2, 2))]}
        effect = record(op={'const': 'adjust'}, field=field, when=expr, value=expr)
        return record(id=name, on={'const': 'time_elapsed'}, select=select, effects=array(effect, MAX_EFFECTS))

    def property_rule(key, select, pattern):
        reads = {'type': 'string', 'anyOf': [{'const': 'event.minutes'}, {'pattern': r'^properties\.' + pattern[1:]}]}
        return rule(key, select, {'type': 'string', 'pattern': pattern}, reads)

    graph = record(kind={'enum': ['node', 'edge']}, type={'type': 'string', 'pattern': GRAPH_TYPE,
                   'maxLength': 81, 'not': {'enum': sorted(NATIVE_TYPES)}})
    component = record(kind={'const': 'component'}, type={'type': 'string', 'pattern': QUALIFIED, 'maxLength': 81})
    rules = {'oneOf': [rule('expr', {'const': 'Character'}, {'enum': list(TARGETS)}, {'enum': sorted(READS)}),
                       property_rule('graphExpr', graph, PROPERTY), property_rule('componentExpr', component, ALIAS)]}
    deps = {'type': 'object', 'propertyNames': name, 'additionalProperties': version, 'maxProperties': MAX_PACKS - 1}
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$defs': defs,
            **record(ir={'const': IR}, id=name, version=version, requires=deps, rules=array(rules, MAX_RULES))}
