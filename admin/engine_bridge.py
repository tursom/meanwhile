"""Bridge between the FastAPI admin server and the story engine modules."""

from __future__ import annotations

from base64 import urlsafe_b64decode, urlsafe_b64encode
from functools import wraps
import hmac
import os
from pathlib import Path
import re
import secrets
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
import creation  # noqa: E402
import narrative  # noqa: E402
import resource_catalog  # noqa: E402
import setting  # noqa: E402
import state as engine_state  # noqa: E402
import story as engine_story  # noqa: E402
import timeline as tree  # noqa: E402
import user_scope  # noqa: E402
from type_modules import reflect  # noqa: E402
from type_system.registry import digest  # noqa: E402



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
    if user_scope.current() is not None:
        return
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


def _local_library(fn):
    """Direct bridge callers need a snapshot too. Never replace an explicit combination."""
    @wraps(fn)
    def call(*args, **kwargs):
        if user_scope.current() is not None and not setting.has_library():
            from resource_library import scoped_manifests
            with scoped_manifests():
                return fn(*args, **kwargs)
        return fn(*args, **kwargs)
    return call


@_local_library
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


@_local_library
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
    return archive.locked(engine_story.slots())


@_local_library
def story_creation_form(story_id: str, start: str | None = None, player: str | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    config = setting.story(story_id)
    return creation.questionnaire(config, start or config.default_start, player)


@_local_library
def casting_options(story_id: str, start: str | None = None) -> dict:
    refresh_engine_caches()
    return casting_engine.options(story_id, start=start)


def _resolve_casting(casting: dict | None, preset: str | None) -> dict | None:
    if preset is not None:
        if casting is not None:
            raise ValueError('casting 和 preset 不能同时指定')
        return casting_presets.get(engine_story.slots(), preset)
    return None if casting is None else casting_engine.validate(casting)


@_local_library
def preview_casting(story_id: str, start=None, player=None, answers=None, seed=None, casting=None, preset=None,
                    *, inspect: bool = False) -> dict:
    refresh_engine_caches()
    resolved = _resolve_casting(casting, preset)
    result = casting_engine.preview(story_id, start=start, player=player, answers=answers, seed=seed,
                                    casting=resolved, inspect=inspect)
    if preset is not None:
        result['preset_digest'] = digest([preset, resolved])
    return result


def list_casting_presets() -> dict:
    return casting_presets.list_presets(engine_story.slots())


def save_casting_preset(name: str, casting: dict, overwrite: bool = False) -> dict:
    return casting_presets.save(engine_story.slots(), name, casting, overwrite)


def delete_casting_preset(name: str) -> dict:
    return casting_presets.delete(engine_story.slots(), name)


# ---------------------------------------------------------------------------
# Saves & Storylines
# ---------------------------------------------------------------------------

def _active_slot_name() -> str | None:
    return engine_story.active_name()


def _slot_path(name: str) -> Path:
    return engine_story.slot(validate_slot_name(name))


def _open_db(path: Path, mode: str = 'ro'):
    return engine_story.database(path, mode=mode)


TIMELINE_DEFAULT = 128
TIMELINE_MAX = 256
_CURSOR_KEY = secrets.token_bytes(32)


def _matches_node(node, query):
    fields = (str(node['id']), node['input'], node['narration_preview'], node['location'],
              node['time_label'], *node['tags'], *node['branches'])
    return any(value and query in value.casefold() for value in fields)


def _timeline_rows(path, db, info, limit, cursor, ancestor, query):
    if not 1 <= limit <= TIMELINE_MAX:
        raise ValueError(f'分页大小须在 1 到 {TIMELINE_MAX} 之间')
    if ancestor is not None and not 0 <= ancestor < info['next']:
        raise ValueError('时间线起始节点无效')
    # Include the scoped path even for identical copies of the same database.
    scope = digest([str(path), info['save_id'], info['next'], info['active'], info.get('active_revision'),
                    info['branches'], info['tags'], ancestor, query])

    def sign(token):
        return hmac.digest(_CURSOR_KEY, (scope + token).encode(), 'sha256').hex()

    position = None
    if cursor is not None:
        signature, separator, token = cursor.partition('.')
        if not separator or not cursor.isascii() or not hmac.compare_digest(signature, sign(token)):
            raise ValueError('时间线游标无效或已过期，请从首页重新读取')
        position = urlsafe_b64decode(token).decode()

    # Filter one bounded source page. Even an empty result can have a continuation.
    rows, following = tree.node_page(db, limit=limit, cursor=position, ancestor=ancestor,
                                     reverse=True, summaries=True)
    if following is None:
        return rows, None
    token = urlsafe_b64encode(following.encode()).decode()
    return rows, f'{sign(token)}.{token}'


def _timeline_page(path, db, info, *, limit=TIMELINE_DEFAULT, cursor=None, ancestor=None, q=None):
    query = (q or '').strip().casefold()
    rows, next_cursor = _timeline_rows(path, db, info, limit, cursor, ancestor, query)
    head = info['branches'][info['active']]['head']
    by_node_branches: dict[int, list[str]] = {}
    for name, pos in sorted(info['branches'].items()):
        by_node_branches.setdefault(pos['head'], []).append(name)
    by_node_tags: dict[int, list[str]] = {}
    for name, node_id in sorted(info['tags'].items()):
        by_node_tags.setdefault(node_id, []).append(name)

    nodes: list[dict[str, Any]] = []
    for node_id, parent_id, step, summary in rows:
        turn = summary.get('turn') or {}
        node = {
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
        }
        if not query or _matches_node(node, query):
            nodes.append(node)
    return {'nodes': nodes, 'node_count': tree.node_count(db), 'next_cursor': next_cursor}


def _references(db, info, nodes):
    steps = {node['id']: node['step'] for node in nodes}

    def step(node_id):
        if node_id not in steps:
            # Off-page branch heads and tags need only the referenced record.
            steps[node_id] = next(tree.ancestors(db, node_id, limit=1))[1]
        return steps[node_id]

    branches = [{'name': name, 'head': pos['head'], 'active': name == info['active'], 'step': step(pos['head'])}
                for name, pos in sorted(info['branches'].items())]
    tags = [{'name': name, 'node': node, 'step': step(node)} for name, node in sorted(info['tags'].items())]
    return branches, tags


def _build_node_detail(path: Path, db, node_id: int) -> dict[str, Any]:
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
        for name in archive.names(engine_story.slots()):
            item = {'name': name, 'active': name == active_name}
            items.append(item)
            try:
                path = _slot_path(name)
                item['archived'] = archive.existing(path) != path
                with _open_db(path) as db, db:
                    db.begin()
                    item['user_version'] = archive.DB_VERSION
                    info = db.catalog()
                    branch = info['active']
                    head = info['branches'][branch]['head']
                    summary = tree.summary(db, head)
                    node_count = tree.node_count(db)
                    branch_count = info['branch_count']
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
            except archive.UnsupportedFormat as exc:
                item.update(user_version=exc.user_version, error=str(exc))
            except Exception as exc:
                item['error'] = str(exc)
    return {'active_slot': active_name, 'saves': items}


def get_save_detail(name: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db, db:
        db.begin()
        active_name = _active_slot_name()
        archived = archive.existing(path) != path
        info = db.info()
        branch = info['active']
        head = info['branches'][branch]['head']
        page = _timeline_page(path, db, info)
        page['nodes'].reverse()
        branches, tags = _references(db, info, page['nodes'])
        head_detail = _build_node_detail(path, db, head)
    return {
        'name': name,
        'active': name == active_name,
        'archived': archived,
        'active_branch': branch,
        'head_node': head,
        'branches': branches,
        'tags': tags,
        **page,
        'head_detail': head_detail,
    }


def get_save_timeline(name: str, *, limit: int = TIMELINE_DEFAULT, cursor: str | None = None,
                      ancestor: int | None = None, q: str | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db, db:
        db.begin()
        return _timeline_page(path, db, db.info(), limit=limit, cursor=cursor, ancestor=ancestor, q=q)


def get_save_node(name: str, node_id: int) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db, db:
        db.begin()
        return _build_node_detail(path, db, node_id)


def diff_save_nodes(name: str, left_id: int, right_id: int) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path) as db, db:
        db.begin()
        left = tree.load(db, left_id)
        right = tree.load(db, right_id)
        lines = list(tree.diff(left, right))
    return {'left': left_id, 'right': right_id, 'diffs': lines}


def switch_save(name: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock():
        archive.regular(engine_story.active_path())
        with _open_db(path, 'rw') as db, db:
            db.begin()
            tree.load(db, tree.active(db)[1])
        engine_story.select(path)
    return {'active_slot': name}


@_local_library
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
    preset_digest: str | None = None,
) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock():
        resolved = _resolve_casting(casting, preset)
        if preset_digest is not None and preset_digest != digest([preset, resolved]):
            raise casting_presets.PresetConflict('选角预设已变化，请重新预览')
        if switch_to:
            archive.regular(engine_story.active_path())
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
        with _open_db(src_path) as source, source:
            source.begin()
            target_node = node_id if node_id is not None else tree.active(source)[1]
            with _open_db(dst_path, 'rwc') as dest, dest:
                tree.schema(dest)
                tree.export(source, dest, target_node)
    return get_save_detail(target_name)


def checkout_branch(name: str, branch: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.begin(write=True)
        tree.checkout(db, branch)
    return get_save_detail(name)


def fork_branch(name: str, branch: str, node_id: int | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.begin(write=True)
        target = node_id if node_id is not None else tree.active(db)[1]
        tree.mark(db, branch, target, branch=True)
    return get_save_detail(name)


def tag_node(name: str, tag: str, node_id: int | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.begin(write=True)
        target = node_id if node_id is not None else tree.active(db)[1]
        tree.mark(db, tag, target, branch=False)
    return get_save_detail(name)


def undo_save(name: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.begin(write=True)
        head = tree.active(db)[1]
        parent_id = tree.parent(db, head)
        tree.move(db, parent_id)
    return get_save_detail(name)


def control_save(name: str, who: str) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock(), _open_db(path, 'rw') as db, db:
        db.begin(write=True)
        head = tree.active(db)[1]
        snap = tree.load(db, head)
        next_state = engine_state.switch_control(snap, who)
        tree.append(db, next_state, snap)
    return get_save_detail(name)


def delete_save(name: str) -> dict[str, Any]:
    path = _slot_path(name)
    with slots_lock():
        active = _active_slot_name()
        archive.delete(path)
        if active == name:
            engine_story.active_path().unlink()
    return list_saves()
