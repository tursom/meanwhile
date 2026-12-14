"""Upgrade this project's closed v3/v9 slots, never editing a source DB in place."""
import argparse
from contextlib import closing, ExitStack
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
from tempfile import TemporaryDirectory

import archive
import migrate_v3
import resource_runtime
import setting
import state
import story
import timeline
from type_system.registry import digest


def convert(snapshot, catalog, seed):
    result = deepcopy(snapshot)
    config = setting.story(result['story_id'])
    definitions = setting.type_definitions(config, catalog=catalog)
    for group, entries in definitions.items():
        for key, entry in entries.items():
            old = result['definitions'][group].setdefault(key, entry)
            state.require(old == entry, f'已冻结的定义冲突：{key}')
    ids = {k.partition('.')[2]: k for k in setting.card_ids(catalog)}
    state.require(len(ids) == len(setting.card_ids(catalog)), '请先消除旧卡 ID 歧义')
    for person in result['characters'].values():
        profile = person['profile']
        profile['id'] = ids[profile['id']]
    state.require(not result['visitors'], '该批次不包含跨档访客')
    resource_runtime.initialize(result, catalog, seed, setting.lore(config.world, catalog))
    result = state.normalize(result)
    # Reverse the allowed additions and compare *every* old field, including branch-local authoring.
    check = deepcopy(result)
    del check['resources']
    check['definitions'] = snapshot['definitions']
    for actor, person in check['characters'].items():
        person['profile']['id'] = person['profile']['id'].partition('.')[2]
        for field in ('satiety', 'hydration', 'sleepiness'):
            if snapshot['characters'][actor]['body'][field] is None:
                person['body'][field] = None
        owner = 'character:' + actor
        if 'physiology.Bladder' not in snapshot['components'].get(owner, {}):
            del check['components'][owner]['physiology.Bladder']
            if owner not in snapshot['components']:
                del check['components'][owner]
    state.require(digest(check) == digest(snapshot), '迁移修改了既有剧情或状态')
    return result


def migrate(path, destination):
    seed = secrets.randbits(53)
    with (closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source,
          closing(sqlite3.connect(destination)) as dest, dest):
        version, = source.execute('pragma user_version').fetchone()
        state.require(source.execute('pragma integrity_check').fetchall() == [('ok',)], '源库完整性错误')
        state.require(not source.execute('pragma foreign_key_check').fetchall(), '源库外键错误')
        if version == 3:
            nodes = [(0, None, 0, migrate_v3.convert(path))]
        elif version == 9:
            nodes = timeline.iter_nodes(source)
        else:
            raise ValueError(f'{path.name} 拒绝重复迁移或未知格式 {version}')
        catalogs = {}

        def upgraded():
            for node, parent, step, snap in nodes:
                if version == 9:
                    state.require(not timeline.reader(source, node).hot.get('$simulation'), '不能丢失场外模拟数据')
                sid = snap['story_id']
                if sid not in catalogs:
                    catalogs[sid] = setting.content(setting.story(sid))
                yield node, parent, step, convert(snap, catalogs[sid], seed)

        timeline.rebuild(source, dest, upgraded())
    with closing(sqlite3.connect(destination.as_uri() + '?mode=ro', uri=True)) as db:
        archive._check(db)
        rows = list(timeline.summaries(db))
        for node, _, _, _ in rows:
            snap = timeline.load(db, node)
            state.require(snap['resources']['catalog']['packages'], '缺少固定资源包')
        print(path.stem, version, '->', timeline.DB_VERSION, len(rows), 'nodes', timeline.active(db)[:2])


def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def run(backup, publish):
    with archive.locked(story.SLOTS), TemporaryDirectory(dir=story.SLOTS) as tmp, ExitStack() as locks:
        paths = [story.slot(k) for k in archive.names(story.SLOTS)]
        state.require(paths and archive.names(backup) == archive.names(story.SLOTS), '备份清单不符')
        for path in [*paths, story.ACTIVE]:
            state.require(archive.regular(path) and checksum(path) == checksum(backup / path.name), '备份与源不符')
        for path in paths:
            state.require(archive.existing(path) == path, '仅处理已关闭热档')
            locks.enter_context(archive._exclusive(path))
            target = Path(tmp) / path.name
            migrate(backup / path.name, target)
            target.chmod(0o600)
            with target.open('rb') as f:
                os.fsync(f.fileno())
        if publish:
            published = []
            try:
                for path in paths:
                    (Path(tmp) / path.name).replace(path)
                    published.append(path)
                fd = os.open(story.SLOTS, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except BaseException:
                for path in published:
                    restored = Path(tmp) / path.name
                    shutil.copy2(backup / path.name, restored)
                    restored.replace(path)
                raise
            print('Published and synced')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('backup', type=Path)
    parser.add_argument('--publish', action='store_true')
    args = parser.parse_args()
    run(args.backup.resolve(), args.publish)
