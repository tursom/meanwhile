from .std import meter, struct


TYPES = {
    'psychology.Mood': meter(-100, 100),
    'psychology.Mind': struct({
        'mood': 'Optional<psychology.Mood>',
        'stress': 'Optional<std.Percentage>',
        'loneliness': 'Optional<std.Percentage>',
        'social_anxiety': 'Optional<std.Percentage>',
        'security': 'Optional<std.Percentage>',
        'emotions': 'List<core.Text>',
    }),
}
