"""Bridge between the FastAPI admin server and the story engine modules."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
from typing import Any, Literal

from pydantic import ValidationError
import yaml

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / 'engine'
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import archive  # noqa: E402
import contracts  # noqa: E402
import creation  # noqa: E402
import profiles  # noqa: E402
import scenes  # noqa: E402
import setting  # noqa: E402
import state as engine_state  # noqa: E402
import story as engine_story  # noqa: E402
import timeline as tree  # noqa: E402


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
_verified_rules: tuple[Path, tuple[int, ...], str] | None = None


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    # Include replacements and in-place edits that preserve size and mtime.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _check_rules(force: bool = False) -> None:
    global _verified_rules
    path = ENGINE_DIR / 'types.yaml'
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('types.yaml 不是普通文件，请检查文件并重启服务')
        signature = path, _stamp(info), contracts.RULES.digest
        if not force and signature == _verified_rules:
            return
        _verified_rules = None
        # Contracts compiles the raw bytes once; several modules bind RULES at import.
        if hashlib.sha256(path.read_bytes()).hexdigest() != contracts.RULES.digest:
            raise ValueError('types.yaml 已变更，请重启服务以加载新规则')
    except OSError as exc:
        raise ValueError('无法读取 types.yaml，请检查文件并重启服务') from exc
    _verified_rules = signature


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
    """Check disk resources at serialized request boundaries, before using the engine."""
    global _resource_stamps
    _check_rules(force)
    # scenes.yaml is read directly by scenes.seed, not cached.
    current = {
        'cards': _files(profiles.CARDS, '*.yaml', follow_symlinks=False),
        'presets': _files(profiles.PRESETS, '*.yaml', follow_symlinks=False),
        'worlds': _files(setting.WORLDS, '*/world.yaml'),
        'lore': _files(setting.WORLDS, '*/lorebook.json'),
        'stories': _files(setting.STORIES, '*.yaml'),
    }
    changed = {key for key, files in current.items() if force or files != _resource_stamps.get(key)}
    if not changed:
        return
    if 'cards' in changed:
        profiles.ROLES = engine_story.ROLES = tuple(sorted(p.stem for p in current['cards']))
    if 'presets' in changed:
        templates = tuple(sorted(p.stem for p in current['presets']))
        profiles.TEMPLATES = creation.TEMPLATES = engine_story.TEMPLATES = templates
    if changed & {'cards', 'presets'}:
        profiles.load_card.cache_clear()
    if 'worlds' in changed:
        setting.world.cache_clear()
    if changed & {'cards', 'presets', 'worlds'}:
        setting.local_card.cache_clear()
    if 'lore' in changed:
        setting.lore.cache_clear()
    if changed & {'stories', 'lore'}:  # setting.story validates its world's lore.
        setting.story.cache_clear()
    _resource_stamps = current


def _atomic_write(path: Path, text: str) -> None:
    with TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_text(text if text.endswith('\n') else text + '\n', encoding='utf-8')
        if path.is_file() and not path.is_symlink():
            shutil.copymode(path, staged)
        staged.replace(path)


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


def _dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


def _parse_yaml_strict(raw: str) -> Any:
    try:
        return yaml.load(raw, Loader=profiles.CardLoader)
    except (yaml.YAMLError, ValueError) as exc:
        raise ValueError(f'YAML 解析失败：{exc}') from exc


def _parse_json_strict(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f'JSON 解析失败：{exc}') from exc


def slots_lock():
    return archive.locked(engine_story.SLOTS)


# ---------------------------------------------------------------------------
# Characters & Presets
# ---------------------------------------------------------------------------

def _card_dir(kind: Literal['character', 'preset']) -> Path:
    return profiles.PRESETS if kind == 'preset' else profiles.CARDS


def _validate_card_payload(
    card_id: str,
    *,
    raw: str | None = None,
    data: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str, list[str]]:
    validate_identifier(card_id, '人物卡 ID')
    parsed: Any = data
    raw_text = raw
    if raw_text is not None:
        try:
            parsed = _parse_yaml_strict(raw_text)
        except ValueError as exc:
            return None, raw_text, [str(exc)]
    elif parsed is not None:
        raw_text = _dump_yaml(parsed)
    else:
        return None, '', ['必须提供 data 或 raw']

    if not isinstance(parsed, dict):
        return None, raw_text, ['人物卡根节点必须是映射对象']

    errors: list[str] = []
    try:
        model = profiles.Card.model_validate(parsed)
        if model.id != card_id:
            errors.append(f'人物卡 id ({model.id}) 必须与文件名 ({card_id}) 一致')
        normalized = model.model_dump(mode='json')
        if raw is None:
            raw_text = _dump_yaml(normalized)
        return (normalized if not errors else parsed), raw_text, errors
    except Exception as exc:
        return parsed, raw_text, _format_errors(exc)


def list_cards(kind: Literal['character', 'preset']) -> list[dict[str, Any]]:
    refresh_engine_caches()
    folder = _card_dir(kind)
    folder.mkdir(exist_ok=True)
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob('*.yaml')):
        if not path.is_file() or path.is_symlink():
            continue
        card_id = path.stem
        raw = path.read_text(encoding='utf-8')
        parsed, _, errors = _validate_card_payload(card_id, raw=raw)
        identity = (parsed or {}).get('identity') or {}
        items.append({
            'id': card_id,
            'kind': kind,
            'name': identity.get('name') or card_id,
            'tags': (parsed or {}).get('tags', []),
            'data': parsed,
            'raw': raw,
            'validation': {'valid': len(errors) == 0, 'errors': errors},
        })
    return items


def validate_card(kind: Literal['character', 'preset'], card_id: str, *, raw: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    _check_rules()
    parsed, raw_text, errors = _validate_card_payload(card_id, raw=raw, data=data)
    return {'id': card_id, 'kind': kind, 'valid': len(errors) == 0, 'errors': errors, 'data': parsed, 'raw': raw_text}


def save_card(
    kind: Literal['character', 'preset'],
    card_id: str,
    *,
    raw: str | None = None,
    data: dict[str, Any] | None = None,
    create: bool = False,
) -> dict[str, Any]:
    _check_rules()
    validate_identifier(card_id, '人物卡 ID')
    folder = _card_dir(kind)
    folder.mkdir(exist_ok=True)
    path = folder / f'{card_id}.yaml'
    if create and path.exists():
        raise ValueError(f'已存在同名{"预设" if kind == "preset" else "人物卡"}：{card_id}')
    parsed, raw_text, errors = _validate_card_payload(card_id, raw=raw, data=data)
    if errors:
        raise ValueError('；'.join(errors))
    _atomic_write(path, raw_text)
    refresh_engine_caches()
    return {'id': card_id, 'kind': kind, 'data': parsed, 'raw': path.read_text(encoding='utf-8'), 'validation': {'valid': True, 'errors': []}}


def delete_card(kind: Literal['character', 'preset'], card_id: str) -> None:
    _check_rules()
    validate_identifier(card_id, '人物卡 ID')
    path = _card_dir(kind) / f'{card_id}.yaml'
    if not path.exists():
        raise ValueError(f'找不到文件：{path.name}')
    path.unlink()
    refresh_engine_caches()


def export_tavern(kind: Literal['character', 'preset'], card_id: str) -> dict[str, Any]:
    refresh_engine_caches()
    validate_identifier(card_id, '人物卡 ID')
    card = profiles.load_card(card_id, preset=(kind == 'preset'))
    return card.tavern()


# ---------------------------------------------------------------------------
# Worlds: world.yaml, lorebook.json, scenes.yaml
# ---------------------------------------------------------------------------

def _validate_world_yaml(world_id: str, *, raw: str | None = None, data: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str, list[str]]:
    if raw is not None:
        try:
            parsed = _parse_yaml_strict(raw)
        except ValueError as exc:
            return None, raw, [str(exc)]
        raw_text = raw
    elif data is not None:
        parsed = data
        raw_text = _dump_yaml(data)
    else:
        return None, '', ['缺少数据']

    if not isinstance(parsed, dict):
        return None, raw_text, ['world.yaml 根节点必须是映射对象']

    errors: list[str] = []
    try:
        model = setting.World.model_validate(parsed)
        for card_id, edits in model.overrides.items():
            if {'id', 'schema_version'} & edits.keys():
                errors.append(f'overrides.{card_id}: 世界不能覆盖人物 ID 或版本')
                continue
            is_char = (profiles.CARDS / f'{card_id}.yaml').exists()
            is_preset = (profiles.PRESETS / f'{card_id}.yaml').exists()
            if not is_char and not is_preset:
                errors.append(f'overrides.{card_id}: 共享卡库或预设中找不到人物 {card_id}')
                continue
            try:
                base = profiles.load_card(card_id, preset=not is_char)
                merged = base.model_dump()
                setting.overlay(merged, edits)
                profiles.Card.model_validate(merged)
            except Exception as exc:
                errors.extend(f'overrides.{card_id}.{e}' for e in _format_errors(exc))
        normalized = model.model_dump(mode='json')
        if raw is None:
            raw_text = _dump_yaml(normalized)
        return (normalized if not errors else parsed), raw_text, errors
    except Exception as exc:
        return parsed, raw_text, _format_errors(exc)


def _validate_lorebook_json(*, raw: str | None = None, data: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str, list[str]]:
    if raw is not None:
        try:
            parsed = _parse_json_strict(raw)
        except ValueError as exc:
            return None, raw, [str(exc)]
        raw_text = raw
    elif data is not None:
        parsed = data
        raw_text = _dump_json(data)
    else:
        return None, '', ['缺少数据']

    if not isinstance(parsed, dict) or not isinstance(parsed.get('entries'), dict):
        return parsed if isinstance(parsed, dict) else None, raw_text, ['lorebook.json 必须包含 entries 对象']

    errors: list[str] = []
    for key, entry in parsed['entries'].items():
        if not isinstance(entry, dict):
            errors.append(f'entries.{key}: 必须是对象')
            continue
        if type(entry.get('order')) is not int:
            errors.append(f'entries.{key}.order: 必须是整数')
        if not (isinstance(entry.get('key'), list) and all(isinstance(k, str) for k in entry['key'])):
            errors.append(f'entries.{key}.key: 必须是字符串列表')
        for flag in ('constant', 'disable'):
            if type(entry.get(flag)) is not bool:
                errors.append(f'entries.{key}.{flag}: 必须是布尔值')
        for text_field in ('comment', 'content'):
            if not isinstance(entry.get(text_field), str):
                errors.append(f'entries.{key}.{text_field}: 必须是字符串')
    return parsed, raw_text, errors


def _validate_scenes_yaml(*, raw: str | None = None, data: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str, list[str]]:
    if raw is not None:
        try:
            parsed = _parse_yaml_strict(raw)
        except ValueError as exc:
            return None, raw, [str(exc)]
        raw_text = raw
    elif data is not None:
        parsed = data
        raw_text = _dump_yaml(data)
    else:
        return None, '', ['缺少数据']

    if parsed is None:
        parsed = {}
    if not isinstance(parsed, dict):
        return None, raw_text, ['scenes.yaml 根节点必须是映射对象']

    unknown_top = set(parsed.keys()) - {'scenes', 'passages'}
    errors: list[str] = []
    if unknown_top:
        errors.append(f'存在未知顶层字段：{", ".join(sorted(unknown_top))}')

    rooms = parsed.get('scenes', {})
    passages = parsed.get('passages', {})
    if not isinstance(rooms, dict):
        errors.append('scenes 必须是对象')
        rooms = {}
    if not isinstance(passages, dict):
        errors.append('passages 必须是对象')
        passages = {}

    for key, room in rooms.items():
        if not ID_PATTERN.fullmatch(str(key)):
            errors.append(f'scenes.{key}: 无效场景 ID（须小写字母开头，1~48位）')
        if not isinstance(room, dict):
            errors.append(f'scenes.{key}: 必须是对象')
            continue
        name = room.get('name')
        if not isinstance(name, str) or not name.strip():
            errors.append(f'scenes.{key}.name: 场景名称不能为空')
        parent = room.get('parent')
        if parent is not None and parent not in rooms:
            errors.append(f'scenes.{key}.parent: 找不到父场景 {parent}')
        env = room.get('environment')
        if env is not None:
            if not isinstance(env, dict):
                errors.append(f'scenes.{key}.environment: 必须是对象')
            else:
                privacy = env.get('privacy')
                if privacy is not None and privacy not in ('public', 'shared', 'private'):
                    errors.append(f'scenes.{key}.environment.privacy: 只能是 public/shared/private')
                for r_key in ('noise_range', 'smell_range'):
                    r_val = env.get(r_key)
                    if r_val is not None and (type(r_val) is not int or not (0 <= r_val <= 8)):
                        errors.append(f'scenes.{key}.environment.{r_key}: 必须是 0~8 的整数')
                temp = env.get('temperature')
                if temp is not None and type(temp) is not int:
                    errors.append(f'scenes.{key}.environment.temperature: 必须是整数')
                hum = env.get('humidity')
                if hum is not None and (type(hum) is not int or not (0 <= hum <= 100)):
                    errors.append(f'scenes.{key}.environment.humidity: 必须是 0~100 的整数')
        for map_key in ('facilities', 'menu', 'locals'):
            val = room.get(map_key)
            if val is not None and not isinstance(val, dict):
                errors.append(f'scenes.{key}.{map_key}: 必须是对象')
        if isinstance(room.get('menu'), dict):
            for item_k, price in room['menu'].items():
                if type(price) is not int or price < 0:
                    errors.append(f'scenes.{key}.menu.{item_k}: 价格必须是非负整数')
        if isinstance(room.get('locals'), dict):
            for npc_k, npc in room['locals'].items():
                if not isinstance(npc, dict) or not isinstance(npc.get('name'), str) or not isinstance(npc.get('role'), str):
                    errors.append(f'scenes.{key}.locals.{npc_k}: 必须包含字符串 name 和 role')

    for key, room in rooms.items():
        if not isinstance(room, dict):
            continue
        seen = {key}
        parent = room.get('parent')
        while parent is not None and parent in rooms:
            if parent in seen:
                errors.append(f'scenes.{key}.parent: 场景层级存在循环')
                break
            seen.add(parent)
            parent = rooms[parent].get('parent') if isinstance(rooms[parent], dict) else None

    pairs: set[tuple[str, str]] = set()
    for key, edge in passages.items():
        if not ID_PATTERN.fullmatch(str(key)):
            errors.append(f'passages.{key}: 无效通道 ID')
        if not isinstance(edge, dict):
            errors.append(f'passages.{key}: 必须是对象')
            continue
        a, b, door = edge.get('a'), edge.get('b'), edge.get('door')
        if a not in rooms or b not in rooms or a == b:
            errors.append(f'passages.{key}: 端点 a/b 必须是两个不同的有效场景')
        else:
            pair = tuple(sorted((a, b)))
            if pair in pairs:
                errors.append(f'passages.{key}: 重复连接 {a} 与 {b}')
            pairs.add(pair)
        if door not in ('open', 'closed', 'locked'):
            errors.append(f'passages.{key}.door: 只能是 open/closed/locked')

    return parsed, raw_text, errors


def list_worlds() -> list[dict[str, Any]]:
    refresh_engine_caches()
    setting.WORLDS.mkdir(exist_ok=True)
    worlds: list[dict[str, Any]] = []
    for folder in sorted(setting.WORLDS.iterdir()):
        if not folder.is_dir():
            continue
        world_id = folder.name
        world_path = folder / 'world.yaml'
        lore_path = folder / 'lorebook.json'
        scenes_path = folder / 'scenes.yaml'

        w_raw = world_path.read_text(encoding='utf-8') if world_path.exists() else ''
        w_data, _, w_errors = _validate_world_yaml(world_id, raw=w_raw) if w_raw else (None, '', ['缺少 world.yaml'])

        l_raw = lore_path.read_text(encoding='utf-8') if lore_path.exists() else ''
        l_data, _, l_errors = _validate_lorebook_json(raw=l_raw) if l_raw else (None, '', ['缺少 lorebook.json'])

        s_raw = scenes_path.read_text(encoding='utf-8') if scenes_path.exists() else 'scenes: {}\npassages: {}\n'
        s_data, _, s_errors = _validate_scenes_yaml(raw=s_raw)

        worlds.append({
            'id': world_id,
            'name': (w_data or {}).get('name') or world_id,
            'currency': (w_data or {}).get('currency') or '',
            'world': {'data': w_data, 'raw': w_raw, 'validation': {'valid': len(w_errors) == 0, 'errors': w_errors}},
            'lorebook': {'data': l_data, 'raw': l_raw, 'validation': {'valid': len(l_errors) == 0, 'errors': l_errors}},
            'scenes': {'data': s_data, 'raw': s_raw, 'exists': scenes_path.exists(),
                       'validation': {'valid': len(s_errors) == 0, 'errors': s_errors}},
        })
    return worlds


def create_world(world_id: str, name: str, currency: str) -> dict[str, Any]:
    _check_rules()
    validate_identifier(world_id, '世界 ID')
    if not name.strip() or not currency.strip():
        raise ValueError('世界名称和货币不能为空')
    folder = setting.WORLDS / world_id
    if folder.exists():
        raise ValueError(f'已存在同名世界：{world_id}')
    setting.WORLDS.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=setting.WORLDS) as tmp:
        staged = Path(tmp) / world_id
        staged.mkdir()
        world = {'name': name.strip(), 'currency': currency.strip(), 'overrides': {}}
        (staged / 'world.yaml').write_text(_dump_yaml(world), encoding='utf-8')
        (staged / 'lorebook.json').write_text(_dump_json({'entries': {}}), encoding='utf-8')
        (staged / 'scenes.yaml').write_text(_dump_yaml({'scenes': {}, 'passages': {}}), encoding='utf-8')
        staged.rename(folder)
    return next(w for w in list_worlds() if w['id'] == world_id)


def validate_world_file(world_id: str, file_kind: Literal['world', 'lorebook', 'scenes'], *, raw: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    validate_identifier(world_id, '世界 ID')
    if file_kind == 'world':
        parsed, raw_text, errors = _validate_world_yaml(world_id, raw=raw, data=data)
    elif file_kind == 'lorebook':
        parsed, raw_text, errors = _validate_lorebook_json(raw=raw, data=data)
    else:
        parsed, raw_text, errors = _validate_scenes_yaml(raw=raw, data=data)
    return {'world_id': world_id, 'file_kind': file_kind, 'valid': len(errors) == 0, 'errors': errors, 'data': parsed, 'raw': raw_text}


def save_world_file(world_id: str, file_kind: Literal['world', 'lorebook', 'scenes'], *, raw: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    validate_identifier(world_id, '世界 ID')
    folder = setting.WORLDS / world_id
    if not folder.is_dir():
        raise ValueError(f'未知世界：{world_id}')
    res = validate_world_file(world_id, file_kind, raw=raw, data=data)
    if not res['valid']:
        raise ValueError('；'.join(res['errors']))
    filename = {'world': 'world.yaml', 'lorebook': 'lorebook.json', 'scenes': 'scenes.yaml'}[file_kind]
    _atomic_write(folder / filename, res['raw'])
    refresh_engine_caches()
    return res


def simulate_lorebook(world_id: str, query: str) -> list[dict[str, Any]]:
    refresh_engine_caches()
    validate_identifier(world_id, '世界 ID')
    folded = query.casefold()
    matched = []
    for entry in setting.lore(world_id):
        if entry['disable']:
            continue
        hits = [k for k in entry['key'] if k.casefold() in folded]
        if entry['constant'] or hits:
            matched.append({**entry, 'matched_keys': hits, 'reason': 'constant' if entry['constant'] else 'keyword'})
    return matched


def delete_world(world_id: str) -> None:
    _check_rules()
    validate_identifier(world_id, '世界 ID')
    folder = setting.WORLDS / world_id
    if not folder.is_dir():
        raise ValueError(f'未知世界：{world_id}')
    shutil.rmtree(folder)
    refresh_engine_caches()


# ---------------------------------------------------------------------------
# Stories
# ---------------------------------------------------------------------------

def _validate_story_payload(story_id: str, *, raw: str | None = None, data: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str, list[str]]:
    validate_identifier(story_id, '故事 ID')
    if raw is not None:
        try:
            parsed = _parse_yaml_strict(raw)
        except ValueError as exc:
            return None, raw, [str(exc)]
        raw_text = raw
    elif data is not None:
        parsed = data
        raw_text = _dump_yaml(data)
    else:
        return None, '', ['缺少数据']

    if not isinstance(parsed, dict):
        return None, raw_text, ['故事配置根节点必须是映射对象']

    errors: list[str] = []
    try:
        config = setting.Story.model_validate(parsed)
        setting.load_rulesets(config.rulesets)
        if not {config.lead, config.initial_control} <= config.cast.keys() or config.initial_control == config.lead:
            errors.append('需要不同的主角(lead)和初始控制(initial_control)实例，且两者必须都在 cast 中')
        if config.default_start not in config.starts:
            errors.append(f'默认起点 {config.default_start} 不在 starts 中')
        if not (setting.WORLDS / config.world).is_dir():
            errors.append(f'找不到所属世界：{config.world}')
        else:
            try:
                setting.lore(config.world)
            except Exception as exc:
                errors.append(f'世界书校验失败：{exc}')
            for who, card_id in config.cast.items():
                if who == 'external':
                    errors.append('cast 不能使用保留实例 ID external')
                    continue
                preset = who == config.initial_control
                if preset and card_id not in profiles.TEMPLATES:
                    errors.append(f'cast.{who}: 创角实例必须引用 presets/ 下的预设 {card_id}')
                    continue
                if not preset and card_id not in profiles.ROLES:
                    errors.append(f'cast.{who}: 非创角实例必须引用 characters/ 下的共享卡 {card_id}')
                    continue
                try:
                    setting.local_card(config.world, card_id, preset=preset)
                except Exception as exc:
                    errors.append(f'cast.{who} ({card_id}): {exc}')
        for origin in config.starts:
            try:
                creation.fields(config, origin)
            except Exception as exc:
                errors.append(f'starts.{origin} 创角字段错误：{exc}')
        normalized = config.model_dump(mode='json')
        if raw is None:
            raw_text = _dump_yaml(normalized)
        return (normalized if not errors else parsed), raw_text, errors
    except Exception as exc:
        return parsed, raw_text, _format_errors(exc)


def list_stories() -> list[dict[str, Any]]:
    refresh_engine_caches()
    setting.STORIES.mkdir(exist_ok=True)
    items: list[dict[str, Any]] = []
    for path in sorted(setting.STORIES.glob('*.yaml')):
        story_id = path.stem
        raw = path.read_text(encoding='utf-8')
        parsed, _, errors = _validate_story_payload(story_id, raw=raw)
        items.append({
            'id': story_id,
            'name': (parsed or {}).get('name') or story_id,
            'world': (parsed or {}).get('world') or '',
            'default_start': (parsed or {}).get('default_start') or '',
            'data': parsed,
            'raw': raw,
            'validation': {'valid': len(errors) == 0, 'errors': errors},
        })
    return items


def validate_story(story_id: str, *, raw: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    parsed, raw_text, errors = _validate_story_payload(story_id, raw=raw, data=data)
    return {'id': story_id, 'valid': len(errors) == 0, 'errors': errors, 'data': parsed, 'raw': raw_text}


def save_story(story_id: str, *, raw: str | None = None, data: dict[str, Any] | None = None, create: bool = False) -> dict[str, Any]:
    validate_identifier(story_id, '故事 ID')
    path = setting.STORIES / f'{story_id}.yaml'
    if create and path.exists():
        raise ValueError(f'已存在同名故事：{story_id}')
    res = validate_story(story_id, raw=raw, data=data)
    if not res['valid']:
        raise ValueError('；'.join(res['errors']))
    setting.STORIES.mkdir(exist_ok=True)
    _atomic_write(path, res['raw'])
    refresh_engine_caches()
    return {'id': story_id, 'data': res['data'], 'raw': path.read_text(encoding='utf-8'), 'validation': {'valid': True, 'errors': []}}


def delete_story(story_id: str) -> None:
    _check_rules()
    validate_identifier(story_id, '故事 ID')
    path = setting.STORIES / f'{story_id}.yaml'
    if not path.exists():
        raise ValueError(f'未知故事：{story_id}')
    path.unlink()
    refresh_engine_caches()


def story_creation_form(story_id: str, start: str | None = None, player: str | None = None) -> dict[str, Any]:
    refresh_engine_caches()
    config = setting.story(story_id)
    return creation.questionnaire(config, start or config.default_start, player)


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
            'location': (summary.get('world') or {}).get('location', ''),
            'input': turn.get('input', ''),
            'narration_preview': (turn.get('narration', '') or '')[:120],
            'branches': by_node_branches.get(node_id, []),
            'tags': by_node_tags.get(node_id, []),
            'is_head': node_id == head,
        })
    return branch, head, branches, tags, nodes


def _build_node_detail(path: Path, db: sqlite3.Connection, node_id: int) -> dict[str, Any]:
    branch, _, _ = tree.active(db)
    snap = tree.load(db, node_id)
    panel_items = []
    try:
        for field, value in engine_story.panel(snap, detailed=True):
            panel_items.append({'label': field.label, 'value': str(value), 'style': getattr(field, 'style', 'text')})
    except Exception as exc:
        panel_items.append({'label': '面板异常', 'value': str(exc), 'style': 'error'})

    try:
        vis_ext = list(engine_story.visible_extensions(snap))
    except Exception:
        vis_ext = []

    perceptions = {}
    for who in snap.get('characters', {}):
        try:
            perceptions[who] = scenes.view(snap, who)
        except Exception as exc:
            perceptions[who] = {'error': str(exc)}

    try:
        version_token = engine_story.version(path, db, node_id, snap)
    except Exception:
        version_token = None

    return {
        'slot': path.stem,
        'active_branch': branch,
        'node': node_id,
        'version': version_token,
        'time_label': engine_story.time_label(snap),
        'panel': panel_items,
        'visible_extensions': vis_ext,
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
                    if ver != 2:
                        item['error'] = f'不支持的数据库格式（user_version={ver}）'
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
                    'location': (summary.get('world') or {}).get('location', ''),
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
) -> dict[str, Any]:
    refresh_engine_caches()
    path = _slot_path(name)
    with slots_lock():
        if switch_to:
            archive.regular(engine_story.ACTIVE)
        ns = type('Args', (), {
            'command': 'new', 'name': name, 'story': story_id,
            'start': start, 'player': player, 'answers': answers or {}, 'seed': seed, 'control': control,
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


def get_overview() -> dict[str, Any]:
    chars = list_cards('character')
    presets = list_cards('preset')
    worlds = list_worlds()
    stories = list_stories()
    saves_info = list_saves()
    return {
        'active_slot': saves_info['active_slot'],
        'counts': {
            'characters': len(chars),
            'presets': len(presets),
            'worlds': len(worlds),
            'stories': len(stories),
            'saves': len(saves_info['saves']),
        },
        'invalid': {
            'characters': [c['id'] for c in chars if not c['validation']['valid']],
            'presets': [c['id'] for c in presets if not c['validation']['valid']],
            'worlds': [
                f"{w['id']}/{kind}"
                for w in worlds
                for kind in ('world', 'lorebook', 'scenes')
                if not w[kind]['validation']['valid']
            ],
            'stories': [s['id'] for s in stories if not s['validation']['valid']],
        },
        'schemas': {
            'card': profiles.Card.model_json_schema(),
            'types_version': contracts.RULES.version,
        },
    }
