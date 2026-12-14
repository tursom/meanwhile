from .std import meter, struct


TYPES = {
    'Mood': meter(-100, 100),
    'Mind': struct({
        'mood': 'Optional<Mood>',
        'stress': 'Optional<Percentage>',
        'loneliness': 'Optional<Percentage>',
        'social_anxiety': 'Optional<Percentage>',
        'security': 'Optional<Percentage>',
        'emotions': 'List<Text>',
    }),
}
