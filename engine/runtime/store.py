"""Read-only inspection of native scope programs. Only Story.start/play may publish."""

from native_scopes import ARTIFACT, CONTENT, EXEC, META, PREFIX, TURN_POLICY, _Frame
from .runtime import Conflict


def turn_policy(view):
    """A missing or damaged binding must not route a program to ordinary AI."""
    meta = view.get(META)
    if meta is None and not any(view.items(PREFIX)):
        return None
    pins = meta.get('bindings') if isinstance(meta, dict) else None
    key = pins.get(TURN_POLICY) if isinstance(pins, dict) else None
    if type(key) is not str or not key:
        raise PermissionError('invalid native turn policy')
    return key


class TimelineStore:
    """Trusted diagnostics only. No independent writer or post-hoc binding."""

    def __init__(self, db):
        self._db = db
        self.save_id = db.catalog()['save_id']

    def load(self, branch, *, head=None):
        info = self._db.catalog(branch)
        position = info['branches'][branch]
        if info['save_id'] != self.save_id or head not in (None, position['head']):
            raise Conflict('stale or foreign native frame')
        private = self._db._call('read', node=position['head'], section='private')
        return _Frame(self.save_id, private, branch, position).load(branch)
