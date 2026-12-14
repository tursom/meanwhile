from .std import enum, meter, struct


TYPES = {
    'Willingness': enum('willing', 'unsure', 'unwilling', 'pause'),
    'Intimacy': struct({
        'extensions': 'Extensions',
        'willingness': 'Optional<Willingness>',
        'tension': 'Optional<Percentage>',
        'physical_comfort': 'Optional<Percentage>',
    }),
    'Affection': meter(-150, 150, thresholds={-150: '负向', 0: '中性', 1: '正向', 150: '满值'}),
    'Relationship': struct({
        'extensions': 'Extensions',
        'identity': 'Text',
        'affection': 'Optional<Affection>',
        'trust': 'Optional<Percentage>',
        'familiarity': 'Optional<Percentage>',
        'dependence': 'Optional<Percentage>',
        'vigilance': 'Optional<Percentage>',
        'impressions': 'List<Text>',
        'promises': 'List<Text>',
    }),
}
