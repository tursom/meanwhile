"""Story projection and reference operations on the native WorldStore."""
import hashlib
import json
import re
import uuid

import blocks
from meanwhile_native import ConflictError
import narrative
from runtime import game
from state import normalize, require


DB_VERSION = 1


def schema(db):
    require(db.creating, '只能初始化一个新存档')
    if not db.in_transaction:
        db.begin(write=True)


def init_narration_length(db, length):
    db._write_ref('preference', name='narration_length', value=length)


def narration_length(db):
    return db.catalog()['preferences'].get('narration_length')


def start(db, state, *, indexed_recall=False, layered_recall=False, local_matters=False):
    db.start_facts(normalize(state), indexed_recall=indexed_recall, layered_recall=layered_recall,
                   local_matters=local_matters)


def active(db):
    return position(db)


def position(db, branch=None):
    return _position(db.catalog(branch), branch)


def _position(info, branch):
    if branch is None:
        name = info['active']
        return name, info['branches'][name]['head'], info['active_revision']
    pos = info['branches'].get(branch)
    if pos is None:
        raise FileNotFoundError('分支不存在')
    return branch, pos['head'], (info['save_id'], pos['revision'])


def context_scope(db, branch, step):
    info = db.catalog(branch)
    name, _, stamp = _position(info, branch)
    if branch is None:
        return name, 'local', info['save_id'], stamp - step
    identity, revision = stamp
    return name, 'server', identity, revision - step


