"""Confirmed Studio execution. Only the short read and publication phases hold locks."""

from concurrent.futures import Future
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
import json
from threading import Lock
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

import archive
import story
import timeline
from native_facts import NativeFacts
from runtime import Conflict
from runtime.store import TimelineStore, turn_policy
from runtime.tasks import Blocked
from .assistant import SECRET, _PrivateRoute
from .service import SQLiteRepository, engine_lock
from .turn_binding import TurnBinding


router = APIRouter(route_class=_PrivateRoute)
_bindings = {}
_inflight = {}
_guard = Lock()


def install(save_id: str, binding: TurnBinding | None):
    """Explicit deployment hook. Loaded data can never register or choose a host."""
    with engine_lock:
        if binding is None:
            _bindings.pop(save_id, None)
        else:
            binding.check()
            _bindings[save_id] = binding


def descriptor(view, identity, regenerate):
    key = turn_policy(view)
    if key is None:
        return None
    binding = _bindings.get(identity)
    enabled = not regenerate and binding is not None and binding.key == key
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
    return view, head, identity, revision


def _binding(view, identity):
    binding = _bindings.get(identity)
    if binding is None or binding.key != turn_policy(view):
        raise HTTPException(503, '本档的正式执行宿主不可用。')
    return binding


def _plan(db, branch, view, head, version, intent, binding, narration='[只读行动校验]'):
    recorder = NativeFacts(binding.sample) if binding.sample is not None else None
    _, trial = story.preview_turn(view.full(), {**intent, 'narration': narration}, db=db, node=head,
                                  agent_version=version, brief=True, recorder=recorder)
    simulation = trial.get('simulation', {})
    director = simulation.get('director', {})
    if (not trial['valid'] or simulation.get('status') == 'interrupted' or director.get('requests')
            or director.get('discarded') or 'building' in trial):
        raise HTTPException(409, '该行动需要先处理原生回合的待决事项。')
    # Only the installed adapter sees the private projection. Never put it in a trial response.
    samples = recorder.rows if recorder is not None else None
    commands = binding.plan(view.hot['controlled_id'], deepcopy(intent),
                            deepcopy(trial['outcomes'] if samples is None else samples))
    if type(commands) is not list or not commands:
        raise ValueError('unbound intent')
    return commands, trial, samples


def assist_boundary(name, branch, body):
    """Never send a bound story to the ordinary draft provider, even without a host."""
    with engine_lock, archive.locked(story.SLOTS):
        path = SQLiteRepository._path(name)
        with story.database(path) as db, db:
            db.execute('BEGIN')
            view, head, identity, _ = _baseline(db, path, branch, body.version, body.regenerate)
            if turn_policy(view) is None:
                if body.execution:
                    raise HTTPException(409, '本档未绑定正式执行。')
                return None
            if not body.execution or body.mode != 'full' or body.regenerate or body.instruction:
                raise HTTPException(409, '本档仅支持确认行动后正式执行。')
            intent = _intent(body.draft)
            binding = _binding(view, identity)
            try:
                rt = binding.open(TimelineStore(db), branch)
                commands, _, _ = _plan(db, branch, view, head, body.version, intent, binding)
                rt.preview(commands)  # pending is private; every bound turn needs confirmation.
            except Blocked:
                return dict(version=body.version, status='blocked')
            except Exception:
                raise HTTPException(400, '无法校验该行动，请检查输入或运行时配置。') from None
            return dict(version=body.version, status='requires_execution', intent=intent)


def _receipt(db, request_id, digest):
    row = db.execute('SELECT digest,result FROM turn_receipts WHERE request_id=?', (request_id,)).fetchone()
    if row:
        if row[0] != digest:
            raise HTTPException(409, 'request_id 已用于不同请求')
        return json.loads(row[1])


