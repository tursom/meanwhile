"""Confirmed Studio execution. Only the short read and publication phases hold locks."""

from concurrent.futures import Future
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from threading import Lock
from typing import Any, Literal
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
from user_scope import current
from . import model_budget
from .account_secrets import AccountError
from .assistant import Assist, SECRET, _PrivateRoute
from .service import engine_lock, workspace
from .turn_binding import TurnBinding


router = APIRouter(route_class=_PrivateRoute)
_bindings = {}
_inflight = {}
_guard = Lock()


@dataclass(frozen=True)
class Installation:
    app: native_scopes.Binding
    generation: str


def _key(identity):
    user = current()
    return (user.deployment_id, user.user_id, identity) if user else (None, None, identity)


def install(save_id: str, binding: TurnBinding | native_scopes.Binding | None, *, model_id=None):
    """Every installation is a fresh grant, even on removal and reinstall of the same host."""
    with engine_lock:
        key = _key(save_id)
        if binding is None:
            _bindings.pop(key, None)
            return
        app = native_scopes.Binding(binding.ref, binding) if isinstance(binding, TurnBinding) else binding
        if model_id is not None:
            app = replace(app, turn=replace(app.turn, model_id=model_id))
        app.check(save_id)

        def live(identity):
            if _key(identity) != key or _bindings.get(key) is not installed:
                raise Conflict('changed binding')
            app.require(identity)
            return True

        installed = Installation(replace(app, authorize=live), uuid.uuid4().hex)
        _bindings[key] = installed


def _installed(identity):
    installed = _bindings.get(_key(identity))
    if installed is None:
        raise HTTPException(503, '本档的正式执行宿主不可用。')
    return installed


def _binding(view, identity):
    installed = _installed(identity)
    if installed.app.turn.key != turn_policy(view):
        raise HTTPException(503, '本档的正式执行宿主不可用。')
    return installed


def _grant(installed):
    return model_budget.select('execution', installed.app.turn.model_id)


def _quote(installed, grant, digest):
    turn, settings = installed.app.turn, grant.settings
    levels = sorted({task['execution'] for bp in turn.ir['scope_blueprints'].values()
                     for task in bp['semantic_tasks']})
    return dict(model=settings.model, model_id=grant.model_id, scope=levels, intent_digest=digest,
                max_calls=grant.calls, max_output_tokens=settings.max_output_tokens,
                max_fee_micros=grant.calls * settings.max_fee, assembly=turn.key,
                binding_generation=installed.generation, tariff=grant.budget.generation)


def descriptor(view, identity, regenerate):
    if turn_policy(view) is None:
        return None
    try:
        model_budget.require('execution')
        installed = _binding(view, identity)
        if grant := _grant(installed):
            grant.available()
        app = installed.app
        pins = app.check(identity)
        enabled = not regenerate and view.get(native_scopes.META)['bindings'] == dict(pins, story=view.hot['story_id'])
    except Exception:
        enabled = False
    return dict(execution=True, enabled=enabled, modes=['full'], fields=[], maxInstruction=0)


class Request(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)
    version: str = Field(pattern='^[0-9a-f]{16}$')
    request_id: str = Field(pattern='^[A-Za-z0-9_.:-]{1,128}$')
    intent: dict[str, Any]


class Confirmation(Request):
    status: Literal['requires_execution'] = 'requires_execution'
    quote: dict[str, Any]


class Execution(Request):
    confirmation: str | None = Field(None, max_length=1024, repr=False)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def _digest(branch, version, intent):
    return sha256(_json(['execution', branch, version, intent]).encode()).hexdigest()


