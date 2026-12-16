"""Management endpoints for the v1 API."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request
from pydantic import BaseModel, StrictBool

import engine_bridge as bridge
import resource_library
import user_scope
from story_server.service import engine_lock
from workshop.manager import Conflict, database, profile_manifests


app = APIRouter()


class PackageCreateBody(BaseModel, extra='forbid'):
    revision: str
    name: str


class PackageEditBody(BaseModel, extra='forbid'):
    revision: str
    raw: str | None = None
    resource: dict[str, Any] | None = None
    create: bool = False


class CastingInput(BaseModel, extra='forbid'):
    revision: str | None = None
    profile_id: str | None = None
    lock_id: str | None = None
    start: str | None = None
    player: str | None = None
    answers: dict[str, Any] = {}
    seed: int | None = None
    casting: dict[str, Any] | None = None
    preset: str | None = None


class CastingPreviewBody(CastingInput):
    inspect: StrictBool = False


class CastingPresetBody(BaseModel, extra='forbid'):
    name: str
    casting: dict[str, Any]
    overwrite: StrictBool = False


class CreateSaveBody(CastingInput):
    preset_digest: str | None = None
    name: str
    story_id: str
    switch_to: bool = True
    control: str | None = None


class CopySaveBody(BaseModel):
    target_name: str
    node_id: int | None = None


class BranchBody(BaseModel):
    branch: str
    node_id: int | None = None


class TagBody(BaseModel):
    tag: str
    node_id: int | None = None


def _guard(fn, *args, mutate=False, engine=True, **kwargs):
    try:
        with ExitStack() as stack:
            storage = user_scope.current()
            if mutate and storage is not None:
                stack.enter_context(storage.publication())
            if engine:
                stack.enter_context(engine_lock)
            return fn(*args, **kwargs)
    except bridge.archive.MissingSave as exc:
        raise HTTPException(404, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, '文件不存在' if exc.filename else str(exc)) from exc
    except resource_library.AccessDenied as exc:
        raise HTTPException(403, str(exc)) from exc
    except resource_library.PreconditionFailed as exc:
        raise HTTPException(412, str(exc)) from exc
    except (Conflict, resource_library.RevisionConflict, bridge.casting_presets.PresetConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _opening(fn, *args, profile_id=None, lock_id=None, revision=None, create=False, **kwargs):
    """Choose exactly one resource source, then enter the per-user engine lock."""
    def run():
        storage = user_scope.current()
        with ExitStack() as stack:
            if profile_id is not None or lock_id is not None:
                if not profile_id or not lock_id or revision is not None:
                    raise ValueError('工坊需同时指定 profile_id 和 lock_id，不能混用 revision')
                if storage is not None:
                    if 'workshop' not in storage.features:
                        raise HTTPException(403, '个人工坊组合尚未开放')
                    manifests = stack.enter_context(profile_manifests(profile_id, lock_id))
                else:
                    manager = stack.enter_context(database())
                    manager.db.execute('BEGIN')
                    manifests = manager.manifests(profile_id, lock_id)
                stack.enter_context(bridge.setting.use_manifests(manifests))
                source = {'profile_id': profile_id, 'lock_id': lock_id}
            else:
                if create and storage is not None and not revision:
                    raise ValueError('本地建档需要 revision')
                actual = stack.enter_context(resource_library.scoped_manifests(revision))
                source = {'revision': actual} if actual is not None else {}
            stack.enter_context(engine_lock)
            result = fn(*args, **kwargs)
            if fn is bridge.list_stories:
                result = {'items': result}
            return {**result, **source} if isinstance(result, dict) and not create else result

    return _guard(run, mutate=create, engine=False)


@app.get('/overview')
def api_overview():
    return _opening(bridge.get_overview)


@app.get('/resources')
def api_resources():
    return _guard(resource_library.list_resources, engine=False)


@app.post('/resources')
def api_create_package(body: PackageCreateBody):
    return _guard(resource_library.create_package, body.revision, body.name, mutate=True, engine=False)


@app.get('/catalog/inspect')
def inspect_catalog(command: Literal['schema', 'rulesets', 'card'],
                    target: Literal['snapshot', 'turn', 'card', 'ruleset', 'definitions', 'type-package',
                                    'views', 'view-package'] = 'turn',
                    story: str | None = None, who: str | None = None, tavern: bool = False,
                    ids: list[str] = Query(default=[], max_length=64)):
    """Read the current resource library, never a save's frozen catalog."""
    if command == 'rulesets' and not ids:
        raise HTTPException(400, '请选择规则包')
    args = argparse.Namespace(command=command, target=target, story=story, who=who, tavern=tavern, ids=ids)
    output = []
    _opening(bridge.engine_story.run, args, emit=output.append)
    return {'data': output if command == 'card' and not who else json.loads(output[0])}


@app.post('/resources/{package_id}/validate')
def api_validate_package(package_id: str, body: PackageEditBody):
    return _guard(resource_library.edit_package, package_id, engine=False, **body.model_dump())


