"""Declarative story.types/1 builder shared by the standard library and package authors."""

import json
from pathlib import Path

from .registry import GROUPS, Package


class Module:
    def __init__(self, name, version, *, requires=None):
        self.name = name
        self.version = version
        self.requires = requires or {}
        self.definitions = {group: {} for group in (*GROUPS, 'structs')}
        self.archetypes = {}

    def _add(self, group, name, **definition):
        key = f'{self.name}.{name}'
        if key in self.archetypes or any(key in table for table in self.definitions.values()):
            raise ValueError(f'重复定义：{key}')
        table = self.archetypes if group == 'archetypes' else self.definitions[group]
        table[key] = definition
        return key

    def define(self, name, base, **constraints):
        return self._add('types', name, base=base, **constraints)

    def property(self, name, type_id, label, **metadata):
        return self._add('properties', name, type=type_id, label=label, **metadata)

    def struct(self, name, /, **properties):
        """Bind aliases to property or struct IDs. Nested aliases expand with '_' at install."""
        return self._add('structs', name, properties=properties)

    def component(self, name, **properties):
        return self._add('components', name, properties=properties)

    def node(self, name, *, role=None, slots=None, **properties):
        # Qualified strings remain valid property bindings under the old aliases.
        if isinstance(role, str) and '.' in role:
            properties['role'], role = role, None
        if isinstance(slots, str):
            properties['slots'], slots = slots, None
        return self._add('nodes', name, properties=properties, role=role, slots={} if slots is None else slots)

    def archetype(self, name, *, capabilities=(), components=None, slots=None):
        return self._add('archetypes', name, capabilities=list(capabilities), components=components or {},
                         slots={} if slots is None else slots)

    def edge(self, name, source, target, *, properties=None, unique=True, allow_self=False):
        return self._add('edges', name, properties=properties or {}, source=source, target=target,
                         unique=unique, allow_self=allow_self)

    def compile(self, path=None):
        package = Package(ir='story.types/1', id=self.name, version=self.version,
                          requires=self.requires, definitions=self.definitions, archetypes=self.archetypes)
        ir = package.model_dump(mode='json', exclude_none=True)
        if path is not None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(ir, ensure_ascii=False, sort_keys=True, indent=2) + '\n', encoding='utf-8')
        return ir
