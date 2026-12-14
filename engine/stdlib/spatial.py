"""Spatial contracts shared by actors, items, rooms and scheduled scene changes.

This file describes the stored shapes. See scenes.py for placement and movement
checks, and worldgraph.py for the distinct movement, sound and smell paths.
"""

from type_system.capabilities import Capability
from .declarations import StandardModule
from .std import bounded, enum, reference, struct


TYPES = {
    'spatial.SceneRef': reference('scenes'),
    'spatial.Door': enum('open', 'closed', 'locked'),
    'spatial.Privacy': enum('public', 'shared', 'private'),
    # Range is a path-cost budget, not metres or the number of rooms. An open
    # passage costs 1. A closed door costs 2 for sound and blocks smell and movement.
    'spatial.Reach': bounded(0, 8),
    'spatial.Environment': struct({
        'temperature': 'Optional<core.Integer>',
        'humidity': 'Optional<std.Percentage>',
        'lighting': 'Optional<core.Text>',
        'privacy': 'Optional<spatial.Privacy>',
        # A source needs both text and a positive range to reach another room.
        'noise': 'Optional<core.Text>',
        'noise_range': 'Optional<spatial.Reach>',
        'smell': 'Optional<core.Text>',
        'smell_range': 'Optional<spatial.Reach>',
    }),
    # A local is a room detail, not an actor ID. Use a cast member for an entity
    # that needs its own inventory, movement or point of view.
    'spatial.LocalNPC': struct({'name': 'core.Text', 'role': 'core.Text', 'pose': 'Optional<core.Text>'}),
    'spatial.Scene': struct({
        'name': 'core.Text',
        # Geographic containment does not create a route. Declare a Passage separately.
        'parent': 'Optional<spatial.SceneRef>',
        'environment': 'Optional<spatial.Environment>',
        'facilities': 'Optional<Map<core.Text,core.Text>>',
        'menu': 'Optional<Map<core.Text,std.Count>>',
        'locals': 'Optional<Map<core.Text,spatial.LocalNPC>>',
        'details': 'core.Details',
        'extensions': 'core.Extensions',
        'last_updated': 'std.Count',
    }, readonly=['last_updated']),
    # Declare a bidirectional passage once. Transmission scales intensity, not
    # path cost; leaving it unset selects the engine default for the door state.
    'spatial.Passage': struct({
        'a': 'spatial.SceneRef',
        'b': 'spatial.SceneRef',
        'door': 'spatial.Door',
        'sound_transmission': 'Optional<core.Transmission>',
        'smell_transmission': 'Optional<core.Transmission>',
    }),
    # Change an actor's scene through routes. anchor and covered_by are facility
    # IDs in that scene; facing is descriptive text, not a reference.
    'spatial.Spatial': struct({
        'scene': 'spatial.SceneRef',
        'anchor': 'Optional<core.Text>',
        'facing': 'Optional<core.Text>',
        'covered_by': 'Optional<core.Text>',
    }, readonly=['scene']),
    'spatial.Relation': enum('at', 'on', 'inside', 'under', 'near'),
    # Unheld items use either scene (+ optional facility anchor) or target (item ID).
    # Example: {target: bag, relation: inside}. A held item instead has location=None;
    # its room follows the holder, and nested items follow their container.
    'spatial.Placement': struct({
        'scene': 'Optional<spatial.SceneRef>',
        'anchor': 'Optional<core.Text>',
        'relation': 'spatial.Relation',
        'target': 'Optional<core.ItemRef>',
    }),
    'spatial.EventKind': enum('facility', 'lighting', 'pose', 'temperature'),
    # target depends on kind: facility ID, no target for lighting, non-player actor
    # for pose, or item ID for temperature. value is text even for integer temperatures.
    'spatial.Task': struct({
        'scene': 'spatial.SceneRef',
        'kind': 'spatial.EventKind',
        'target': 'Optional<core.Text>',
        'value': 'core.Text',
        'after': 'std.Positive',
    }),
    # after counts minutes from the end of the submitting turn. Store the absolute
    # due minute once so a time jump can settle off-screen tasks in order.
    'spatial.Pending': struct({'due': 'std.Count', 'task': 'spatial.Task'}),
}


MODULE = StandardModule(
    types=TYPES,
    capabilities={'spatial.Located': Capability({'spatial': ('spatial.Spatial', {})})},
    overrides={
        'core.Snapshot': {'scenes': 'Map<core.Text,spatial.Scene>', 'passages': 'Map<core.Text,spatial.Passage>',
                          'pending': 'List<spatial.Pending>'},
        'core.Item': {'location': 'Optional<spatial.Placement>'},
    },
)
