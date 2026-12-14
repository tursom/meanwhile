from stdlib.std import enum, reference, struct


TYPES = {
    'core.CharacterRef': reference('characters'),
    'core.Character': struct({
        'profile': 'core.CharacterProfile',
        'archetype': 'core.Text',
        'capabilities': 'List<core.Text>',
        'extensions': 'core.Extensions',
    }, readonly=['profile', 'archetype', 'capabilities']),
    'core.VisitMode': enum('guest', 'travel'),
    'core.Visitor': struct({
        'card': 'core.Text',
        'mode': 'core.VisitMode',
        'source_slot': 'core.Text',
        'source_node': 'std.Count',
        'source_story': 'core.Text',
        'source_world': 'core.Text',
        'source_instance': 'core.Text',
        'source_origin': 'core.Text',
        'memories': 'List<core.Text>',
        'brought_items': 'List<core.ItemRef>',
        'keep_memories': 'core.Boolean',
        'keep_relationship': 'core.Boolean',
    }),
}