def _confirmation_args(identity, branch, body, quote):
    digest = sha256(_json(['execution.confirm', quote]).encode()).hexdigest()
    return 'execution', identity, branch, body.version, body.request_id, digest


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
    model_budget.require()
    with workspace(name) as (db, path):
        view, identity, expected = _baseline(db, path, branch, body.version, body.regenerate)
        if turn_policy(view) is None:
            model_budget.require('assistant')
            if body.execution:
                raise HTTPException(409, '本档未绑定正式执行。')
            return None
        model_budget.require('execution')
        if not body.execution or body.mode != 'full' or body.regenerate or body.instruction:
            raise HTTPException(409, '本档仅支持确认行动后正式执行。')
        intent = _intent(body.draft)
        with engine_lock:
            installed = _binding(view, identity)
            db.binding = installed.app
        grant = _grant(installed)
        if grant:
            grant.available()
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
        result = dict(version=body.version, status='requires_execution', intent=intent)
        if grant:
            grant.check()
            result['quote'] = _quote(installed, grant, _digest(branch, body.version, intent))
        return result


@router.post('/saves/{name}/branches/{branch}/turn-executions/confirm', tags=['studio'])
def confirm(name: str, branch: str, body: Confirmation):
    user = model_budget.require('execution')
    if user is None:
        raise HTTPException(403, 'confirmation_required')
    preview = assist_boundary(name, branch, Assist(version=body.version, draft=body.intent, execution=True))
    if _json(preview) != _json(body.model_dump(exclude={'request_id'})):
        raise HTTPException(409, '行动、模型或预算已变化，请重新预检。')
    with workspace(name) as (db, path):
        view, identity, _ = _baseline(db, path, branch, body.version)
        installed = _binding(view, identity)
        grant = _grant(installed)
        digest = _digest(branch, body.version, body.intent)
        if _quote(installed, grant, digest) != body.quote or db.receipt(body.request_id) is not None:
            raise HTTPException(409, '预检已失效或请求已执行。')
        grant.budget.check_request(user.user_id, identity, body.request_id, digest)
    confirmation = user.accounts.confirm(user.principal, *_confirmation_args(identity, branch, body, body.quote))
    user.recheck()
    return {'confirmation': confirmation}


def _result_guard(db, result):
    # The authorizing scope reads/writes belong to the actual result, not today's branch tip.
    identity = db.catalog()['save_id']
    model_budget.require('execution')
    installed = _installed(identity)
    _grant(installed)
    private = db._call('read', node=result['node'], section='private')
    return native_scopes.replay_guard(installed.app, private, save_id=identity)


def _receipt(db, branch, body, digest):
    prior = db.receipt(body.request_id, digest)
    if prior is not None:
        if (prior['branch'] != branch or prior.pop('_source_branch', branch) != branch
                or prior.pop('_operation', 'execution') != 'execution'):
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