def _json(value, *, sort_keys=False):
    return json.dumps(value, sort_keys=sort_keys, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _digest(value):
    return hashlib.sha256(_json(value, sort_keys=True).encode()).hexdigest()


def context_changes(before, after):
    removed = []

    def collect(left, right, path):
        changed = {}
        removed.extend([*path, k] for k in left if k not in right)
        for key, value in right.items():
            old = left.get(key)
            if key not in left or type(old) is not type(value):
                changed[key] = value
            elif key == 'components' and path == ['state'] and old != value:
                changed[key] = value
                collect(old, value, [*path, key])
            elif isinstance(value, dict):
                if nested := collect(old, value, [*path, key]):
                    changed[key] = nested
            elif _json(old) != _json(value):
                changed[key] = value
        return changed

    return {'changed': collect(before, after, []), 'removed': removed}


def reader(db, node):
    view = blocks.View(db.read(node), db._call('read', node=node, section='private'))
    view.root = db._call('read', node=node, section='record')['root']
    return view


class _PrivateKeys:
    """Borrow a single immutable node. Cache raw keys, never projected answers."""

    def __init__(self, db, node, manifest):
        self.db, self.node = db, node
        self.values = {game.MANIFEST: manifest}
        self.missing = set()
        self.complete = False

    def prefetch(self, keys):
        if self.complete:
            return
        needed = [k for k in keys if k not in self.values and k not in self.missing]
        if needed:
            self.values.update(self.db._call('private_batch', node=self.node, keys=needed))
            self.missing.update(k for k in needed if k not in self.values)

    def get(self, key, default=None):
        self.prefetch([key])
        return self.values.get(key, default)

    def __getitem__(self, key):
        self.prefetch([key])
        return self.values[key]

    def __iter__(self):
        # General prefix scans (e.g. simulation programs) lack page directories.
        if not self.complete:
            self.values = self.db._call('read', node=self.node, section='private')
            self.complete = True
        return iter(self.values)


def local_reader(db, node):
    """Request-scoped reader; use reader() when the view must outlive db."""
    manifest = db._call('read', node=node, section='private', path=[game.MANIFEST])
    if manifest not in game.PAGED_FORMATS:
        return reader(db, node)
    private = _PrivateKeys(db, node, manifest)
    private.prefetch(['$serial', '$simulation'])
    view = blocks.View(db.read(node), private)
    view.root = db._call('read', node=node, section='record')['root']
    return view


def load(db, node):
    return normalize(db.read(node))


def window(db, node, observer=None, *, context=False):
    return reader(db, node).window(observer, context=context)


def play(db, turn, *, branch=None, report=None, agent_version=None):
    from native_scopes import MissingBinding
    info = db.catalog(branch or None)
    branch = branch or info['active']
    try:
        receipt = db.play(turn, branch=branch, expected=info['branches'][branch],
                          request_id='internal-' + uuid.uuid4().hex, agent_version=agent_version)
    except MissingBinding as exc:
        raise ValueError('本档需要确认行动并通过正式回合执行入口发布。') from exc
    result = receipt['result']
    if report is not None:
        report.update(result.get('simulation', {}))
    return result['node']


_META = ('story_id', 'world_id', 'origin', 'step', 'controlled_id', 'world')
_TURN = ('input', 'narration', 'minutes')


def excerpt(state):
    """Bounded story preview stored in the immutable summary block at publication."""
    meta = {k: state[k] for k in _META}
    meta['world'] = {k: v for k, v in meta['world'].items() if k != 'extensions'}
    turn = state['turn']
    meta['turn'] = dict(input=turn['input'][:256], narration=narrative.plain(turn['narration'])[:256],
                        minutes=turn['minutes'])
    return meta


def _legacy_summary(db, node):
    fields = db._call('batch', node=node, paths=[[k] for k in _META] + [['turn', k] for k in _TURN])
    return excerpt(dict(zip(_META, fields), turn=dict(zip(_TURN, fields[len(_META):]))))


def summary(db, node):
    stored = db._call('read', node=node, section='summary')
    if isinstance(stored, dict) and 'timeline' in stored:
        return stored['timeline']
    return _legacy_summary(db, node)


def node_count(db):
    return db._call('node_count')


def node_page(db, *, limit=128, cursor=None, ancestor=None, reverse=True, summaries=True):
    page = db._call('node_page', limit=limit, cursor=cursor, ancestor=ancestor,
                    reverse=reverse, summaries=summaries)
    rows = page['rows']
    if summaries:
        for row in rows:
            if row[3] is None:
                row[3] = _legacy_summary(db, row[0])
    return [tuple(row) for row in rows], page['next_cursor']


def _pages(db, summaries):
    cursor = None
    while True:
        rows, cursor = node_page(db, limit=256, cursor=cursor, reverse=False, summaries=summaries)
        yield from rows
        if cursor is None:
            return


def nodes(db):
    yield from _pages(db, False)


def summaries(db):
    yield from _pages(db, True)


def ancestors(db, node, limit=None):
    while node is not None and limit != 0:
        rec = db._call('read', node=node, section='record')
        yield node, rec['step']
        parent = rec['parent']
        require(parent is None or 0 <= parent < node, '无效的祖先节点')
        node = parent
        if limit is not None:
            limit -= 1


def recent(db, node, limit):
    for key, _ in ancestors(db, node, limit):
        yield key, summary(db, key)


def history(db, head, limit):
    for key, _ in ancestors(db, head, limit):
        yield key, load(db, key)


def parent(db, node):
    base = db._call('read', node=node, section='record')['parent']
    require(base is not None, '已经是起点')
    return base


def resolve(db, args, *, branch=None):
    node = getattr(args, 'node', None)
    tag = getattr(args, 'tag', None) if node is None else None
    info = db.catalog(branch, tag=tag)
    head = _position(info, branch)[1]
    if node is not None:
        db._call('read', node=node, section='record')
    elif tag is not None:
        node = info['tags'].get(tag)
    elif getattr(args, 'step', None) is not None:
        node = next((key for key, step in ancestors(db, head) if step == args.step), None)
    else:
        return head
    require(node is not None, '找不到指定节点、标签或本分支的步数')
    return node


def iter_nodes(db):
    for node, parent_id, step in nodes(db):
        yield node, parent_id, step, load(db, node)


def export(source, dest, node):
    dest._world.copy_lineage(source._world, node, uuid.uuid4().hex)


def checkout(db, name):
    require(name in db.catalog(name)['branches'], '分支不存在')
    db._write_ref('checkout', branch=name)


def mark(db, name, node, *, branch, activate=True):
    require(re.fullmatch(r'[\w-][\w -]{0,47}', name) and not name.endswith(' '), '名称无效')
    try:
        db._write_ref('fork' if branch else 'tag', name=name, node=node)
    except ConflictError as exc:
        from native_db import VersionConflict
        raise VersionConflict('分支已存在' if branch else '标签已存在') from exc
    if branch and activate:
        checkout(db, name)


def move(db, node, *, branch=None):
    info = db.catalog(branch or None)
    branch = branch or info['active']
    pos = info['branches'][branch]
    db._write_ref('move_head', branch=branch, expected=pos, target=node)


def append(db, state, previous=None, *, branch=None, kind='control'):
    """Publish a validated, zero-duration management operation."""
    from native_management import _finish
    info = db.catalog(branch or None)
    branch = branch or info['active']
    after = normalize(state)

    def apply(before, private):
        if previous is not None:
            require(_digest(previous) == _digest(before), '前态与分支头不符')
        return _finish(before, private, after, {})

    receipt = db._manage(kind, {'digest': _digest(after)}, branch=branch, expected=info['branches'][branch],
                         request_id='internal-' + uuid.uuid4().hex, preview=False, apply=apply)
    return receipt['result']['node']


def diff(left, right, path=''):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            if not path and key == 'turn':
                continue
            yield from diff(left.get(key), right.get(key), f'{path}.{key}' if path else key)
    elif left != right:
        yield f'{path}: {left} → {right}'
