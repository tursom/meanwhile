"""Read the single-root old-town SQLite v3 save as an unbound v13 snapshot."""

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from core import VERSION
from profiles import Card
import setting
import state
import type_modules
from type_system.registry import digest


_ROOT = Path(__file__).resolve().parents[1]
_REVISION = 'a4b8270f4e1cf9e2dfcab09201a1c09ac71f7960'

# The two engines use the same unqualified module names. Run the original
# timeline (including CAS expansion, clocks and old normalization) in isolation.
_READER = '''
import json, sqlite3, sys
from contextlib import closing
sys.path.insert(0, 'engine')
import timeline, type_modules
from state import require

with closing(sqlite3.connect(sys.argv[1], uri=True)) as db:
    require(db.execute('PRAGMA user_version').fetchone() == (3,), 'version')
    require(db.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'integrity')
    require(db.execute('PRAGMA foreign_key_check').fetchone() is None, 'references')
    require(db.execute('SELECT count(*) FROM nodes').fetchone() == (1,)
            and timeline.active(db)[1] == 0, 'not a single root')
    old = timeline.load(db, 0)

# This save pins two newer builtin declarations, but has neither field in
# the actual records. Never replace a registry containing user declarations.
native = type_modules.builtin_definitions()
snapshot = native['structs']['core.Snapshot']
snapshot['fields']['view_widgets'] = 'Map<core.Text,core.JsonValue>'
snapshot['readonly'].append('view_widgets')
native['structs']['core.Character']['fields']['pose_brief'] = 'Optional<core.Text>'
require(type_modules.digest(native) == type_modules.digest(old['definitions']), 'registry')
json.dump(old, sys.stdout, allow_nan=False)
'''


def _stamp(path):
    # immutable=1 never creates sidecars, but would ignore uncheckpointed data.
    if any(path.with_name(path.name + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
        raise ValueError('需要已关闭且无 SQLite 辅助文件的旧档')
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _load(path: Path) -> dict:
    path = path.resolve(strict=True)
    before = _stamp(path)
    archive = subprocess.run(
        ['git', '--no-replace-objects', 'archive', _REVISION, 'engine/*.py', 'stories/old-town.yaml',
         'worlds/saint-petersburg/world.yaml', 'worlds/saint-petersburg/lorebook.json'],
        cwd=_ROOT, capture_output=True)
    if archive.returncode:
        raise RuntimeError('无法从本地 Git 读取旧版引擎 a4b8270')
    with TemporaryDirectory(prefix='timeline-v3-') as tmp:
        with tarfile.open(fileobj=BytesIO(archive.stdout)) as files:
            files.extractall(tmp, filter='data')
        result = subprocess.run([sys.executable, '-IB', '-c', _READER, path.as_uri() + '?mode=ro&immutable=1'],
                                cwd=tmp, capture_output=True)
    # Keep the private snapshot in the pipe; never echo validation errors or data.
    if result.returncode or _stamp(path) != before:
        raise ValueError('旧档发生变化或不符合单根节点 v3 时间线及类型表要求')
    return json.loads(result.stdout)


def _prove(old, converted):
    """Remove only v13 additions, then compare all original JSON values and types."""
    restored = deepcopy(converted)
    for key in ('schema_version', 'definitions'):
        restored[key] = old[key]
    for key in ('view_widgets', 'timers', 'generations', 'rewrites'):
        del restored[key]
    for person in restored['characters'].values():
        for key in ('archetype', 'capabilities', 'pose_brief'):
            del person[key]
    del restored['tracking']['expiry']
    for key in ('actions', 'timers', 'payment_balances', 'status_values', 'view_widgets', 'outcomes', 'narrative_blocks'):
        del restored['turn'][key]
    for pair, relation in restored['relationships'].items():
        for key in relation.keys() - old['relationships'][pair].keys():
            state.require(relation.pop(key) is None, '新增关系字段必须未设定')
    state.require(digest(restored) == digest(old), '旧快照无损回验失败')


def convert(path: Path) -> dict:
    """Restore and validate in memory. No initial(), resource binding or save writes."""
    old = _load(path)
    state.require(VERSION == 13 and old['schema_version'] == 7 and old['story_id'] == 'old-town',
                  '仅支持旧城区 v7 快照转 v13')
    config = setting.story(old['story_id'])
    definitions = setting.type_definitions(config)
    data = deepcopy(old)
    data.update(schema_version=VERSION, definitions=definitions, view_widgets={}, timers={},
                generations={}, rewrites=setting.rewrite_library(config))
    for instance, person in data['characters'].items():
        card = Card.model_validate(person['profile'])
        name, spec = setting.archetype(config, instance, card, definitions)
        person.update(archetype=name, capabilities=spec.capabilities, pose_brief=None)
    type_modules.install_graph(data)
    converted = state.normalize(data)
    _prove(old, converted)
    return converted


def verify(path: Path, snapshot: dict) -> None:
    """Re-read the source and check a candidate before the caller binds resources."""
    state.require(digest(snapshot) == digest(convert(path)), '候选快照与只读转换结果不符')
