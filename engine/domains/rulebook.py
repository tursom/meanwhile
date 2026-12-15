"""Single source contract for core.RuleSet and its lowering to local adjustments."""
from dataclasses import dataclass, field
import re
from graphlib import TopologicalSorter

from compiler import canonical
from compiler.adjustments import Adjustment, Builder


IR = 'story.rules/2'
CHARACTER = 'core.Character'
ID = r'^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$'
VERSION = r'^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$'
LIMIT = 2**53 - 1
MAX_PACKS, MAX_RULES, MAX_EFFECTS = 16, 32, 8
MAX_BYTES, MAX_DEPTH, MAX_NODES = 131072, 16, 2048
MAX_GRAPH_WORK, MAX_GRAPH_CHANGES = 65536, 4096
# Mirror registry.Qualified, lifecycle.Key and native graph types without importing the engine.
QUALIFIED = r'^[a-z][a-z0-9_]*\.[a-zA-Z][a-zA-Z0-9_]*$'
PROPERTY = r'^[a-z][a-z0-9_-]{0,47}$'
ALIAS = r'^[a-z][a-z0-9_]{0,47}$'
NATIVE_TYPES = {CHARACTER, 'core.Item', 'core.Scene', 'core.Facility', 'core.Event', 'core.LocatedIn',
                'core.PartOf', 'core.Passage', 'core.Carries', 'core.Placed', 'core.Feelings', 'core.Gaze',
                'core.Participated', 'core.Witnessed'}
# Numeric character paths bind to registered properties at settlement, never raw JSON slots.
NATIVE = r'^(?!posture(?:\.|$))[a-z][a-z0-9_]{0,47}(?:\.(?!(?:current|capacity)(?:\.|$))[a-z][a-z0-9_]{0,47}){0,7}$'
READS = {'event.minutes': 'int', 'person.posture': 'str', 'room.temperature': 'int', 'room.humidity': 'int'}
OPS = {'add', 'sub', 'mul', 'min', 'max', 'lt', 'le', 'gt', 'ge', 'and', 'or', 'not', 'eq', 'ne'}
LOWER = {'le': 'lte', 'ge': 'gte', 'ne': 'eq'}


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
    _check(type(name) is str and len(name) <= 81 and re.fullmatch(QUALIFIED, name),
           '规则选择器需要带命名空间的类型')
    _check(kind == 'component' or (kind in ('node', 'edge') and name not in NATIVE_TYPES),
           '规则只能选择明确的组件、自定义节点或边类型')
    return {'kind': kind, 'type': name}


def property_key(name, *, component=False):
    _check(type(name) is str and re.fullmatch(ALIAS if component else PROPERTY, name), '无效的图属性名或组件别名')
    return name


def native_path(name):
    _check(type(name) is str and re.fullmatch(NATIVE, name), '无效的人物属性路径')
    return name


@dataclass
class Selection:
    """One symbol table and one combined program per exact selector across packs."""
    kind: str
    name: str
    properties: dict[str, str] = field(default_factory=dict)
    inputs: dict[str, str] = field(default_factory=dict)
    symbols: dict[str, int] = field(default_factory=dict)
    writes: set[str] = field(default_factory=set)
    effects: list[Adjustment] = field(default_factory=list)
    cost: int = 0

    def prop(self, key, *, write=False):
        if self.kind == 'character':
            native_path(key if write or type(key) is not str else key.removesuffix('.capacity'))
        else:
            property_key(key, component=self.kind == 'component')
        if write:
            self.writes.add(key)
        return self.properties.setdefault(key, f'p{len(self.properties)}')

    def read(self, path):
        _check(type(path) is str, '规则字段必须为字符串')
        if path == 'event.minutes' or (self.kind == 'character' and path in READS):
            return self.inputs.setdefault(path, f'i{len(self.inputs)}')
        prefix = 'person.' if self.kind == 'character' else 'properties.'
        _check(path.startswith(prefix), f'不允许读取规则字段 {path}')
        return self.prop(path[len(prefix):])

    def block(self, source, expected, path):
        builder = Builder(path)

        def lower(expr, depth):
            self.cost += 1
            _check(depth <= MAX_DEPTH and self.cost - start <= MAX_NODES, '规则表达式过深或过大')
            if type(expr) in (int, bool):
                _check(abs(expr) <= LIMIT, '规则整数越界')
                return expr, False
            # Equality-only symbols have a disjoint source type. Code zero is reserved
            # for a known posture not appearing as a literal in this selection.
            if type(expr) is str:
                _check(len(expr) <= 64 and expr.isascii(), '规则字符串须为至多 64 个 ASCII 字符')
                return self.symbols.setdefault(expr, len(self.symbols) + 1), True
            if type(expr) is dict and 'get' in expr:
                _keys(expr, 'get')
                local = self.read(expr['get'])
                return builder.input(local), expr['get'] == 'person.posture'
            _keys(expr, 'op', 'args')
            op, args = expr['op'], expr['args']
            _check(type(op) is str and op in OPS, '未知规则运算符')
            _check(type(args) is list and len(args) == (1 if op == 'not' else 2), f'{op} 参数数量错误')
            nodes, symbols = zip(*(lower(arg, depth + 1) for arg in args))
            _check(not any(symbols) or (op in ('eq', 'ne') and all(symbols)), '字符串只能同类型判等')
            result = builder.emit(LOWER.get(op, op), list(nodes))
            if op == 'ne':
                result = builder.emit('not', [result])
            return result, False

        start = self.cost
        result, symbol = lower(source, 1)
        _check(not symbol, '规则条件或增量不能是字符串')
        return builder.finish(result, expected)


