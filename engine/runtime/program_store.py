"""Standalone scope programs in a private Native World, never a Story host."""

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from compiler import canonical
from meanwhile_native import ConflictError, World

from .runtime import Conflict


FORMAT = 'meanwhile.program/1'


def _name(value):
    if type(value) is not str or not value.strip():
        raise ValueError('expected a nonempty identifier')
    return value


def _object(value):
    if type(value) is not dict:
        raise ValueError('expected JSON object')
    canonical.canonical_bytes(value)
    return value


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return sha256(data.encode()).hexdigest()


def _generations(meta):
    result = {}
    scopes = meta.get('scopes', [])
    if type(scopes) is not list:
        raise ValueError('expected scope declarations')
    for scope in scopes:
        if type(scope) is not dict:
            raise ValueError('invalid scope declaration')
        sid, gen = _name(scope.get('id')), scope.get('gen')
        if sid in result or type(gen) is not int or gen <= 0:
            raise ValueError('invalid generation')
        result[sid] = gen
    return result


def _records(state, execution, meta, previous, changed):
    if type(state) is not dict or isinstance(changed, (str, bytes)):
        raise ValueError('expected scope map and scope identifiers')
    generations = _generations(_object(meta))
    dirty = state.keys() | previous.keys() if changed is None else set(changed)
    scopes = previous.copy()
    for sid in dirty:
        _name(sid)
        if sid in state:
            scopes[sid] = [generations.get(sid), _object(state[sid])]
        elif scopes.pop(sid, None) is None:
            raise ValueError('unknown removed scope')
    for sid, (gen, _) in scopes.items():
        if gen != generations.get(sid):
            raise ValueError('scope generation mismatch')
    return dict(scopes=scopes, execution=_object(execution), meta=meta), dirty


