"""Immutable CAS reads and disposable, nested write sets for simulation."""

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
import heapq
import json
import math
from types import MappingProxyType


def canonical_freeze(obj):
    if is_dataclass(obj) and not isinstance(obj, type):
        obj = {f.name: getattr(obj, f.name) for f in fields(obj)}
    if isinstance(obj, Mapping):
        if any(type(key) is not str for key in obj):
            raise ValueError('CAS 对象键须为字符串')
        return MappingProxyType({key: canonical_freeze(obj[key]) for key in sorted(obj)})
    if isinstance(obj, (tuple, list)):
        return tuple(map(canonical_freeze, obj))
    if isinstance(obj, (set, frozenset)):
        return frozenset(map(canonical_freeze, obj))
    if obj is None or type(obj) in (int, bool, str) or (type(obj) is float and math.isfinite(obj)):
        return obj
    raise ValueError('不支持的 CAS 值或非有限数字')


def thaw(obj):
    """Produce detached JSON values in deterministic order for the existing CAS codec."""
    if isinstance(obj, Mapping):
        return {key: thaw(value) for key, value in obj.items()}
    if isinstance(obj, (tuple, list)):
        return list(map(thaw, obj))
    if isinstance(obj, (set, frozenset)):
        return sorted(map(thaw, obj), key=json.dumps)
    return obj


class Overlay:
    def __init__(self, parent=None, cas_backend=None, root_hash=''):
        self.parent = parent
        self.cas_backend = cas_backend
        self.root_hash = root_hash
        self.dirty = {}
        self.deleted = set()
        self._merged = False

    def get(self, key):
        if key in self.deleted:
            return None
        if key in self.dirty:
            return self.dirty[key]
        if self.parent is not None:
            return self.parent.get(key)
        if self.cas_backend is not None:
            return canonical_freeze(self.cas_backend.get(self.root_hash, key))
        return None

    def put(self, key, value):
        if not isinstance(key, str) or value is None:
            raise ValueError('CAS 记录需要字符串键和非空值')
        self.dirty[key] = canonical_freeze(value)
        self.deleted.discard(key)

    def delete(self, key):
        self.dirty.pop(key, None)
        self.deleted.add(key)

    def scan_prefix(self, prefix):
        if self.parent is not None:
            base = self.parent.scan_prefix(prefix)
        elif self.cas_backend is not None:
            base = ((key, canonical_freeze(obj)) for key, obj in self.cas_backend.items(self.root_hash, prefix))
        else:
            base = ()
        # Mask shadowed parent keys before merging, so values never participate in ordering.
        local = sorted((k, v) for k, v in self.dirty.items() if k.startswith(prefix))
        hidden = self.deleted | {k for k, _ in local}
        yield from heapq.merge(((k, v) for k, v in base if k not in hidden), local, key=lambda row: row[0])

    def fork_child(self):
        return Overlay(self)

    def merge_into_parent(self):
        if self.parent is None or self._merged:
            raise ValueError('仅未合并的子事务可以向上合并')
        for key in self.deleted:
            self.parent.delete(key)
        self.parent.deleted.difference_update(self.dirty)
        self.parent.dirty.update(self.dirty)
        self._merged = True

    def edits(self):
        return {**dict.fromkeys(self.deleted), **thaw(self.dirty)}
