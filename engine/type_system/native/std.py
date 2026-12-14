"""Shared scalar declarations and constructors for native type IR."""


def struct(fields, *, readonly=()):
    return {'type': 'Struct', 'fields': fields, 'readonly': list(readonly)}


def enum(*values):
    return {'type': 'Enum', 'values': list(values)}


def meter(low, high, **metadata):
    return {'type': 'Bounded', 'min': low, 'max': high,
            'operations': ['set', 'increase', 'decrease'], **metadata}


TYPES = {
    'Count': {'type': 'Integer', 'min': 0},
    'Positive': {'type': 'Integer', 'min': 1},
    'Money': {'type': 'Integer', 'min': 0, 'operations': []},
    'Percentage': meter(0, 100),
    'Weekday': enum('一', '二', '三', '四', '五', '六', '日'),
}
