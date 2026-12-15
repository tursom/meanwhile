"""Add type declarations to a working copy of a branch without activating package systems."""

from typing import Literal

from pydantic import Field

import resource_catalog
import resource_runtime
import type_modules
from contracts import Strict
from type_system.registry import DECLARATIONS, Namespace, TypeRegistry, digest


class InstallTypes(Strict):
    op: Literal['install_types']
    packages: list[Namespace] = Field(min_length=1, max_length=32)


def install(state, op):
    names = InstallTypes.model_validate(op).packages
    if len(set(names)) != len(names):
        raise ValueError('请勿重复选择类型包')
    definitions = state['definitions']
    installed = {k: v['version'] for k, v in definitions['modules'].items()}
    installed.update(definitions['stdlib'])
    if duplicates := installed.keys() & set(names):
        raise ValueError(f'类型包已安装，不支持覆盖：{sorted(duplicates)}')

    # Manifest dependencies resolve resource references. Only the IR dependency
    # closure contributes declarations, never actions, rules, views or story data.
    available = {}
    selected = {}
    pending = list(names)
    while pending:
        if len(selected.keys() | set(pending)) > 128:
            raise ValueError('类型包依赖超过 128 个')
        missing = sorted(set(pending) - available.keys())
        if missing:
            catalog = resource_catalog.load(missing)
            available.update((p.id, p) for p in resource_runtime.type_packages(catalog))
        batch, pending = pending, []
        for name in batch:
            if name in selected:
                continue
            if name not in available:
                raise ValueError(f'{name} 不含类型包或原型声明')
            package = selected[name] = available[name]
            for dep, version in package.requires.items():
                if dep not in installed:
                    pending.append(dep)
                elif installed[dep] != version:
                    raise ValueError(f'{name} 需要 {dep} {version}，本档已锁定 {installed[dep]}')
    TypeRegistry(definitions).install(list(selected.values()))
    type_modules.install_graph(state)
    # Keep this separate from fully loaded packages. The digest also binds
    # the approval to the precise IR used to compile the new declarations.
    catalog = state.get('resources', {}).get('catalog')
    if not isinstance(catalog, dict):
        raise ValueError('当前存档没有锁定的资源目录')
    records = catalog.setdefault('type_installs', {})
    for name, package in sorted(selected.items()):
        records[name] = {'version': package.version, 'requires': package.requires,
                         'digest': digest(package.model_dump(mode='json'))}


def added(before, after):
    old = before['definitions']['modules']
    definitions = after['definitions']
    return {name: {'version': definitions['modules'][name]['version'],
                   'declarations': sorted(key for group in DECLARATIONS for key in definitions[group]
                                          if key.startswith(name + '.'))}
            for name in sorted(definitions['modules'].keys() - old.keys())}
