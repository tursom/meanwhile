"""File-backed Native world. No SQL or storage layout is exposed to callers."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from meanwhile_native import ConflictError
from native_story import Story


class VersionConflict(ValueError):
    pass


class WorkspaceConflict(VersionConflict):
    """Native rejected the workspace before writing any records."""


def temporary():
    folder = TemporaryDirectory()
    db = NativeDB(Path(folder.name) / 'slot.sqlite', 'rwc')
    db._temporary = folder
    return db


class NativeDB(Story):
    def __init__(self, path, mode):
        self.writable = mode != 'ro'
        self._public_receipt = False
        self._pending_node = None
        self.in_transaction = False
        self.creating = mode == 'rwc'
        if Path(path).suffix == '.blobdb':
            from blob_slots import require_native
            require_native()
            super().__init__(path, mode='blobdb-create' if self.creating else f'blobdb-{mode}')
        elif self.creating and not path.exists():
            super().__init__(path, create=True)
        else:
            super().__init__(path, mode='empty' if self.creating else mode)

    def __enter__(self):
        return self

    def __exit__(self, typ, value, tb):
        if typ is None:
            self.commit()
        else:
            self.rollback()

    def begin(self, write=False, *, public_receipt=False, optimistic=False):
        if self.in_transaction:
            raise ValueError('事务已经开始')
        if write and not self.writable:
            raise ValueError('只读存档')
        if public_receipt and not write:
            raise ValueError('回执必须使用写事务')
        if optimistic:
            self._world.transaction('stage' if write else 'snapshot')
        else:
            self._world.transaction('write' if write else 'read')
        self._public_receipt = public_receipt
        self._pending_node = None
        self.in_transaction = True

    def _settle(self, candidate, outcome, preview):
        if not self._public_receipt or preview:
            return super()._settle(candidate, outcome, preview)
        if self._pending_node is not None:
            raise ValueError('当前节点尚未写入回执')
        import json
        result = json.loads(self._world.settle(candidate, outcome, False, external_receipt=True))
        if result.get('published'):
            self._pending_node = result['result']['node']
        return result

    @contextmanager
    def group(self):
        self._world.transaction('group')
        pending = self._pending_node
        try:
            yield
        except BaseException:
            self._world.transaction('discard')
            self._pending_node = pending
            raise
        else:
            self._world.transaction('accept')

    def commit(self):
        if self.in_transaction:
            if self._pending_node is not None:
                self.rollback()
                raise ValueError('缺少回执，已撤销节点')
            try:
                self._world.transaction('commit')
            except ConflictError as exc:
                raise WorkspaceConflict('存档已变化，请重新读取') from exc
            finally:
                self.in_transaction = False
                self._public_receipt = False

    def rollback(self):
        if self.in_transaction:
            try:
                self._world.transaction('rollback')
            finally:
                self.in_transaction = False
                self._public_receipt = False
                self._pending_node = None

    def close(self):
        try:
            self.rollback()
        finally:
            super().close()
            if folder := getattr(self, '_temporary', None):
                folder.cleanup()

    def receipt(self, request_id, digest=None):
        try:
            return self._call('lookup_receipt', request_id=request_id, digest=digest)
        except ConflictError as exc:
            raise VersionConflict('request_id 已用于不同请求') from exc

    def store_receipt(self, request_id, digest, result):
        if not self.in_transaction:
            raise ValueError('回执必须随节点提交')
        if self._public_receipt and (self._pending_node is None or self._pending_node != result['node']):
            raise VersionConflict('回执与当前节点不符')
        self._call('record_receipt', request_id=request_id, digest=digest, result=result)
        self._pending_node = None