def _result(db, path, branch, node, simulation):
    state = timeline.window(db, node)
    version = story.version(path, db, node, state, branch=branch)
    rendered = story.render_turn(state, simulation)
    text = f"{path.stem} {version} {branch} #{node} 步 {state['step']}\n{rendered}\n"
    result = dict(save=path.stem, branch=branch, node=node, step=state['step'], version=version,
                  rendered=rendered, text=text, outcomes=state['turn']['outcomes'], **story.facet_result(state))
    if simulation:
        result['simulation'] = simulation
    return result


def _run(name, branch, body, digest):
    intent = _intent(body.intent)
    with ExitStack() as cleanup:
        with engine_lock, archive.locked(story.SLOTS):
            path = SQLiteRepository._path(name)
            if archive.existing(path) != path:
                raise HTTPException(409, '请先恢复归档再执行正式回合。')
            file_id = archive._stamp(path)[:2]
            db = cleanup.enter_context(story.database(path, 'rw'))
            with db:
                db.execute('BEGIN')
                if prior := _receipt(db, body.request_id, digest):
                    return prior, True
                view, head, identity, revision = _baseline(db, path, branch, body.version)
                binding = _binding(view, identity)
                store = TimelineStore(db)
                runtime = binding.open(store, branch)
                commands, trial, samples = _plan(db, branch, view, head, body.version, intent, binding)
                runtime.preview(commands)

        # No SQLite transaction, engine lock, or directory lock spans inference.
        prepared = runtime.prepare_turn(commands, expected_revision=revision, host=binding.host,
                                        project=binding.project)
        cleanup.callback(prepared.discard)
        facts = prepared.project()
        blocks = prepared.candidate_blocks
        if bool(blocks) != (binding.render is None):
            raise ValueError('ambiguous narrative source')
        narration = ('\n'.join(blocks) if blocks else binding.render(deepcopy(intent), deepcopy(facts)))
        if (type(narration) is not str or not narration.strip() or len(narration.encode()) > 128 * 1024
                or SECRET.search(narration) or binding.validate(deepcopy(intent), facts, narration) is not True):
            raise ValueError('unapproved narration')

        with engine_lock, archive.locked(story.SLOTS), db:
            if archive.stored(path) != path or archive._stamp(path)[:2] != file_id:
                raise HTTPException(409, '存档已变化，请刷新。')
            db.execute('BEGIN IMMEDIATE')
            if prior := _receipt(db, body.request_id, digest):
                return prior, True
            current, tip, save_id, rev = _baseline(db, path, branch, body.version)
            if (tip, save_id, rev) != (head, identity, revision) or _binding(current, save_id) is not binding:
                raise Conflict('changed binding')
            binding.check()
            verified = _plan(db, branch, current, head, body.version, intent, binding, narration)
            if _json(verified) != _json((commands, trial, samples)):
                raise Conflict('native dependencies changed')
            simulation = {}
            with store.bind(branch, expected_revision=revision):
                actual = NativeFacts(binding.sample) if binding.sample is not None else None
                node = timeline.play(db, {**intent, 'narration': narration}, branch=branch,
                                     report=simulation, agent_version=body.version, recorder=actual)
                if actual is not None:
                    outcomes = timeline.reader(db, node).hot['turn']['outcomes']
                    if _json([actual.rows, outcomes]) != _json([samples, trial['outcomes']]):
                        raise Conflict('native occurrence changed')
                prepared.publish(store, branch, revision)
            result = _result(db, path, branch, node, simulation)
            db.execute('INSERT INTO turn_receipts(request_id,digest,result) VALUES (?,?,?)',
                       (body.request_id, digest, _json(result)))
        return result, False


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
        return future.result(), True
    try:
        result, replay = _run(name, branch, body, digest)
        future.set_result(result)
        return result, replay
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
    except (Conflict, Blocked):
        raise HTTPException(409, '行动受阻或分支已变化，请刷新后核对。') from None
    except Exception:
        raise HTTPException(400, '正式执行未完成，请核对回执、行动与宿主配置。') from None
    response.headers['Idempotency-Replayed'] = str(replay).lower()
    return result
