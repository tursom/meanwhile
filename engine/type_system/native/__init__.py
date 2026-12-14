"""Trusted engine declarations keyed by their canonical qualified IDs."""

from . import biology, characters, items, psychology, snapshot, social, spatial, std


def _assemble():
    types = {}
    for module in (std, spatial, biology, psychology, social, characters, items, snapshot):
        for name, spec in module.TYPES.items():
            if name in types:
                raise ValueError(f'重复的原生类型：{name}')
            types[name] = spec
    return {'version': 7, 'types': types}


CATALOGUE = _assemble()
