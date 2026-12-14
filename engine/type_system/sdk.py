"""Authoring helpers for story.types/1. Never imported by the runtime."""

import json
from pathlib import Path

from .registry import GROUPS, Package


class Module:
    def __init__(self, name, version, *, requires=None):
        self.name = name
        self.version = version
        self.requires = requires or {}
        self.definitions = {group: {} for group in GROUPS}

    def _add(self, group, name, **definition):
        key = f'{self.name}.{name}'
        if any(key in table for table in self.definitions.values()):
            raise ValueError(f'重复定义：{key}')
        self.definitions[group][key] = definition
        return key

    def define(self, name, base, **constraints):
        return self._add('types', name, base=base, **constraints)

    def property(self, name, type_id, label, **metadata):
        return self._add('properties', name, type=type_id, label=label, **metadata)

    def component(self, name, **properties):
        return self._add('components', name, properties=properties)

    def node(self, name, **properties):
        return self._add('nodes', name, properties=properties)

    def edge(self, name, source, target, *, properties=None, unique=True, allow_self=False):
        return self._add('edges', name, properties=properties or {}, source=source, target=target,
                         unique=unique, allow_self=allow_self)

    def compile(self, path=None):
        package = Package(ir='story.types/1', id=self.name, version=self.version,
                          requires=self.requires, definitions=self.definitions)
        ir = package.model_dump(mode='json', exclude_none=True)
        if path is not None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(ir, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')
        return ir
