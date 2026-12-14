"""Immutable SQLite treaps. The caller owns transactions and persists root strings."""

from collections import OrderedDict
from compression import zstd
from hashlib import sha256
import json
from typing import NamedTuple


def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS cas_objects (
        digest BLOB PRIMARY KEY, codec INTEGER NOT NULL, data BLOB NOT NULL
    ) WITHOUT ROWID''')


_INSERT = 'INSERT INTO cas_objects VALUES (?,?,?) ON CONFLICT(digest) DO NOTHING'
_EMPTY = bytes(32)
_CACHE_BYTES = 8 << 20


def _root(root):
    return _EMPTY if root == '' else root_digest(root)


def root_digest(root):
    """Decode a nonempty manifest root; only the store accepts an empty tree."""
    if not isinstance(root, str) or len(root) != 64:
        raise ValueError('Invalid CAS root')
    digest = bytes.fromhex(root)
    if digest == _EMPTY or digest.hex() != root:
        raise ValueError('Invalid CAS root')
    return digest


def _hash(kind, raw):
    # Domain separation and identity independent of the storage codec.
    h = sha256(kind)
    h.update(raw)
    return h.digest()


def _put(db, digest, raw):
    if len(raw) >= 1024:
        compressed = zstd.compress(raw)
        if len(compressed) < len(raw):
            db.execute(_INSERT, (digest, 1, compressed))
            return
    db.execute(_INSERT, (digest, 0, raw))


class _Node(NamedTuple):
    key: str
    value: bytes
    left: bytes = _EMPTY
    right: bytes = _EMPTY
    digest: bytes = _EMPTY

    @property
    def rank(self):
        return sha256(self.key.encode()).digest(), self.key


def _decode(digest, raw):
    # Three fixed-width digests followed by the entire UTF-8 key (possibly empty).
    if len(raw) < 96 or raw[64:96] == _EMPTY:
        raise ValueError('Invalid CAS node')
    return _Node(raw[96:].decode(), raw[64:96], raw[:32], raw[32:64], digest)


class _Builder:
    """Build a max Cartesian tree from sorted entries, sealing each node just once.

    The stack is the open right spine, each entry carrying its final left child.
    Its last right child (tail) can be an entire, still opaque, old subtree.
    """

    def __init__(self, store):
        self.store = store
        self.stack = []
        self.tail = _EMPTY

    def _close(self):
        _, node, left = self.stack.pop()
        if node.digest != _EMPTY and (left, self.tail) == (node.left, node.right):
            self.tail = node.digest
        else:
            raw = left + self.tail + node.value + node.key.encode()
            self.tail = _hash(b'N', raw)
            _put(self.store.db, self.tail, raw)

    def _expose(self, rank):
        # Only roots above the incoming priority can become its ancestors.
        while self.tail != _EMPTY:
            node = self.store._node(self.tail)
            priority = node.rank
            if priority < rank:
                break
            self.stack.append((priority, node, node.left))
            self.tail = node.right

    def attach(self, node):
        """Graft untouched subtrees whole unless the two spines must interleave."""
        rank = node.rank
        self._expose(rank)
        if self.tail != _EMPTY or (self.stack and self.stack[-1][0] < rank):
            return False
        self.tail = node.digest
        return True

    def add(self, node):
        rank = node.rank
        self._expose(rank)
        while self.stack and self.stack[-1][0] < rank:
            self._close()
        self.stack.append((rank, node, self.tail))
        self.tail = _EMPTY

    def finish(self):
        while self.stack:
            self._close()
        return '' if self.tail == _EMPTY else self.tail.hex()


class Store:
    """Per-connection verified read cache. Discard the store on transaction rollback."""

    def __init__(self, db):
        self.db = db
        self.reads = 0
        self._cache = OrderedDict()
        self._size = 0

    def _read(self, kind, digest):
        row = self.db.execute('SELECT codec,data FROM cas_objects WHERE digest=?', (digest,)).fetchone()
        self.reads += 1
        if row is None:
            raise ValueError(f'Missing CAS object {digest.hex()}')
        codec, data = row
        if codec not in (0, 1) or not isinstance(data, bytes):
            raise ValueError('Invalid CAS encoding')
        raw = data
        if codec:
            decoder = zstd.ZstdDecompressor()
            try:
                raw = decoder.decompress(data)
            except zstd.ZstdError as exc:
                raise ValueError('Invalid CAS zstd data') from exc
            if not decoder.eof or decoder.unused_data:
                raise ValueError('Invalid CAS zstd frame')
        if _hash(kind, raw) != digest:
            raise ValueError(f'CAS hash mismatch {digest.hex()}')
        return raw, codec, data

    def _load(self, kind, digest):
        key = kind, digest
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key][0]
        raw, _, _ = self._read(kind, digest)
        obj = _decode(digest, raw) if kind == b'N' else raw
        cost = 512 + len(raw)
        if cost <= _CACHE_BYTES:
            self._cache[key] = obj, cost
            self._size += cost
            while self._size > _CACHE_BYTES:
                self._size -= self._cache.popitem(last=False)[1][1]
        return obj

    def _node(self, digest):
        return self._load(b'N', digest)

    def _value(self, digest):
        # Cache bytes only; each consumer gets its own nested dicts and lists.
        return json.loads(self._load(b'V', digest))

    def get(self, root, key):
        current = _root(root)
        while current != _EMPTY:
            node = self._node(current)
            if key == node.key:
                return self._value(node.value)
            current = node.left if key < node.key else node.right
        return None

    def items(self, root, prefix='', reverse=False):
        current = _root(root)
        stack = []
        while current != _EMPTY or stack:
            while current != _EMPTY:
                node = self._node(current)
                if node.key < prefix:
                    current = node.right
                elif not node.key.startswith(prefix):
                    current = node.left
                else:
                    stack.append(node)
                    current = node.right if reverse else node.left
            if stack:
                node = stack.pop()
                yield node.key, self._value(node.value)
                current = node.left if reverse else node.right

    def update(self, root, edits):
        """Merge sorted edits with an in-order traversal, skipping unedited ranges."""
        current = _root(root)
        if not edits:
            return root
        if not all(isinstance(k, str) for k in edits):
            raise TypeError('CAS keys must be strings')
        keys = iter(sorted(edits))
        key = next(keys, None)
        pending = []
        out = _Builder(self)
        while current != _EMPTY or pending or key is not None:
            if current != _EMPTY:
                node = self._node(current)
                # The next pending ancestor bounds this entire subtree from above.
                untouched = key is None or (pending and key >= pending[-1].key)
                if untouched and out.attach(node):
                    current = _EMPTY
                else:
                    pending.append(node)
                    current = node.left
                continue

            if key is None or (pending and pending[-1].key < key):
                node = pending.pop()
                out.add(node)
                current = node.right
                continue

            old = pending.pop() if pending and pending[-1].key == key else None
            if old:
                current = old.right
            if edits[key] is not None:
                raw = json.dumps(edits[key], ensure_ascii=False, allow_nan=False,
                                 separators=(',', ':')).encode()
                digest = _hash(b'V', raw)
                if old and old.value == digest:
                    out.add(old)
                else:
                    _put(self.db, digest, raw)
                    out.add(_Node(key, digest))
            key = next(keys, None)
        return out.finish()

    def copy_to(self, root, dest_db):
        """Copy verified objects postorder. An existing node implies a complete subtree."""
        stack = [(b'N', _root(root), None)]
        while stack:
            kind, digest, row = stack.pop()
            if row is not None:
                dest_db.execute(_INSERT, row)
                continue
            if digest == _EMPTY or dest_db.execute(
                    'SELECT 1 FROM cas_objects WHERE digest=?', (digest,)).fetchone():
                continue
            raw, codec, data = self._read(kind, digest)
            stack.append((kind, digest, (digest, codec, data)))
            if kind == b'N':
                node = _decode(digest, raw)
                stack.append((b'N', node.right, None))
                stack.append((b'N', node.left, None))
                stack.append((b'V', node.value, None))
