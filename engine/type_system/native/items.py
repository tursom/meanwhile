from .std import struct


TYPES = {
    'ItemRef': {'type': 'Reference', 'target': 'items'},
    'Item': struct({
        'name': 'Text',
        'lifecycle': 'Optional<EntityLife>',
        'location': 'Optional<Placement>',
        'temperature': 'Optional<Integer>',
        'extensions': 'Extensions',
    }),
}
