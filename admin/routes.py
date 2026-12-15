"""Management endpoints for the v1 API."""

from __future__ import annotations

import argparse
import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, StrictBool

import engine_bridge as bridge
import resource_library
from story_server.service import engine_lock
from workshop.manager import Conflict, database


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


def _guard(fn, *args, profile_id=None, lock_id=None, **kwargs):
    try:
        with engine_lock:
            if profile_id is not None or lock_id is not None:
                with database() as manager:
                    manager.db.execute('BEGIN')
                    manifests = manager.manifests(profile_id, lock_id)
                    with bridge.setting.use_manifests(manifests):
                        return fn(*args, **kwargs)
            return fn(*args, **kwargs)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (Conflict, resource_library.RevisionConflict, bridge.casting_presets.PresetConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get('/overview')
def api_overview():
    return _guard(bridge.get_overview)


@app.get('/resources')
def api_resources():
    return _guard(resource_library.list_resources)


@app.post('/resources')
def api_create_package(body: PackageCreateBody):
    return _guard(resource_library.create_package, body.revision, body.name)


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
    _guard(bridge.engine_story.run, args, emit=output.append)
    return {'data': output if command == 'card' and not who else json.loads(output[0])}


@app.post('/resources/{package_id}/validate')
def api_validate_package(package_id: str, body: PackageEditBody):
    return _guard(resource_library.edit_package, package_id, **body.model_dump())


@app.put('/resources/{package_id}')
def api_save_package(package_id: str, body: PackageEditBody):
    return _guard(resource_library.edit_package, package_id, save=True, **body.model_dump())


@app.get('/stories')
def api_list_stories(profile_id: str | None = None, lock_id: str | None = None):
    return {'items': _guard(bridge.list_stories, profile_id=profile_id, lock_id=lock_id)}


@app.get('/stories/{story_id}/form')
def api_story_form(story_id: str, start: str | None = None, player: str | None = None,
                   profile_id: str | None = None, lock_id: str | None = None):
    return _guard(bridge.story_creation_form, story_id, start, player, profile_id=profile_id, lock_id=lock_id)


@app.get('/stories/{story_id}/casting')
def api_casting_options(story_id: str, start: str | None = None,
                        profile_id: str | None = None, lock_id: str | None = None):
    return _guard(bridge.casting_options, story_id, start, profile_id=profile_id, lock_id=lock_id)


@app.post('/stories/{story_id}/casting/preview')
def api_preview_casting(story_id: str, body: CastingPreviewBody):
    return _guard(bridge.preview_casting, story_id, **body.model_dump())


@app.get('/casting-presets')
def api_list_casting_presets():
    return {'presets': _guard(bridge.list_casting_presets)}


@app.post('/casting-presets')
def api_save_casting_preset(body: CastingPresetBody):
    return {'presets': _guard(bridge.save_casting_preset, **body.model_dump())}


@app.delete('/casting-presets/{name}')
def api_delete_casting_preset(name: str):
    return {'presets': _guard(bridge.delete_casting_preset, name)}


# ---------------------------------------------------------------------------
# Saves & Storylines
# ---------------------------------------------------------------------------

@app.get('/saves')
def api_list_saves():
    return _guard(bridge.list_saves)


@app.post('/saves/new')
def api_create_save(body: CreateSaveBody):
    return _guard(bridge.create_new_save, **body.model_dump())


@app.get('/saves/{name}')
def api_get_save(name: str):
    return _guard(bridge.get_save_detail, name)


@app.get('/saves/{name}/nodes/{node_id}')
def api_get_save_node(name: str, node_id: int):
    return _guard(bridge.get_save_node, name, node_id)


@app.get('/saves/{name}/diff')
def api_diff_save_nodes(name: str, left: int = Query(...), right: int = Query(...)):
    return _guard(bridge.diff_save_nodes, name, left, right)


@app.post('/saves/{name}/switch')
def api_switch_save(name: str):
    return _guard(bridge.switch_save, name)


@app.post('/saves/{name}/checkout')
def api_checkout_branch(name: str, body: BranchBody):
    return _guard(bridge.checkout_branch, name, body.branch)


@app.post('/saves/{name}/fork')
def api_fork_branch(name: str, body: BranchBody):
    return _guard(bridge.fork_branch, name, body.branch, body.node_id)


@app.post('/saves/{name}/tag')
def api_tag_node(name: str, body: TagBody):
    return _guard(bridge.tag_node, name, body.tag, body.node_id)


@app.post('/saves/{name}/undo')
def api_undo_save(name: str):
    return _guard(bridge.undo_save, name)


@app.post('/saves/{name}/copy')
def api_copy_save(name: str, body: CopySaveBody):
    return _guard(bridge.copy_save, name, body.target_name, body.node_id)


class ControlBody(BaseModel):
    who: str


@app.post('/saves/{name}/control')
def api_control_save(name: str, body: ControlBody):
    return _guard(bridge.control_save, name, body.who)


@app.delete('/saves/{name}')
def api_delete_save(name: str):
    return _guard(bridge.delete_save, name)