class ProgramStore:
    """One serial owner. With no path use a disposable, transaction-capable slot."""

    def __init__(self, path=None, *, create=None):
        self._temporary = TemporaryDirectory() if path is None else None
        path = Path(self._temporary.name) / 'program.db' if path is None else Path(path)
        if create is None:
            create = not path.exists()
        self.in_transaction = False
        self._checked_write = None
        self._world = World(path, create=create)
        try:
            self._save_id = uuid4().hex if create else self._call('info')['save_id']
            if not create:
                self._private(0)
        except BaseException:
            self.close()
            raise

    @property
    def save_id(self):
        return self._save_id

    @property
    def _db(self):
        # PersistentRuntime and Waves check this before dispatching inference.
        return self

    def close(self):
        self._world.close()
        if self._temporary:
            self._temporary.cleanup()

    def _call(self, op, **fields):
        request = json.dumps(dict(op=op, **fields), ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        try:
            return json.loads(self._world.execute(request))
        except ConflictError as exc:
            raise Conflict(str(exc)) from exc

    @contextmanager
    def transaction(self):
        """Group native commands; an exception aborts the whole outer operation."""
        if self.in_transaction:
            yield
            return
        self._world.transaction('write')
        self.in_transaction = True
        try:
            yield
        except BaseException:
            self._world.transaction('rollback')
            raise
        else:
            self._world.transaction('commit')
        finally:
            self.in_transaction = False

    def info(self):
        info = self._call('info')
        if info['save_id'] != self.save_id:
            raise Conflict('save identity changed')
        return info

    def _private(self, head):
        data = self._call('read', node=head, section='private')
        if (data.keys() != {'format', 'artifact', 'scopes', 'execution', 'meta'}
                or data['format'] != FORMAT):
            raise PermissionError('expected a standalone native program')
        return data

    def _baseline(self, branch, expected):
        pos = self.info()['branches'][_name(branch)]
        if type(expected) is not int or pos['revision'] != expected:
            raise Conflict('stale revision')
        return pos

    @staticmethod
    def _epoch_key(branch):
        return 'delivery-' + _digest(branch)

    def _snapshot(self, branch, head, revision, *, preferences):
        record = self._call('read', node=head, section='record')
        data = self._private(head)
        meta, execution = data['meta'], data['execution']
        generations = _generations(meta)
        state, roots, manifest = {}, {}, {}
        for sid, (gen, local) in data['scopes'].items():
            if (gen != generations.get(sid) or (gen is not None and type(gen) is not int)
                    or type(local) is not dict):
                raise ValueError('scope generation mismatch')
            state[sid] = local
            roots[sid] = _digest(['content', local])
            manifest[sid] = [gen, roots[sid]]
        # Normal commits advance both counters. Undo changes their offset.
        epoch = [self.save_id, branch, revision - record['step'], preferences.get(self._epoch_key(branch))]
        return dict(branch=branch, head=head, parent=record['parent'], revision=revision,
                    delivery_revision=-1 if revision < 0 else int(_digest(epoch), 16),
                    artifact=_name(data['artifact']), state=state, execution=execution, meta=meta,
                    scope_roots=roots, scope_map_root=_digest(['scopes', manifest]),
                    execution_root=_digest(['exec', execution]), meta_root=_digest(['meta', meta]))

    def create(self, branch, artifact, state, execution, meta):
        _name(branch)
        records, _ = _records(state, execution, meta, {}, None)
        private = dict(format=FORMAT, artifact=_name(artifact), **records)
        with self.transaction():
            self._call('start', save_id=self.save_id, state={'step': 0}, private=private)
            if branch != 'main':
                self._call('fork', name=branch, node=0)
            return self.load(branch)

    @contextmanager
    def _prepared_write(self, check):
        if self._checked_write is not None:
            raise Conflict('nested prepared write')
        self._checked_write = check
        try:
            yield
        finally:
            self._checked_write = None

    def publish(self, branch, expected_revision, state, execution, meta, *, changed=None):
        """None replaces all scopes. Otherwise omission of a dirty scope deletes it."""
        pos = self._baseline(branch, expected_revision)
        parent = self._private(pos['head'])
        data, dirty = _records(state, execution, meta, parent['scopes'], changed)
        protected = parent['meta'].get('contribution_scopes', [])
        if protected or 'contribution_scopes' in meta:
            if canonical.digest(meta) != canonical.digest(parent['meta']):
                raise PermissionError('cannot change protected program bindings')
            if not dirty.isdisjoint(protected):
                if self._checked_write is None:
                    raise PermissionError('protected scope requires a prepared turn')
                self._checked_write(branch, dict(**pos, state=state, execution=execution, meta=meta), dirty)
        scopes = data.pop('scopes')
        edits = [dict(op='set_private', path=[key], value=value) for key, value in data.items()]
        for sid in sorted(dirty):
            path = ['scopes', sid]
            edits.append(dict(op='set_private', path=path, value=scopes[sid]) if sid in scopes else
                         dict(op='delete_private', path=path))
        turn = dict(branch=branch, expected=pos, request_id=uuid4().hex, edits=edits)
        with self.transaction():
            self._call('commit', turn=turn)
            return self.load(branch)

    def _lineage(self, head):
        while head is not None:
            yield head
            parent = self._call('read', node=head, section='record')['parent']
            if (parent is None) != (head == 0) or parent is not None and parent >= head:
                raise ValueError('invalid lineage')
            head = parent

    def history(self, branch):
        return list(self._lineage(self.info()['branches'][_name(branch)]['head']))

    @staticmethod
    def _archive(branch, tip):
        return 'program-' + _digest([branch, tip])

    def load(self, branch, *, head=None):
        info = self.info()
        pos = info['branches'][_name(branch)]
        if head is not None and (type(head) is not int or head < 0):
            raise ValueError('invalid node')
        if head is None or head == pos['head']:
            return self._snapshot(branch, **pos, preferences=info['preferences'])
        if head not in self._lineage(pos['head']) and not any(
                tag == self._archive(branch, tip) and head in self._lineage(tip)
                for tag, tip in info['tags'].items()):
            raise ValueError('not in branch history')
        return self._snapshot(branch, head, -1, preferences=info['preferences'])

    def fork(self, branch, new_branch, expected_revision, *, activate=False):
        with self.transaction():
            pos = self._baseline(branch, expected_revision)
            self._call('fork', name=_name(new_branch), node=pos['head'])
            if activate:
                self._call('checkout', branch=new_branch)
            return self.load(new_branch)

    def rewind(self, branch, head, expected_revision):
        with self.transaction():
            pos = self._baseline(branch, expected_revision)
            tip = pos['head']
            if type(head) is not int or head not in self._lineage(tip):
                raise ValueError('not an ancestor')
            if head == tip:
                # No adjacent node to undo. Rotate only this branch's delivery credentials.
                self._call('preference', name=self._epoch_key(branch), value=uuid4().hex)
            else:
                self._call('tag', name=self._archive(branch, tip), node=tip)
            while pos['head'] != head:
                pos = self._call('undo', branch=branch, expected=pos)['branches'][branch]
            return self.load(branch)

    def export(self, branch, destination, *, head=None):
        """Copy one lineage to a fresh ProgramStore, without its delivery identity."""
        node = self.load(branch, head=head)['head']
        destination._world.copy_lineage(self._world, node, destination.save_id)
