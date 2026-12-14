from stdlib.std import reference, struct


TYPES = {
    'core.ItemRef': reference('items'),
    'core.Item': struct({
        'name': 'core.Text',
        'lifecycle': 'Optional<core.EntityLife>',
        'location': 'Optional<core.Absent>',
        'temperature': 'Optional<core.Integer>',
        'extensions': 'core.Extensions',
    }),
}
