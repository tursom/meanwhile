"""Intrinsic graph projections. A node may already have a struct with the same ID."""


# Optional modules gate the projections, not the storage of user graph objects.
NODE_MODULE = {'core.Character': None, 'core.Item': None, 'core.Event': None, 'core.Activity': None,
               'core.Scene': 'spatial', 'core.Facility': 'spatial'}
EDGE_SIGNATURES = {
    'core.LocatedIn': (('spatial',), ('core.Character', 'core.Item', 'core.Facility', 'core.Activity'), 'core.Scene'),
    'core.PerformedBy': ((), ('core.Activity',), 'core.Character'),
    'core.OccupiesCharacter': ((), ('core.Activity',), 'core.Character'),
    'core.OccupiesScene': (('spatial',), ('core.Activity',), 'core.Scene'),
    'core.OccupiesItem': ((), ('core.Activity',), 'core.Item'),
    'core.PartOf': (('spatial',), ('core.Scene',), 'core.Scene'),
    'core.Passage': (('spatial',), ('core.Scene',), 'core.Scene'),
    'core.Placed': (('spatial',), ('core.Item',), 'core.Item'),
    'core.Carries': (('inventory',), ('core.Character',), 'core.Item'),
    'core.Feelings': (('social',), ('core.Character',), 'core.Character'),
    'core.Gaze': (('spatial', 'anatomy'), ('core.Character',), 'core.Character'),
    'core.Participated': ((), ('core.Character',), 'core.Event'),
    'core.Witnessed': ((), ('core.Character',), 'core.Event'),
}
NODES = frozenset(NODE_MODULE)
EDGES = frozenset(EDGE_SIGNATURES)


def node_types(modules):
    return {name for name, module in NODE_MODULE.items() if module is None or module in modules}


def edge_types(modules):
    return {name for name, (requires, _, _) in EDGE_SIGNATURES.items() if all(k in modules for k in requires)}
