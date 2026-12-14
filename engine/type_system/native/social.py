from .std import enum, meter, struct


TYPES = {
    'social.Willingness': enum('willing', 'unsure', 'unwilling', 'pause'),
    'social.Intimacy': struct({
        'extensions': 'core.Extensions',
        'willingness': 'Optional<social.Willingness>',
        'tension': 'Optional<std.Percentage>',
        'physical_comfort': 'Optional<std.Percentage>',
    }),
    'social.Affection': meter(-150, 150, thresholds={-150: '负向', 0: '中性', 1: '正向', 150: '满值'}),
    'social.Relationship': struct({
        'extensions': 'core.Extensions',
        'identity': 'core.Text',
        'affection': 'Optional<social.Affection>',
        'trust': 'Optional<std.Percentage>',
        'familiarity': 'Optional<std.Percentage>',
        'dependence': 'Optional<std.Percentage>',
        'vigilance': 'Optional<std.Percentage>',
        'impressions': 'List<core.Text>',
        'promises': 'List<core.Text>',
    }),
}
