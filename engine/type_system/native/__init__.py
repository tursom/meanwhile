"""Trusted engine declarations. Only the compiled catalogue uses short names."""

from . import biology, characters, items, psychology, snapshot, social, spatial, std


def _assemble():
    types = {}
    namespaces = {}
    for namespace, module in (('std', std), ('spatial', spatial), ('biology', biology),
                              ('psychology', psychology), ('social', social), ('core', characters),
                              ('core', items), ('core', snapshot)):
        for name, spec in module.TYPES.items():
            if name in types:
                raise ValueError(f'重复的原生类型：{name}')
            types[name] = spec
            namespaces[name] = namespace
    return {'version': 6, 'types': types}, namespaces


CATALOGUE, NAMESPACES = _assemble()
