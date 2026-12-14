from .std import struct


TYPES = {
    'Stamina': {'type': 'Resource', 'min': 0, 'capacity': 100},
    'Height': {'type': 'Decimal', 'places': 1, 'min': 0, 'unit': 'cm'},
    'Weight': {'type': 'Decimal', 'places': 2, 'min': 0, 'unit': 'kg'},
    'Body': struct({
        'height': 'Optional<Height>',
        'weight': 'Optional<Weight>',
        'satiety': 'Optional<Percentage>',
        'stamina': 'Stamina',
        'hydration': 'Optional<Percentage>',
        'sleepiness': 'Optional<Percentage>',
        'hygiene': 'Optional<Percentage>',
        'health': 'Optional<Percentage>',
        'thermal_comfort': 'Optional<Percentage>',
        'conditions': 'List<Text>',
    }),
}
