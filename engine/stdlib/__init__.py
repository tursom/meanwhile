"""标准库装配入口：决定一条故事线能用哪些定义。

开档时，setting.type_definitions 先取故事的显式清单，否则沿用世界的清单。
读档时，contracts.for_registry 从节点的 definitions.stdlib 取回模块和版本。
两条路径共用 select，让同一组模块得到相同的契约缓存键。

每个领域在同名文件中导出 MODULE。catalogue 只装配原生快照契约；
packages 把各模块的 build 交给普通类型包注册流程。新增组件可参考 production.py。
"""

from copy import deepcopy
from functools import cache
from importlib import import_module

from .declarations import StandardModule


# MODULES 同时是允许选择的名称和外部包不能占用的命名空间。
# 默认启用身体与性/亲密内容模块；旧存档固定原清单，不随 DEFAULT 自动扩充。
DEFAULT = ('anatomy', 'biology', 'cognition', 'devices', 'economy', 'equipment', 'exposure',
           'fluids', 'inventory', 'intimacy', 'perception', 'physiology', 'play', 'psychology',
           'reproduction', 'sexuality', 'social', 'spatial')
MODULES = (*DEFAULT, 'body', 'environment', 'organization', 'progression', 'production')
# 当前各标准库包共用的声明版本，独立于 core.VERSION 所表示的快照格式版本。
VERSION = '1.0.0'
REWRITE_GROUPS = frozenset(('constraints', 'quantities', 'transforms', 'ledgers', 'scheduled', 'projections'))


@cache
def module(name):
    """只导入受信任的标准库文件，不将故事或包提供的任意字符串当作导入路径。"""
    if name not in MODULES:
        raise ValueError(f'未知标准库模块：{name}')
    spec = import_module(f'.{name}', __name__).MODULE
    if not isinstance(spec, StandardModule) or any(not ref.startswith(name + '.') for ref in spec.capabilities):
        raise ValueError(f'无效标准库模块或能力名：{name}')
    if not isinstance(spec.actions, dict) or any(
            not isinstance(key, str) or not key.startswith(name + '.') or not callable(value)
            for key, value in spec.actions.items()):
        raise ValueError(f'无效标准库动作：{name}')
    if not isinstance(spec.rewrites, dict) or spec.rewrites.keys() - REWRITE_GROUPS:
        raise ValueError(f'无效标准库重写声明：{name}')
    if spec.time is not None and not callable(spec.time):
        raise ValueError(f'无效标准库时间行为：{name}')
    for group, entries in spec.rewrites.items():
        if group == 'scheduled':
            if not isinstance(entries, (list, tuple)) or any(
                    not isinstance(key, str) or not key.startswith(name + '.') for key in entries):
                raise ValueError(f'无效标准库调度声明：{name}')
        elif not isinstance(entries, dict) or any(
                not isinstance(key, str) or not key.startswith(name + '.') for key in entries):
            raise ValueError(f'无效标准库重写声明：{name}.{group}')
    return spec


def actions(names):
    """合并已选模块自带的标准领域动作，动作名沿用模块命名空间。"""
    return dict(_actions(tuple(names)))


@cache
def _actions(names):
    result = {}
    for name in names:
        for key, handler in module(name).actions.items():
            if key in result:
                raise ValueError(f'标准库动作重名：{key}')
            result[key] = handler
    return result


def rewrites(names):
    """合并已选模块自带的关系约束与声明式变换。"""
    return deepcopy(_rewrites(tuple(names)))


@cache
def _rewrites(names):
    from action_contract import Rewrites

    merged = {group: ([] if group == 'scheduled' else {}) for group in REWRITE_GROUPS}
    for name in names:
        for group, entries in module(name).rewrites.items():
            if group == 'scheduled':
                merged[group].extend(deepcopy(entries))
            else:
                overlap = merged[group].keys() & entries.keys()
                if overlap:
                    raise ValueError(f'标准库重写重名：{sorted(overlap)}')
                merged[group].update(deepcopy(entries))
    return Rewrites.model_validate(merged).model_dump()


def capabilities(names):
    for name in names:
        yield from module(name).capabilities.items()


