"""Bounded, typed registry policy expressions. No dynamic paths or host callbacks."""
import hashlib
import json
import operator
import re

IR = 'meanwhile.registry.policy/1'
DEFAULT = {
    'ir': IR, 'id': 'site.default', 'version': '1.0.0', 'default': 'deny',
    'rules': [
        {'id': 'submit', 'actions': ['upload'], 'when': {'get': 'actor.authenticated'},
         'decision': 'allow', 'reason': 'authenticated'},
        {'id': 'list', 'actions': ['publish'], 'when': {'get': 'site.listed'},
         'decision': 'allow', 'reason': 'listed'},
    ],
}
SYNC = {'sync_in', 'sync_out'}
ACTIONS = SYNC | {'upload', 'publish'}
FIELDS = {
    'package.id': (str, ACTIONS), 'package.version': (str, ACTIONS),
    'release.digest': (str, ACTIONS), 'release.bytes': (int, ACTIONS),
    'actor.authenticated': (bool, {'upload'}), 'peer.id': (str, SYNC), 'peer.trusted': (bool, SYNC),
    'signature.trusted': (bool, ACTIONS), 'review.accepted': (bool, ACTIONS),
    'dependencies.approved': (bool, ACTIONS), 'site.listed': (bool, ACTIONS),
}
OPS = {'eq': operator.eq, 'ne': operator.ne, 'lt': operator.lt, 'le': operator.le,
       'gt': operator.gt, 'ge': operator.ge, 'and': operator.and_, 'or': operator.or_, 'not': operator.not_}
PRIORITY = ('deny', 'review', 'allow')
CODE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,95}')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def check(valid, reason):
    if not valid:
        raise ValueError(reason)


def exact(value, keys):
    check(type(value) is dict and value.keys() == keys, '缺少字段或含未知字段')


def scalar(value):
    if type(value) is str:
        check(len(value) <= 256 and '\0' not in value, '无效文本')
    elif type(value) is int:
        check(0 <= value <= 2**53 - 1, '整数超出范围')
    else:
        check(type(value) is bool, '仅接受布尔、整数和文本')
    return type(value)


def validate_facts(action, facts):
    check(type(action) is str and action in ACTIONS and type(facts) is dict, '无效动作或事实')
    for key, value in facts.items():
        check(key in FIELDS and action in FIELDS[key][1] and scalar(value) is FIELDS[key][0], '事实类型或作用域错误')


def validate(doc):
    exact(doc, {'ir', 'id', 'version', 'default', 'rules'})
    check(doc['ir'] == IR and doc['default'] == 'deny', '不支持的 IR 或默认决策')
    check(type(doc['rules']) is list and len(doc['rules']) <= 64, '最多 64 条规则')
    count = 0

    def expression(node, actions, depth=1):
        nonlocal count
        count += 1
        check(count <= 1024 and depth <= 16, '表达式超出节点或深度预算')
        if type(node) is not dict:
            return scalar(node)
        if 'get' in node:
            exact(node, {'get'})
            key = node['get']
            check(type(key) is str and key in FIELDS and actions <= FIELDS[key][1], '无效事实或动作范围')
            return FIELDS[key][0]
        exact(node, {'op', 'args'})
        op, args = node['op'], node['args']
        check(type(op) is str and op in OPS, '未知运算符')
        check(type(args) is list and len(args) == (1 if op == 'not' else 2), '参数数量错误')
        types = {expression(arg, actions, depth + 1) for arg in args}
        if op in ('eq', 'ne'):
            check(len(types) == 1, '比较类型不一致')
        else:
            check(types == ({bool} if op in ('not', 'and', 'or') else {int}), '操作数类型错误')
        return bool

    seen = set()
    for rule in doc['rules']:
        exact(rule, {'id', 'actions', 'when', 'decision', 'reason'})
        actions = rule['actions']
        check(type(actions) is list and actions and all(type(a) is str and a in ACTIONS for a in actions)
              and len(set(actions)) == len(actions), '无效或重复动作')
        check(rule['decision'] in PRIORITY and (rule['decision'] != 'review' or set(actions) <= {'upload', 'sync_in'}),
              '无效决策或非入站待审')
        for code in (rule['id'], rule['reason']):
            check(type(code) is str and CODE.fullmatch(code), '无效规则 ID 或原因码')
        check(rule['id'] not in seen, '规则 ID 重复')
        seen.add(rule['id'])
        check(expression(rule['when'], set(actions)) is bool, '条件须为布尔值')
    for code in (doc['id'], doc['version']):
        check(type(code) is str and CODE.fullmatch(code), '无效策略 ID 或版本')
    check(len(canonical(doc)) <= 48 * 1024, '策略超过 48 KiB')


def evaluate(doc, action, facts):
    """Run a validated snapshot. Evaluate both operands even when one determines the result."""
    def read(node):
        if type(node) is not dict:
            return node
        if 'get' in node:
            return facts[node['get']]
        return OPS[node['op']](*(read(arg) for arg in node['args']))

    try:
        validate_facts(action, facts)
        matches = [{k: r[k] for k in ('id', 'reason', 'decision')} for r in doc['rules']
                   if action in r['actions'] and read(r['when'])]
    except (KeyError, TypeError, ValueError, RecursionError, ArithmeticError):
        return {'decision': 'deny', 'reason': 'evaluation_failed', 'matches': []}
    matches.sort(key=lambda r: (PRIORITY.index(r['decision']), r['id']))
    winner = matches[0] if matches else {'decision': 'deny', 'reason': 'no_match'}
    return {'decision': winner['decision'], 'reason': winner['reason'], 'matches': matches}
