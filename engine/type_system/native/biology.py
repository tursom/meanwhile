from .std import struct


TYPES = {
    'biology.Stamina': {'type': 'Resource', 'min': 0, 'capacity': 100},
    'biology.Height': {'type': 'Decimal', 'places': 1, 'min': 0, 'unit': 'cm'},
    'biology.Weight': {'type': 'Decimal', 'places': 2, 'min': 0, 'unit': 'kg'},
    'biology.Body': struct({
        'height': 'Optional<biology.Height>',
        'weight': 'Optional<biology.Weight>',
        'satiety': 'Optional<std.Percentage>',
        'stamina': 'biology.Stamina',
        'hydration': 'Optional<std.Percentage>',
        'sleepiness': 'Optional<std.Percentage>',
        'hygiene': 'Optional<std.Percentage>',
        'health': 'Optional<std.Percentage>',
        'thermal_comfort': 'Optional<std.Percentage>',
        'conditions': 'List<core.Text>',
    }),
}
