"""Management endpoints shared by the v1 API and the legacy Admin UI."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

import engine_bridge as bridge
from story_server.service import engine_lock


app = APIRouter()


class PayloadBody(BaseModel):
    raw: str | None = None
    data: dict[str, Any] | None = None


class CreateCardBody(PayloadBody):
    id: str


class CreateWorldBody(BaseModel):
    id: str
    name: str
    currency: str


class CreateStoryBody(PayloadBody):
    id: str


class LoreSimulateBody(BaseModel):
    query: str = ''


class CreateSaveBody(BaseModel):
    name: str
    story_id: str
    start: str | None = None
    player: str | None = None
    answers: dict[str, Any] = {}
    seed: int | None = None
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


def _guard(fn, *args, **kwargs):
    try:
        with engine_lock:
            return fn(*args, **kwargs)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get('/overview')
def api_overview():
    return _guard(bridge.get_overview)


# ---------------------------------------------------------------------------
# Characters & Presets
# ---------------------------------------------------------------------------

@app.get('/cards')
def api_list_cards(kind: Literal['character', 'preset'] = Query('character')):
    return {'items': _guard(bridge.list_cards, kind)}


@app.post('/cards')
def api_create_card(body: CreateCardBody, kind: Literal['character', 'preset'] = Query('character')):
    return _guard(bridge.save_card, kind, body.id, raw=body.raw, data=body.data, create=True)


@app.put('/cards/{card_id}')
def api_save_card(card_id: str, body: PayloadBody, kind: Literal['character', 'preset'] = Query('character')):
    return _guard(bridge.save_card, kind, card_id, raw=body.raw, data=body.data, create=False)


@app.post('/cards/{card_id}/validate')
def api_validate_card(card_id: str, body: PayloadBody, kind: Literal['character', 'preset'] = Query('character')):
    return _guard(bridge.validate_card, kind, card_id, raw=body.raw, data=body.data)


@app.delete('/cards/{card_id}')
def api_delete_card(card_id: str, kind: Literal['character', 'preset'] = Query('character')):
    _guard(bridge.delete_card, kind, card_id)
    return {'ok': True}


@app.get('/cards/{card_id}/tavern')
def api_export_tavern(card_id: str, kind: Literal['character', 'preset'] = Query('character')):
    return _guard(bridge.export_tavern, kind, card_id)


# ---------------------------------------------------------------------------
# Worlds
# ---------------------------------------------------------------------------

@app.get('/worlds')
def api_list_worlds():
    return {'items': _guard(bridge.list_worlds)}


@app.post('/worlds')
def api_create_world(body: CreateWorldBody):
    return _guard(bridge.create_world, body.id, body.name, body.currency)


@app.put('/worlds/{world_id}/{file_kind}')
def api_save_world_file(world_id: str, file_kind: Literal['world', 'lorebook', 'scenes'], body: PayloadBody):
    return _guard(bridge.save_world_file, world_id, file_kind, raw=body.raw, data=body.data)


@app.post('/worlds/{world_id}/{file_kind}/validate')
def api_validate_world_file(world_id: str, file_kind: Literal['world', 'lorebook', 'scenes'], body: PayloadBody):
    return _guard(bridge.validate_world_file, world_id, file_kind, raw=body.raw, data=body.data)


@app.post('/worlds/{world_id}/lorebook/simulate')
def api_simulate_lorebook(world_id: str, body: LoreSimulateBody):
    return {'matches': _guard(bridge.simulate_lorebook, world_id, body.query)}


@app.delete('/worlds/{world_id}')
def api_delete_world(world_id: str):
    _guard(bridge.delete_world, world_id)
    return {'ok': True}


# ---------------------------------------------------------------------------
# Stories
# ---------------------------------------------------------------------------

@app.get('/stories')
def api_list_stories():
    return {'items': _guard(bridge.list_stories)}


@app.post('/stories')
def api_create_story(body: CreateStoryBody):
    return _guard(bridge.save_story, body.id, raw=body.raw, data=body.data, create=True)


@app.put('/stories/{story_id}')
def api_save_story(story_id: str, body: PayloadBody):
    return _guard(bridge.save_story, story_id, raw=body.raw, data=body.data, create=False)


@app.post('/stories/{story_id}/validate')
def api_validate_story(story_id: str, body: PayloadBody):
    return _guard(bridge.validate_story, story_id, raw=body.raw, data=body.data)


@app.delete('/stories/{story_id}')
def api_delete_story(story_id: str):
    _guard(bridge.delete_story, story_id)
    return {'ok': True}


@app.get('/stories/{story_id}/form')
def api_story_form(story_id: str, start: str | None = None, player: str | None = None):
    return _guard(bridge.story_creation_form, story_id, start, player)


# ---------------------------------------------------------------------------
# Saves & Storylines
# ---------------------------------------------------------------------------

@app.get('/saves')
def api_list_saves():
    return _guard(bridge.list_saves)


@app.post('/saves/new')
def api_create_save(body: CreateSaveBody):
    return _guard(
        bridge.create_new_save,
        body.name,
        body.story_id,
        body.start,
        body.player,
        body.answers,
        body.seed,
        body.switch_to,
        body.control,
    )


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


