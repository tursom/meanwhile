"""Privileged object correspondences. Never pass these records to a projector."""

from uuid import uuid4

from .subjective_patch import _after, check, root


PREFIX = '@engine/bindings/'
INDEX = PREFIX + 'index'


def key(scope, generation):
    root(scope, generation)  # Same namespace constraints as the subject graph.
    return f'{PREFIX}{scope}/{generation}'


class EpistemicBindingTable:
    """Trusted host only. Each edit pins one branch position and two incarnations."""

    def __init__(self, db):
        self.db = db

    def bind(self, branch, scope, node, target, *, generation=None, target_generation=None,
             expected=None, remove=False):
        """Add one edge (or remove it); leave every other correspondence alone."""
        check(not self.db.in_transaction and type(remove) is bool)
        check(all(type(v) is str and v for v in (scope, node, target)))
        pos = self.db.info()['branches'][branch] if expected is None else expected
        counters = self.db.read(pos['head'], 'generations')
        if generation is None:
            generation = counters.get('character:' + scope)
        if target_generation is None:
            target_generation = counters.get(target)
        path = key(scope, generation)
        check(type(target_generation) is int and target_generation > 0)
        edge = dict(node=node, target=target, generation=target_generation, remove=remove)

        def apply(before, private):
            graph = private.get(root(scope, generation) + 'graph', {})
            check(graph.get('nodes', {}).get(node, {}).get('kind') == 'subjective.Entity')
            check(before['generations'].get('character:' + scope) == generation and
                  before['generations'].get(target) == target_generation)
            table = private.setdefault(path, {})
            links = table.setdefault(node, {})
            if remove:
                check(links.pop(target, None) == target_generation)
                if not links:
                    del table[node]
            else:
                check(target not in links)
                links[target] = target_generation
            # Native independently reconstructs this delta and owns the reverse index.
            return _after(before), private, {}

        return self.db._manage('subjective.patch', dict(scope=scope, generation=generation, bind=edge),
                               branch=branch, expected=pos, request_id=uuid4().hex, preview=False, apply=apply)['result']

    def targets(self, branch, scope, node, *, generation=None):
        """Return a detached {typed ref: generation} at one immutable head."""
        head = self.db.info()['branches'][branch]['head']
        self.db._check_cognition(head)
        live = self.db.read(head, 'generations').get('character:' + scope)
        if generation is None:
            generation = live
        path = key(scope, generation)
        check(generation == live)
        rows = self.db._call('private_batch', node=head, keys=[path])
        return rows.get(path, {}).get(node, {})

    def subjects(self, branch, target):
        """Return (scope, generation, local node) triples, never session handles."""
        head = self.db.info()['branches'][branch]['head']
        self.db._check_cognition(head)
        rows = self.db._call('private_batch', node=head, keys=[INDEX])
        return sorted(tuple(row) for row in rows.get(INDEX, {}).get(target, ()))
