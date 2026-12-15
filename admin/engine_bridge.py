"""Bridge between the FastAPI admin server and the story engine modules."""

from __future__ import annotations

import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from typing import Any

from pydantic import ValidationError
import yaml

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / 'engine'
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import archive  # noqa: E402
import casting as casting_engine  # noqa: E402
import casting_presets  # noqa: E402
import contracts  # noqa: E402
import creation  # noqa: E402
import narrative  # noqa: E402
import resource_catalog  # noqa: E402
import setting  # noqa: E402
import state as engine_state  # noqa: E402
import story as engine_story  # noqa: E402
import timeline as tree  # noqa: E402
from type_modules import reflect  # noqa: E402



ID_PATTERN = re.compile(r'^[a-z][a-z0-9_-]{0,47}$')
SLOT_PATTERN = re.compile(r'^[\w-][\w -]{0,47}$')


def validate_identifier(value: str, label: str = 'ID') -> str:
    if not ID_PATTERN.fullmatch(value):
        raise ValueError(f'{label} 必须为小写字母开头，仅含小写字母/数字/下划线/连字符（1~48位）：{value!r}')
    return value


def validate_slot_name(name: str) -> str:
    if not SLOT_PATTERN.fullmatch(name) or name.endswith(' ') or '/' in name or '\\' in name or name in ('.', '..'):
        raise ValueError(f'存档名无效：{name!r}')
    return name


_resource_stamps: dict[str, dict[Path, tuple[int, ...]]] = {}


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    # Include replacements and in-place edits that preserve size and mtime.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_rules() -> None:
    try:
        digest = contracts.source_digest()
    except OSError as exc:
        raise ValueError('无法读取类型规则源码，请检查文件并重启服务') from exc
    if digest != contracts.SOURCE_DIGEST:
        raise ValueError('类型规则源码已变更，请重启服务以加载新规则')


def _files(root: Path, pattern: str, *, follow_symlinks: bool = True) -> dict[Path, tuple[int, ...]]:
    files = {}
    for path in root.glob(pattern):
        try:
            info = path.stat(follow_symlinks=follow_symlinks)
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            files[path] = _stamp(info)
    return files


def refresh_engine_caches(force: bool = False) -> None:
    _check_rules()
    content = resource_catalog.ROOT
    current = {}
    for root in (content, resource_catalog.player_root(content)):
        if resource_catalog._linked(root):
            raise ValueError(f'资源根目录不允许符号链接：{root}')
        current.update(_files(root, '*/package.yaml', follow_symlinks=False))
    if force or current != _resource_stamps.get('content'):
        setting.library.cache_clear()
        setting.world.cache_clear()
        setting.story.cache_clear()
        _resource_stamps['content'] = current


def list_stories() -> list[dict[str, Any]]:
    refresh_engine_caches()
    items = []
    for key in setting.story_ids():
        config = setting.story(key)
        errors = []
        try:
            creation.questionnaire(config, config.default_start)
        except ValueError as exc:
            errors = _format_errors(exc)
        items.append({'id': key, 'name': config.name, 'world': config.world, 'default_start': config.default_start,
                      'data': config.model_dump(mode='json'), 'validation': {'valid': not errors, 'errors': errors}})
    return items


def get_overview() -> dict[str, Any]:
    refresh_engine_caches()
    library = setting.library()
    return {'counts': {key: len(library[key]) for key in ('packages', 'resources')},
            'active_slot': _active_slot_name()}


def _format_errors(exc: Exception) -> list[str]:
    if isinstance(exc, ValidationError):
        out = []
        for err in exc.errors():
            loc = '.'.join(str(part) for part in err.get('loc', ())) or '<root>'
            out.append(f'{loc}: {err.get("msg", str(err))}')
        return out
    return [str(exc)]


def _dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=120)


def slots_lock():
    return archive.locked(engine_story.SLOTS)


