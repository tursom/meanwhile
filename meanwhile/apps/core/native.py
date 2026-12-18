"""One EnginePort adapter. The delivery layer supplies the extension and codec."""
from threading import RLock

from meanwhile.contracts import ErrorCode, StoreOptions

from .workspace import MeanwhileError


def unpack_value(value: dict):
    payload = value.get('v')
    if value['t'] == 'map':
        return {key: unpack_value(v) for key, v in payload.items()}
    if value['t'] == 'list':
        return [unpack_value(v) for v in payload]
    return payload


class NativeEngine:
    def __init__(self, binding, codec):
        self.binding, self.codec = binding, codec
        self.handles = {}
        self.lock = RLock()
        self.write_limit = None

    def invoke(self, func, req, *args):
        try:
            wire = self.codec.packb(req, use_bin_type=True)
            return func(*args, wire)
        except self.binding.MeanwhileNativeError as exc:
            raise MeanwhileError(ErrorCode(exc.code), exc.detail, written=exc.written,
                                 span=exc.span) from exc
        except (OverflowError, ValueError, TypeError) as exc:
            raise MeanwhileError(ErrorCode.SCHEMA_INVALID, 'invalid MsgPack data') from exc
        finally:
            # Retained exception tracebacks must not pin a native store after close().
            del args

    def open(self, workspace_id: str, uri: str, options: StoreOptions):
        with self.lock:
            if workspace_id not in self.handles:
                self.handles[workspace_id] = self.invoke(self.binding.open_store, options.model_dump(), uri)

    def close(self, workspace_id: str):
        with self.lock:
            self.handles.pop(workspace_id, None)

    def close_all(self):
        with self.lock:
            self.handles.clear()

    def compile_blueprint(self, docs: list[dict]) -> dict:
        return self.codec.unpackb(self.invoke(self.binding.compile_blueprint, docs), raw=False)

    def execute(self, func, workspace_id: str, req: dict, *, write=False) -> dict:
        with self.lock:
            handle = self.handles.get(workspace_id)
        if handle is None:
            raise MeanwhileError(ErrorCode.NOT_FOUND, 'workspace not open')
        try:
            if write and self.write_limit is not None:
                # Private binding envelope, outside the runtime command and its
                # idempotency digest. Resumes get the current owner's limit anew.
                with self.write_limit(workspace_id, archive=req.get('cmd') == 'archive') as limit:
                    output = self.invoke(func, (limit, req), handle)
            else:
                output = self.invoke(func, req, handle)
        finally:
            del handle
        return self.codec.unpackb(output, raw=False, strict_map_key=False)

    def apply(self, workspace_id: str, req: dict) -> dict:
        return self.execute(self.binding.apply, workspace_id, req, write=True)

    def query(self, workspace_id: str, req: dict) -> dict:
        return self.execute(self.binding.query, workspace_id, req)

    def resume(self, workspace_id: str, req: dict) -> dict:
        return self.execute(self.binding.resume, workspace_id, req,
                            write=req['payload']['kind'] == 'barrier_replies')

    def manage(self, workspace_id: str, cmd: dict) -> dict:
        write = cmd['cmd'] in ('create_branch', 'switch_branch', 'tag', 'undo', 'archive')
        return unpack_value(self.execute(self.binding.manage, workspace_id, cmd, write=write))

    def blueprint(self, workspace_id: str, cmd: dict) -> dict:
        # The internal blueprint commands return structured DTOs, not model Values.
        return self.execute(self.binding.manage, workspace_id, cmd, write=cmd['cmd'] == 'blueprint_apply')
