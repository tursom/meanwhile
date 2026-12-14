from .std import struct


TYPES = {
    'core.ItemRef': {'type': 'Reference', 'target': 'items'},
    'core.Item': struct({
        'name': 'core.Text',
        'lifecycle': 'Optional<core.EntityLife>',
        'location': 'Optional<spatial.Placement>',
        'temperature': 'Optional<core.Integer>',
        'extensions': 'core.Extensions',
    }),
}