def _compile_rule(rule, selections, path):
    _keys(rule, 'id', 'on', 'select', 'effects')
    identifier(rule['id'])
    _check(rule['on'] == 'time_elapsed', '未知触发器')
    select = rule['select']
    if select == CHARACTER:
        kind, name = 'character', CHARACTER
    else:
        _keys(select, 'kind', 'type')
        kind, name = select['kind'], select['type']
        graph_selector(kind, name)
    plan = selections.setdefault((kind, name), Selection(kind, name))
    effects = rule['effects']
    _check(type(effects) is list and 1 <= len(effects) <= MAX_EFFECTS, '规则效果数量越界')
    start = plan.cost
    for index, effect in enumerate(effects):
        _keys(effect, 'op', 'field', 'when', 'value')
        _check(effect['op'] == 'adjust', '无效的规则效果')
        at = f'{path}/effects/{index}'
        target = plan.prop(effect['field'], write=True)
        guard = plan.block(effect['when'], bool, at + '/when')
        delta = plan.block(effect['value'], int, at + '/value')
        plan.effects.append(Adjustment(target, guard, delta))
    return plan.cost - start


def _compile_pack(pack, selections):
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
    for index, rule in enumerate(rules):
        budget -= _compile_rule(rule, selections, f'/rules/{index}')
        _check(budget >= 0, '规则表达式过深或过大')
        key = rule['id']
        _check(key not in seen, f'规则 ID 重复：{key}')
        seen.add(key)
    _check(len(canonical.canonical_bytes(pack)) <= MAX_BYTES, '规则包文件过大')


def validate_pack(pack):
    _compile_pack(pack, {})
    return pack


def compile_bundle(packs):
    _check(type(packs) is list and len(packs) <= MAX_PACKS, '规则包数量越界')
    selections = {}
    for pack in packs:
        _compile_pack(pack, selections)
    versions = {p['id']: p['version'] for p in packs}
    _check(len(versions) == len(packs), '规则包 ID 重复')
    for pack in packs:
        for key, version in pack['requires'].items():
            _check(versions.get(key) == version, f"{pack['id']} 需要 {key}@{version}")
    TopologicalSorter({p['id']: p['requires'] for p in packs}).prepare()
    return tuple(selections.values())


def validate_bundle(packs):
    compile_bundle(packs)
    return sorted(packs, key=lambda p: p['id'])


def manifest(packs):
    return [{'id': p['id'], 'version': p['version'], 'sha256': canonical.digest(p).removeprefix('sha256:')}
            for p in packs]


def parse(raw):
    _check(len(raw) <= MAX_BYTES, '规则包文件过大')
    return validate_pack(canonical.loads(raw))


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
            record(op={'enum': sorted(OPS - {'not'})}, args=array(expr, 2, 2))]}
        effect = record(op={'const': 'adjust'}, field=field, when=expr, value=expr)
        return record(id=name, on={'const': 'time_elapsed'}, select=select, effects=array(effect, MAX_EFFECTS))

    def property_rule(key, select, pattern):
        reads = {'type': 'string', 'anyOf': [{'const': 'event.minutes'}, {'pattern': r'^properties\.' + pattern[1:]}]}
        return rule(key, select, {'type': 'string', 'pattern': pattern}, reads)

    graph = record(kind={'enum': ['node', 'edge']}, type={'type': 'string', 'pattern': QUALIFIED,
                   'maxLength': 81, 'not': {'enum': sorted(NATIVE_TYPES)}})
    component = record(kind={'const': 'component'}, type={'type': 'string', 'pattern': QUALIFIED, 'maxLength': 81})
    reads = {'type': 'string', 'anyOf': [{'enum': sorted(READS)},
                                        {'pattern': r'^person\.' + NATIVE[1:-1] + r'(?:\.capacity)?$'}]}
    rules = {'oneOf': [rule('expr', {'const': CHARACTER}, {'type': 'string', 'pattern': NATIVE}, reads),
                       property_rule('graphExpr', graph, PROPERTY), property_rule('componentExpr', component, ALIAS)]}
    deps = {'type': 'object', 'propertyNames': name, 'additionalProperties': version, 'maxProperties': MAX_PACKS - 1}
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$defs': defs,
            **record(ir={'const': IR}, id=name, version=version, requires=deps, rules=array(rules, MAX_RULES))}