def _run(name, branch, body, digest, identity):
    user = model_budget.require('execution')
    intent = _intent(body.intent)
    with ExitStack() as cleanup:
        with engine_lock, archive.locked(story.slots()):
            path = story.slot(name)
            if archive.existing(path) != path:
                raise HTTPException(409, '请先恢复归档再执行正式回合。')
            file_id = archive._stamp(path)[:2]
            db = cleanup.enter_context(story.database(path, 'rw'))
            with db:
                db.begin()
                if db.catalog(branch)['save_id'] != identity:
                    raise Conflict('save replaced')
                prior = _receipt(db, branch, body, digest)
                if prior is not None:
                    return prior, True
                if user and not body.confirmation:
                    raise HTTPException(403, 'confirmation_required')
                view, _, expected = _baseline(db, path, branch, body.version)
                installed = _binding(view, identity)
                db.binding = installed.app

        def validate():
            if _bindings.get(_key(identity)) is not installed:
                raise Conflict('changed binding')
            installed.app.check(identity)
            if user:
                grant.check()
                user.accounts.check_confirmation(user.principal, body.confirmation, *confirmation)

        def dispatch():
            with user.publication(), engine_lock, archive.locked(story.slots()):
                if archive.stored(path) != path or archive._stamp(path)[:2] != file_id:
                    raise Conflict('save replaced')
                validate()
                return ticket.dispatch()

        if user:
            grant = _grant(installed)
            confirmation = _confirmation_args(identity, branch, body, _quote(installed, grant, digest))
            grant.budget.check_request(user.user_id, identity, body.request_id, digest)
            validate()
            ticket = model_budget.Ticket(grant, save=identity, request=body.request_id, digest=digest)
            cleanup.callback(ticket.close)
            db.binding = replace(installed.app, turn=installed.app.turn.metered(ticket, dispatch))

        result = None

        def publish(finish):
            nonlocal result
            with db:
                with engine_lock, archive.locked(story.slots()):
                    if archive.stored(path) != path or archive._stamp(path)[:2] != file_id:
                        raise Conflict('save replaced')
                    db.begin(write=True, public_receipt=True, optimistic=True)
                    prior = _receipt(db, branch, body, digest)
                    if prior is not None:
                        result = prior
                        return dict(replayed=True, result=prior)
                    baseline, save_id, position = _baseline(db, path, branch, body.version)
                    if (save_id != identity or position != expected or _binding(baseline, save_id) is not installed):
                        raise Conflict('changed binding or branch')
                receipt = finish()
                if receipt['replayed'] or not receipt['published']:
                    raise Conflict('unexpected internal receipt')
                result = _result(db, path, branch, receipt['result'])
                stored = dict(result, _source_branch=branch, _operation='execution') if user else result
                db.store_receipt(body.request_id, digest, stored)
                # finish's own guard covers native settlement, not the enclosing durable commit.
                with (user.publication() if user else nullcontext(), engine_lock, archive.locked(story.slots()),
                      _result_guard(db, result)):
                    if archive.stored(path) != path or archive._stamp(path)[:2] != file_id:
                        raise Conflict('save replaced')
                    if user:
                        from .capacity import disk_check
                        disk_check(user.root, len(_json(stored).encode()))
                    validate()
                    with grant.active() if user else nullcontext():
                        db.commit()
                return receipt

        # The request-local handle stays open, but no lock or transaction spans inference.
        receipt = db.play(intent, branch=branch, expected=expected, request_id='internal-' + uuid.uuid4().hex,
                          preview=False, agent_version=body.version, publish=publish)
        if result is None:
            raise Conflict('missing publication')
        return result, receipt['replayed']


def execute(name, branch, body):
    user = model_budget.require('execution')
    digest = _digest(branch, body.version, body.intent)
    with workspace(name) as (db, _):
        identity = db.catalog(branch)['save_id']
        prior = _receipt(db, branch, body, digest)
    if prior is not None:
        if user:
            user.recheck()
        return prior, True
    key = (*_key(identity), body.request_id)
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
        if user:
            user.recheck()
        with workspace(name) as (db, _):
            if db.catalog(branch)['save_id'] != identity:
                raise Conflict('save replaced')
            prior = _receipt(db, branch, body, digest)
            if prior is None:
                raise Conflict('missing concurrent receipt')
        if user:
            user.recheck()
        return prior, True
    try:
        outcome = _run(name, branch, body, digest, identity)
        if user:
            user.recheck()
        return outcome
    finally:
        future.set_result(None)
        with _guard:
            del _inflight[key]


@router.post('/saves/{name}/branches/{branch}/turn-executions', tags=['studio'])
def turn_execution(name: str, branch: str, body: Execution, response: Response):
    try:
        result, replay = execute(name, branch, body)
    except (HTTPException, AccountError, FileNotFoundError):
        raise
    except (Conflict, ConflictError, story.VersionConflict, Blocked):
        raise HTTPException(409, '行动受阻或分支已变化，请刷新后核对。') from None
    except Exception:
        raise HTTPException(400, '正式执行未完成，请核对回执、行动与宿主配置。') from None
    response.headers['Idempotency-Replayed'] = str(replay).lower()
    return result