def settle_time(state, minutes, effects=()):
    """按实际经过分钟结算已选标准模块的时间行为，返回写入字段集合。"""
    edits = {}
    for name in pinned(state['definitions']):
        handler = module(name).time
        if handler is None:
            continue
        for owner, components in handler(state, minutes).items():
            for component, patch in components.items():
                target = edits.setdefault(owner, {}).setdefault(component, {})
                overlap = target.keys() & patch.keys()
                if overlap:
                    raise ValueError(f'标准库时间结算字段重复：{owner} {component}.{sorted(overlap)}')
                target.update(patch)
    if not edits:
        return set()
    import type_modules
    writes = {(owner, f'{component}.{alias}') for owner, components in edits.items()
              for component, patch in components.items() for alias in patch}
    claimed = {(row['actor'], row['field']) for row in effects}
    if overlap := writes & claimed:
        owner, field = sorted(overlap)[0]
        raise ValueError(f'标准库时间结算与规则包重复写入：{owner}.{field}')
    type_modules.apply_components(state, edits, [])
    return writes


@cache
def known_actor_fields():
    """规则引用未启用的字段时，区分已关闭的能力和写错的字段名。"""
    return frozenset(key for _, cap in capabilities(MODULES) for key in cap.fields)


def select(names):
    """校验显式依赖并返回排序后的元组。None 选默认模块，[] 只保留 core 和 std。

    例如 ['perception'] 缺少 spatial，直接报错，不替作者扩大可用模块范围。
    """
    if names is None:
        names = DEFAULT
    if not isinstance(names, (tuple, list)) or any(not isinstance(k, str) for k in names):
        raise ValueError('标准库模块须为名称列表')
    if len(names) != len(set(names)):
        raise ValueError('标准库模块重复')
    unknown = set(names) - set(MODULES)
    if unknown:
        raise ValueError(f'未知标准库模块：{sorted(unknown)}')
    for name in names:
        missing = module(name).requires - set(names)
        if missing:
            raise ValueError(f'标准库 {name} 缺少依赖：{sorted(missing)}')
    return tuple(sorted(names))


def pinned(definitions):
    """从存档读清单。缺少清单或版本不符时拒绝读取，不能回退到当前默认配置。"""
    if not isinstance(definitions, dict) or not isinstance(definitions.get('stdlib'), dict):
        raise ValueError('definitions 缺少标准库清单')
    manifest = definitions['stdlib']
    if any(version != VERSION for version in manifest.values()):
        raise ValueError('不支持的标准库模块版本')
    return select(list(manifest))


def packages(names):
    """由装配器统一指定包名与版本，未选择的组件不会构建。"""
    from type_system.sdk import Module
    for name in names:
        build = module(name).build
        if build is not None:
            package = Module(name, VERSION)
            build(package)
            yield package.compile()


def _merge(table, additions, owner):
    duplicates = table.keys() & additions.keys()
    if duplicates:
        raise ValueError(f'{owner} 重复声明：{sorted(duplicates)}')
    table.update(deepcopy(additions))


def catalogue(names):
    """将 select 返回的模块组合成 Contracts 所需的类型与属性目录。"""
    from core import TYPES, VERSION as schema_version
    from . import std

    # 下文会改写嵌套的 fields、joins 和 readonly。浅拷贝会让先编译的世界
    # 把自己的字段留给下一次编译，例如让无地图世界也接受 scene。
    types = deepcopy(TYPES)
    _merge(types, std.TYPES, 'std')
    properties = {}
    actor = types['core.Character']
    # 这里取所有可用能力的字段并集。每个实例只初始化自身原型选择的子集。
    for name in names:
        spec = module(name)
        _merge(types, spec.types, name)
        _merge(properties, spec.properties, name)
        _merge(properties, spec.actor_properties, name)
        for ref, cap in spec.capabilities.items():
            _merge(actor['fields'], {key: kind for key, (kind, _) in cap.fields.items()}, ref)
        _merge(actor['properties'], std.bindings(spec.actor_properties), name)
        _merge(actor['joins'], spec.joins, name)
        actor['readonly'].extend(spec.readonly)
        for owner, fields in spec.overrides.items():
            for key, declaration in fields.items():
                slot = TYPES.get(owner, {}).get('fields', {}).get(key)
                if (slot not in ('core.EmptyMap', 'core.EmptyList', 'Optional<core.Absent>') or
                        types[owner]['fields'][key] != slot):
                    raise ValueError(f'{name} 不能覆盖字段 {owner}.{key}')
                types[owner]['fields'][key] = declaration
    return {'version': schema_version, 'types': types, 'properties': properties}