@app.put('/resources/{package_id}')
def api_save_package(package_id: str, body: PackageEditBody, request: Request = None):
    view = _guard(resource_library.edit_package, package_id, save=True, mutate=True, engine=False, **body.model_dump())
    if request is not None and view.get('public_only'):
        request.state.public_change = True
    return view


@app.delete('/resources/{package_id}')
def api_delete_package(package_id: str, if_match: Annotated[list[str] | None, Header()] = None):
    if if_match is None:
        raise HTTPException(428, '需要 If-Match')
    if len(if_match) != 1 or not re.fullmatch(r'"[!#-~\x80-\xff]*"', if_match[0]):
        raise HTTPException(400, 'If-Match 必须是单个带双引号的强 ETag')
    return _guard(resource_library.delete_package, package_id, if_match[0][1:-1], mutate=True, engine=False)


@app.get('/stories')
def api_list_stories(profile_id: str | None = None, lock_id: str | None = None, revision: str | None = None):
    return _opening(bridge.list_stories, profile_id=profile_id, lock_id=lock_id, revision=revision)


@app.get('/stories/{story_id}/form')
def api_story_form(story_id: str, start: str | None = None, player: str | None = None,
                   profile_id: str | None = None, lock_id: str | None = None, revision: str | None = None):
    return _opening(bridge.story_creation_form, story_id, start, player, profile_id=profile_id, lock_id=lock_id,
                    revision=revision)


@app.get('/stories/{story_id}/casting')
def api_casting_options(story_id: str, start: str | None = None,
                        profile_id: str | None = None, lock_id: str | None = None, revision: str | None = None):
    return _opening(bridge.casting_options, story_id, start, profile_id=profile_id, lock_id=lock_id, revision=revision)


@app.post('/stories/{story_id}/casting/preview')
def api_preview_casting(story_id: str, body: CastingPreviewBody):
    return _opening(bridge.preview_casting, story_id, **body.model_dump())


@app.get('/casting-presets')
def api_list_casting_presets():
    return {'presets': _guard(bridge.list_casting_presets)}


@app.post('/casting-presets')
def api_save_casting_preset(body: CastingPresetBody):
    return {'presets': _guard(bridge.save_casting_preset, mutate=True, **body.model_dump())}


@app.delete('/casting-presets/{name}')
def api_delete_casting_preset(name: str):
    return {'presets': _guard(bridge.delete_casting_preset, name, mutate=True)}


# ---------------------------------------------------------------------------
# Saves & Storylines
# ---------------------------------------------------------------------------

@app.get('/saves')
def api_list_saves():
    return _guard(bridge.list_saves)


@app.post('/saves/new')
def api_create_save(body: CreateSaveBody):
    if user_scope.current() is not None and (body.preset is None) != (body.preset_digest is None):
        raise HTTPException(400, '选角预设建档需同时提供 preset 和 preset_digest')
    return _opening(bridge.create_new_save, create=True, **body.model_dump())


@app.get('/saves/{name}')
def api_get_save(name: str):
    return _guard(bridge.get_save_detail, name)


@app.get('/saves/{name}/timeline')
def api_get_save_timeline(
    name: str,
    limit: Annotated[int, Query(ge=1, le=bridge.TIMELINE_MAX)] = bridge.TIMELINE_DEFAULT,
    cursor: str | None = None,
    ancestor: Annotated[int | None, Query(ge=0)] = None,
    q: str | None = None,
):
    return _guard(bridge.get_save_timeline, name, limit=limit, cursor=cursor, ancestor=ancestor, q=q)


@app.get('/saves/{name}/nodes/{node_id}')
def api_get_save_node(name: str, node_id: int):
    return _guard(bridge.get_save_node, name, node_id)


@app.get('/saves/{name}/diff')
def api_diff_save_nodes(name: str, left: int = Query(...), right: int = Query(...)):
    return _guard(bridge.diff_save_nodes, name, left, right)


@app.post('/saves/{name}/switch')
def api_switch_save(name: str):
    return _guard(bridge.switch_save, name, mutate=True)


@app.post('/saves/{name}/checkout')
def api_checkout_branch(name: str, body: BranchBody):
    return _guard(bridge.checkout_branch, name, body.branch, mutate=True)


@app.post('/saves/{name}/fork')
def api_fork_branch(name: str, body: BranchBody):
    return _guard(bridge.fork_branch, name, body.branch, body.node_id, mutate=True)


@app.post('/saves/{name}/tag')
def api_tag_node(name: str, body: TagBody):
    return _guard(bridge.tag_node, name, body.tag, body.node_id, mutate=True)


@app.post('/saves/{name}/undo')
def api_undo_save(name: str):
    return _guard(bridge.undo_save, name, mutate=True)


@app.post('/saves/{name}/copy')
def api_copy_save(name: str, body: CopySaveBody):
    return _guard(bridge.copy_save, name, body.target_name, body.node_id, mutate=True)


class ControlBody(BaseModel):
    who: str


@app.post('/saves/{name}/control')
def api_control_save(name: str, body: ControlBody):
    return _guard(bridge.control_save, name, body.who, mutate=True)


@app.delete('/saves/{name}')
def api_delete_save(name: str):
    return _guard(bridge.delete_save, name, mutate=True)


