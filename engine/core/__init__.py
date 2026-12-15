"""Required engine contracts. Optional actor fields are linked by the standard library."""

from . import characters, items, snapshot

VERSION = 14
TYPES = {**characters.TYPES, **items.TYPES, **snapshot.TYPES}
