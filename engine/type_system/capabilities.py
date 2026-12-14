"""Actor capability contracts and dependency checks."""

from copy import deepcopy
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Capability:
    # Snapshot field -> (contract, seed). Nested defaults come from the contract.
    fields: dict
    requires: tuple[str, ...] = ()
    # Relative destination in this capability -> path in the immutable source profile.
    initializers: dict[str, str] = field(default_factory=dict)

    def seed(self, profile):
        """Copy defaults once per actor. Missing optional profile fields stay unknown."""
        result = {key: deepcopy(value) for key, (_, value) in self.fields.items()}
        for destination, source in self.initializers.items():
            root, *parts = destination.split('.')
            if root not in result or not all(parts) or not all(source.split('.')):
                raise ValueError(f'能力初始化映射无效：{destination} <- {source}')
            value = profile
            for key in source.split('.'):
                if value is None:
                    break
                if not isinstance(value, dict):
                    raise ValueError(f'能力初始化来源不是对象：{source}')
                value = value.get(key)
            target = result
            *parents, leaf = [root, *parts]
            for key in parents:
                target = target.get(key)
                if not isinstance(target, dict):
                    raise ValueError(f'能力初始化目标不是对象：{destination}')
            target[leaf] = deepcopy(value)
        return result


def _resolve(names, modules=None):
    from stdlib import MODULES, module

    enabled = set(names)
    if len(enabled) != len(names):
        raise ValueError('重复原生能力')
    for name in names:
        namespace = name.partition('.')[0]
        if namespace not in MODULES or name not in module(namespace).capabilities:
            raise ValueError(f'未知原生能力：{name}')
        if modules is not None and namespace not in modules:
            raise ValueError(f'原型所需标准库模块未启用：{namespace}')
        cap = module(namespace).capabilities[name]
        missing = set(cap.requires) - enabled
        if missing:
            raise ValueError(f'{name} 缺少依赖：{sorted(missing)}')
        yield cap


def fields_for(names, modules=None):
    return {key for cap in _resolve(names, modules) for key in cap.fields}


def seed(profile, names):
    return {key: value for cap in _resolve(names) for key, value in cap.seed(profile).items()}
