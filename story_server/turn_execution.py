"""Confirmed Studio execution. Only the short read and publication phases hold locks."""

from concurrent.futures import Future
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
import json
from threading import Lock
from typing import Any
import uuid

from fastapi import APIRouter, HTTPException, Response
from meanwhile_native import ConflictError
from pydantic import BaseModel, ConfigDict, Field

import archive
import native_scopes
import story
import timeline
from runtime import Conflict
from runtime.store import turn_policy
from runtime.tasks import Blocked
from .assistant import SECRET, _PrivateRoute
from .service import engine_lock, workspace
from .turn_binding import TurnBinding


router = APIRouter(route_class=_PrivateRoute)
_bindings = {}
_inflight = {}
_guard = Lock()


def install(save_id: str, binding: TurnBinding | native_scopes.Binding | None):
    """Every installation is a fresh grant, even on removal and reinstall of the same host."""
    with engine_lock:
        if binding is None:
            _bindings.pop(save_id, None)
            return
        app = native_scopes.Binding(binding.ref, binding) if isinstance(binding, TurnBinding) else binding
        app.check(save_id)

        def live(identity):
            if identity != save_id or _bindings.get(identity) is not installed:
                raise Conflict('changed binding')
            app.require(identity)
            return True

        installed = replace(app, authorize=live)
        _bindings[save_id] = installed


def _binding(view, identity):
    app = _bindings.get(identity)
    if app is None or app.turn.key != turn_policy(view):
        raise HTTPException(503, '本档的正式执行宿主不可用。')
    return app


def descriptor(view, identity, regenerate):
    if turn_policy(view) is None:
        return None
    try:
        app = _binding(view, identity)
        pins = app.check(identity)
        enabled = not regenerate and view.get(native_scopes.META)['bindings'] == dict(pins, story=view.hot['story_id'])
    except Exception:
        enabled = False
    return dict(execution=True, enabled=enabled, modes=['full'], fields=[], maxInstruction=0)


class Execution(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)
    version: str = Field(pattern='^[0-9a-f]{16}$')
    request_id: str = Field(pattern='^[A-Za-z0-9_.:-]{1,128}$')
    intent: dict[str, Any]


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _intent(value):
    intent = {'minutes': 0, **value}
    actions = intent.get('actions', [])
    if (intent.keys() - {'input', 'minutes', 'actions'} or not isinstance(intent.get('input'), str)
            or not intent['input'].strip() or type(intent['minutes']) is not int or intent['minutes'] < 0
            or not isinstance(actions, list) or len(actions) > 32 or len(_json(intent).encode()) > 128 * 1024
            or SECRET.search(_json(intent))):
        raise HTTPException(400, '请仅提供玩家原文、非负整数分钟和可选行动。')
    return intent


def _baseline(db, path, branch, version, regenerate=False):
    _, head, (identity, revision) = timeline.position(db, branch)
    node, _ = story.turn_base(db, head, regenerate)
    view = timeline.reader(db, node)
    if version != story.view_version(path, db, node, view.hot, view, regenerate, branch=branch):
        raise HTTPException(409, '分支版本已变化，请刷新。')
    return view, identity, dict(head=head, revision=revision)


def assist_boundary(name, branch, body):
    """Never send a bound story to the ordinary draft provider, even without a host."""
    with workspace(name) as (db, path):
        view, identity, expected = _baseline(db, path, branch, body.version, body.regenerate)
        if turn_policy(view) is None:
            if body.execution:
                raise HTTPException(409, '本档未绑定正式执行。')
            return None
        if not body.execution or body.mode != 'full' or body.regenerate or body.instruction:
            raise HTTPException(409, '本档仅支持确认行动后正式执行。')
        intent = _intent(body.draft)
        with engine_lock:
            db.binding = _binding(view, identity)
        try:
            trial = db.play(intent, branch=branch, expected=expected, request_id='internal-' + uuid.uuid4().hex,
                            preview=True, agent_version=body.version)
            if trial['replayed'] or trial['published'] or 'node' not in trial['result']:
                raise Conflict('incomplete preview')
        except Blocked:
            return dict(version=body.version, status='blocked')
        except (Conflict, ConflictError, story.VersionConflict):
            raise HTTPException(409, '该行动需要先处理原生回合的待决事项。') from None
        except Exception:
            raise HTTPException(400, '无法校验该行动，请检查输入或运行时配置。') from None
        return dict(version=body.version, status='requires_execution', intent=intent)


def _result_guard(db, result):
    # The authorizing scope reads/writes belong to the actual result, not today's branch tip.
    identity = db.info()['save_id']
    app = _bindings.get(identity)
    if app is None:
        raise HTTPException(503, '本档的正式执行宿主不可用。')
    private = db._call('read', node=result['node'], section='private')
    return native_scopes.replay_guard(app, private, save_id=identity)