def story_creation_form(story_id: str, start: str | None = None, player: str | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    config = setting.story(story_id)
    return creation.questionnaire(config, start or config.default_start, player)


def casting_options(story_id: str, start: str | None = None) -> dict:
    refresh_engine_caches()
    return casting_engine.options(story_id, start=start)


def _resolve_casting(casting: dict | None, preset: str | None) -> dict | None:
    if preset is not None:
        if casting is not None:
            raise ValueError('casting 和 preset 不能同时指定')
        return casting_presets.get(engine_story.SLOTS, preset)
    return None if casting is None else casting_engine.validate(casting)


def preview_casting(story_id: str, start=None, player=None, answers=None, seed=None, casting=None, preset=None,
                    *, inspect: bool = False) -> dict:
    refresh_engine_caches()
    return casting_engine.preview(story_id, start=start, player=player, answers=answers, seed=seed,
                                  casting=_resolve_casting(casting, preset), inspect=inspect)


def list_casting_presets() -> dict:
    return casting_presets.list_presets(engine_story.SLOTS)


def save_casting_preset(name: str, casting: dict, overwrite: bool = False) -> dict:
    return casting_presets.save(engine_story.SLOTS, name, casting, overwrite)


def delete_casting_preset(name: str) -> dict:
    return casting_presets.delete(engine_story.SLOTS, name)


# ---------------------------------------------------------------------------
# Saves & Storylines
# ---------------------------------------------------------------------------

def _active_slot_name() -> str | None:
    return engine_story.active_name()


def _slot_path(name: str) -> Path:
    return engine_story.slot(validate_slot_name(name))


def _open_db(path: Path, mode: str = 'ro'):
    return engine_story.database(path, mode=mode)


def _node_summaries(db: sqlite3.Connection) -> tuple[str, int, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    branch, head, _ = tree.active(db)
    branches = [
        {'name': name, 'head': node, 'step': step, 'active': name == branch}
        for name, node, step in db.execute('SELECT name, id, step FROM branches JOIN nodes ON id=head ORDER BY name')
    ]
    tags = [
        {'name': name, 'node': node, 'step': step}
        for name, node, step in db.execute('SELECT name, id, step FROM tags JOIN nodes ON id=node ORDER BY name')
    ]
    by_node_branches: dict[int, list[str]] = {}
    for b in branches:
        by_node_branches.setdefault(b['head'], []).append(b['name'])
    by_node_tags: dict[int, list[str]] = {}
    for t in tags:
        by_node_tags.setdefault(t['node'], []).append(t['name'])

    nodes: list[dict[str, Any]] = []
    for node_id, parent_id, step, summary in tree.summaries(db):
        turn = summary.get('turn') or {}
        nodes.append({
            'id': node_id,
            'parent_id': parent_id,
            'step': step,
            'time_label': engine_story.time_label(summary),
            'location': (summary.get('world') or {}).get('location'),
            'input': turn.get('input', ''),
            'narration_preview': narrative.plain(turn.get('narration', ''))[:120],
            'branches': by_node_branches.get(node_id, []),
            'tags': by_node_tags.get(node_id, []),
            'is_head': node_id == head,
        })
    return branch, head, branches, tags, nodes


def _build_node_detail(path: Path, db: sqlite3.Connection, node_id: int) -> dict[str, Any]:
    branch, _, _ = tree.active(db)
    view = tree.reader(db, node_id)
    snap = view.full()
    panel_items = engine_story.panel(snap)

    perceptions = {}
    for who in snap.get('characters', {}):
        try:
            perceptions[who] = engine_story.observer_view(snap, who, view)
        except Exception as exc:
            perceptions[who] = {'error': str(exc)}

    try:
        version_token = engine_story.view_version(path, db, node_id, snap, view)
    except Exception:
        version_token = None

    return {
        'slot': path.stem,
        'active_branch': branch,
        'node': node_id,
        'version': version_token,
        'time_label': engine_story.time_label(snap),
        'narration_plain': narrative.plain(snap['turn']['narration']),
        'panel': panel_items,
        'types': reflect(snap),
        'perceptions': perceptions,
        'snapshot': snap,
    }


def list_saves() -> dict[str, Any]:
    refresh_engine_caches()
    items: list[dict[str, Any]] = []
    with slots_lock():
        active_name = _active_slot_name()
        for name in archive.names(engine_story.SLOTS):
            item = {'name': name, 'active': name == active_name}
            items.append(item)
            try:
                path = _slot_path(name)
                item['archived'] = archive.existing(path) != path
                with engine_story.database(path, check_version=False) as db:
                    ver = db.execute('PRAGMA user_version').fetchone()[0]
                    item['user_version'] = ver
                    if ver != tree.DB_VERSION:
                        item['error'] = f'不支持的数据库格式（user_version={ver}，需要 {tree.DB_VERSION}）'
                        continue
                    branch, head, _ = tree.active(db)
                    summary = tree.summary(db, head)
                    node_count = db.execute('SELECT COUNT(*) FROM nodes').fetchone()[0]
                    branch_count = db.execute('SELECT COUNT(*) FROM branches').fetchone()[0]
                item.update({
                    'story_id': summary.get('story_id'),
                    'world_id': summary.get('world_id'),
                    'origin': summary.get('origin'),
                    'active_branch': branch,
                    'head_node': head,
                    'step': summary.get('step'),
                    'time_label': engine_story.time_label(summary),
                    'location': (summary.get('world') or {}).get('location'),
                    'node_count': node_count,
                    'branch_count': branch_count,
                    'error': None,
                })
            except Exception as exc:
                item['error'] = str(exc)
    return {'active_slot': active_name, 'saves': items}


def get_save_detail(name: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db:
        active_name = _active_slot_name()
        archived = archive.existing(path) != path
        branch, head, branches, tags, nodes = _node_summaries(db)
        head_detail = _build_node_detail(path, db, head)
    return {
        'name': name,
        'active': name == active_name,
        'archived': archived,
        'active_branch': branch,
        'head_node': head,
        'branches': branches,
        'tags': tags,
        'nodes': nodes,
        'head_detail': head_detail,
    }


def get_save_node(name: str, node_id: int) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db:
        return _build_node_detail(path, db, node_id)


def diff_save_nodes(name: str, left_id: int, right_id: int) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db:
        left = tree.load(db, left_id)
        right = tree.load(db, right_id)
        lines = list(tree.diff(left, right))
    return {'left': left_id, 'right': right_id, 'diffs': lines}


def switch_save(name: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock():
        archive.regular(engine_story.ACTIVE)
        with _open_db(path, 'rw') as db:
            tree.load(db, tree.active(db)[1])
        engine_story.select(path)
    return {'active_slot': name}


def create_new_save(
    name: str,
    story_id: str,
    start: str | None = None,
    player: str | None = None,
    answers: dict[str, Any] | None = None,
    seed: int | None = None,
    switch_to: bool = True,
    control: str | None = None,
    casting: dict | None = None,
    preset: str | None = None,
) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    resolved = _resolve_casting(casting, preset)
    with slots_lock():
        if switch_to:
            archive.regular(engine_story.ACTIVE)
        ns = type('Args', (), {
            'command': 'new', 'name': name, 'story': story_id,
            'start': start, 'player': player, 'answers': answers or {}, 'seed': seed, 'control': control,
            'casting': resolved,
        })()
        engine_story.create(path, ns)
        if switch_to:
            engine_story.select(path)
    return get_save_detail(name)


def copy_save(source_name: str, target_name: str, node_id: int | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    src_path = _slot_path(source_name)
    dst_path = _slot_path(target_name)
    with slots_lock():
        with _open_db(src_path) as source:
            target_node = node_id if node_id is not None else tree.active(source)[1]
            with _open_db(dst_path, 'rwc') as dest, dest:
                tree.schema(dest)
                tree.export(source, dest, target_node)
    return get_save_detail(target_name)


def checkout_branch(name: str, branch: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.execute('BEGIN IMMEDIATE')
        tree.checkout(db, branch)
    return get_save_detail(name)


def fork_branch(name: str, branch: str, node_id: int | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.execute('BEGIN IMMEDIATE')
        target = node_id if node_id is not None else tree.active(db)[1]
        tree.mark(db, branch, target, branch=True)
    return get_save_detail(name)


def tag_node(name: str, tag: str, node_id: int | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.execute('BEGIN IMMEDIATE')
        target = node_id if node_id is not None else tree.active(db)[1]
        tree.mark(db, tag, target, branch=False)
    return get_save_detail(name)


def undo_save(name: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.execute('BEGIN IMMEDIATE')
        head = tree.active(db)[1]
        parent_id = tree.parent(db, head)
        tree.move(db, parent_id)
    return get_save_detail(name)


def control_save(name: str, who: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.execute('BEGIN IMMEDIATE')
        head = tree.active(db)[1]
        snap = tree.load(db, head)
        next_state = engine_state.switch_control(snap, who)
        tree.append(db, next_state, snap)
    return get_save_detail(name)


def delete_save(name: str) -> dict[str, Any]:
    _check_rules()
    path = _slot_path(name)
    with slots_lock():
        active = _active_slot_name()
        archive.delete(path)
        if active == name:
            engine_story.ACTIVE.unlink()
    return list_saves()
