"""Trusted domain adapter. Keep private Mind state in the owning content root."""

from copy import deepcopy

from compiler_v8 import canonical
from runtime_v8 import Conflict
from runtime_v8.tasks import barrier
from .cognition import RULES
from .mind import Mind


class MindTimeline:
    """Host API, not an arbitrary method dispatch endpoint for a model.

    The caller supplies a trusted action function, never script source. The action
    sees only a detached domain instance, not a database or native history.
    """

    def __init__(self, runtime, report, owner, *, gains, held=0, records=(), audit=None):
        self.runtime = runtime
        self._seed = Mind(runtime._engine._ir, report, owner, runtime._authority, gains=gains,
                          held=held, records=records, audit=audit)
        self._scope = self._seed._scope['id']
        self._binding = canonical.digest([RULES, self._seed._scope, self._seed._binding, gains])

    def _restore(self, snapshot):
        mind = self._seed.fork()
        local = snapshot['state'][self._scope]
        saved = local.get('domain_private')
        if saved is not None:
            if saved['binding'] != self._binding:
                raise PermissionError('domain binding changed')
            mind._data = deepcopy(saved['data'])
        elif local['metrics'] != mind._data['metrics']:
            raise Conflict('cannot mount mind on an already advanced scope')
        return mind

    def view(self, *, head=None):
        return self._restore(self.runtime._load(head)).view()

    def candidates(self):
        return self._restore(self.runtime._load()).candidates()

    def prepare(self, action, *, expected_revision):
        runtime = self.runtime
        if runtime.store._db.in_transaction:
            raise RuntimeError('domain preparation requires a transaction-free connection')
        snapshot = runtime._load()
        if type(expected_revision) is not int or snapshot['revision'] != expected_revision:
            raise Conflict('stale mind revision')
        barrier(snapshot['execution']['pending'], self._scope, writes=None)
        mind = self._restore(snapshot)
        mind._check(write=True)
        frame = mind._data['frame']
        result = action(mind)
        sampled = mind._data['frame'] != frame
        mind._check(write=True, route=sampled)
        data = canonical.loads(canonical.canonical_bytes(mind._data))
        content = snapshot['state'][self._scope]
        content['domain_private'] = dict(binding=self._binding, data=data)
        content['metrics'] = data['metrics']
        consumed = False

        def publish(store, branch, revision):
            nonlocal consumed
            with runtime._lock, runtime._guard():
                if (consumed or store is not runtime.store or branch != runtime.branch
                        or revision != expected_revision or snapshot['head'] != runtime.head):
                    raise Conflict('stale domain publication')
                mind._check(write=True, route=sampled)
                consumed = True
                published = runtime._publish(snapshot, {self._scope})
                return dict(head=published['head'], revision=published['revision'], result=result)

        return publish

    def commit(self, action, *, expected_revision):
        publish = self.prepare(action, expected_revision=expected_revision)
        return publish(self.runtime.store, self.runtime.branch, expected_revision)