def _receipt(db, branch, body, digest):
    prior = db.receipt(body.request_id, digest)
    if prior is not None:
        if prior['branch'] != branch:
            raise Conflict('foreign branch receipt')
        with _result_guard(db, prior):
            return prior


def _result(db, path, branch, native):
    if native['branch'] != branch:
        raise Conflict('foreign branch publication')
    node, step, rendered = native['node'], native['step'], native['rendered']
    view = timeline.reader(db, node)
    version = story.view_version(path, db, node, view.hot, view, branch=branch)
    text = f"{path.stem} {version} {branch} #{node} 步 {step}\n{rendered}\n"
    result = dict(save=path.stem, branch=branch, node=node, step=step, version=version,
                  rendered=rendered, text=text, outcomes=native['outcomes'], **story.facet_result(view.window()))
    if native.get('simulation'):
        result['simulation'] = native['simulation']
    return result


def _run(name, branch, body, digest, *, replay_only=False):
    intent = _intent(body.intent)
    with ExitStack() as cleanup:
        with engine_lock, archive.locked(story.SLOTS):
            path = story.slot(name)
            if archive.existing(path) != path:
                raise HTTPException(409, '请先恢复归档再执行正式回合。')
            file_id = archive._stamp(path)[:2]
            db = cleanup.enter_context(story.database(path, 'rw'))
            with db:
                db.begin()
                prior = _receipt(db, branch, body, digest)
                if prior is not None:
                    return prior, True
                if replay_only:
                    raise Conflict('missing concurrent receipt')
                view, identity, expected = _baseline(db, path, branch, body.version)
                db.binding = _binding(view, identity)

        result = None

        def publish(finish):
            nonlocal result
            with db:
                with engine_lock, archive.locked(story.SLOTS):
                    if archive.stored(path) != path or archive._stamp(path)[:2] != file_id:
                        raise Conflict('save replaced')
                    db.begin(write=True, public_receipt=True, optimistic=True)
                    prior = _receipt(db, branch, body, digest)
                    if prior is not None:
                        result = prior
                        return dict(replayed=True, result=prior)
                    current, save_id, position = _baseline(db, path, branch, body.version)
                    if (save_id != identity or position != expected or _binding(current, save_id) is not db.binding):
                        raise Conflict('changed binding or branch')
                receipt = finish()
                if receipt['replayed'] or not receipt['published']:
                    raise Conflict('unexpected internal receipt')
                result = _result(db, path, branch, receipt['result'])
                db.store_receipt(body.request_id, digest, result)
                # finish's own guard covers native settlement, not the enclosing durable commit.
                with engine_lock, archive.locked(story.SLOTS), _result_guard(db, result):
                    if archive.stored(path) != path or archive._stamp(path)[:2] != file_id:
                        raise Conflict('save replaced')
                    if _bindings.get(identity) is not db.binding:
                        raise Conflict('changed binding')
                    db.commit()
                return receipt

        # The request-local handle stays open, but no lock or transaction spans inference.
        receipt = db.play(intent, branch=branch, expected=expected, request_id='internal-' + uuid.uuid4().hex,
                          preview=False, agent_version=body.version, publish=publish)
        if result is None:
            raise Conflict('missing publication')
        return result, receipt['replayed']


def execute(name, branch, body):
    digest = sha256(_json(['native_execution/1', name, branch, body.version, body.intent]).encode()).hexdigest()
    key = name, body.request_id
    with _guard:
        if key in _inflight:
            previous, future = _inflight[key]
            if previous != digest:
                raise HTTPException(409, 'request_id 已用于不同请求')
            leader = False
        else:
            leader = True
            future = Future()
            _inflight[key] = digest, future
    if not leader:
        future.result()  # Completion is shared, never the leader's authority or response.
        return _run(name, branch, body, digest, replay_only=True)
    try:
        outcome = _run(name, branch, body, digest)
        future.set_result(None)
        return outcome
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _guard:
            del _inflight[key]


@router.post('/saves/{name}/branches/{branch}/turn-executions', tags=['studio'])
def turn_execution(name: str, branch: str, body: Execution, response: Response):
    try:
        result, replay = execute(name, branch, body)
    except HTTPException:
        raise
    except (Conflict, ConflictError, story.VersionConflict, Blocked):
        raise HTTPException(409, '行动受阻或分支已变化，请刷新后核对。') from None
    except Exception:
        raise HTTPException(400, '正式执行未完成，请核对回执、行动与宿主配置。') from None
    response.headers['Idempotency-Replayed'] = str(replay).lower()
    return result
