"""Keyframes, state deltas and branch references, inside a caller transaction."""

import hashlib
import json
import math
import re
import sqlite3
import uuid

import blocks
import cas
import narrative
from core import TYPES, VERSION
from state import normalize, require


DB_VERSION = 11
INTERVAL = 20
MARKER = '$timeline'
DELTA = 'delta/1'


def create_auxiliary_tables(db):
    """Create auxiliary tables for fresh slots; never repair an open slot."""
    db.execute('''CREATE TABLE IF NOT EXISTS branch_revisions (
        branch TEXT PRIMARY KEY REFERENCES branches(name), revision INTEGER NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS turn_receipts (
        request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL)''')


def schema(db):
    db.execute('''CREATE TABLE nodes (
        id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES nodes(id),
        step INTEGER NOT NULL, snapshot TEXT NOT NULL,
        CHECK ((id=0 AND parent_id IS NULL AND step=0) OR
               (parent_id IS NOT NULL AND parent_id<id AND step>0)))''')
    db.execute('CREATE TABLE branches (name TEXT PRIMARY KEY, head INTEGER NOT NULL REFERENCES nodes(id))')
    db.execute('CREATE TABLE tags (name TEXT PRIMARY KEY, node INTEGER NOT NULL REFERENCES nodes(id))')
    db.execute('''CREATE TABLE active (singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                branch TEXT NOT NULL REFERENCES branches(name), revision INTEGER NOT NULL)''')
    db.execute('CREATE TABLE save_identity (id TEXT PRIMARY KEY)')
    db.execute('INSERT INTO save_identity VALUES (?)', (uuid.uuid4().hex,))
    cas.schema(db)
    db.execute('CREATE TABLE summaries (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
    db.execute('CREATE INDEX parent_nodes ON nodes(parent_id)')
    create_auxiliary_tables(db)
    db.execute(f'PRAGMA user_version={DB_VERSION}')


def initialize(db, head):
    db.execute("INSERT INTO branches VALUES ('main', ?)", (head,))
    db.execute("INSERT INTO active VALUES (1,'main',0)")


def start(db, state):
    state = normalize(state)
    require(state['step'] == 0, '起点步数必须为 0')
    frame = _frame(blocks.pack(db, state), 0)
    db.execute('INSERT INTO nodes VALUES (0,NULL,0,?)', (_json(frame),))
    _summarize(db, 0, frame)
    initialize(db, 0)


def active(db):
    return db.execute('SELECT branch,head,revision FROM active JOIN branches ON name=branch').fetchone()


def position(db, branch=None):
    """Explicit clients track only their branch, independent of local checkout."""
    if branch is None:
        return active(db)
    row = db.execute('''SELECT head, (SELECT id FROM save_identity), coalesce(revision, 0)
                        FROM branches LEFT JOIN branch_revisions ON branch=name WHERE name=?''',
                     (branch,)).fetchone()
    if not row:
        raise FileNotFoundError('分支不存在')
    head, identity, revision = row
    require(identity, '缺少存档标识')
    return branch, head, (identity, revision)


def context_scope(db, branch, step):
    """A normal append increments both counters. Checkout/rewind invalidate reuse."""
    name, _, stamp = position(db, branch)
    if branch is None:
        return name, 'local', position(db, name)[2][0], stamp - step
    identity, revision = stamp
    return name, 'server', identity, revision - step


def _json(value, *, sort_keys=False):
    return json.dumps(value, sort_keys=sort_keys, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _finite(text):
    value = float(text)
    require(math.isfinite(value), '快照含非有限数值')
    return value


def _object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), '快照含重复键')
    return result


def _changes(before, after):
    # At each key: [] deletes, [value] replaces (including null), an object descends.
    patch = {key: [] for key in before if key not in after}
    for key, value in after.items():
        old = before.get(key)
        if key not in before or type(old) is not type(value):
            patch[key] = [value]
        elif isinstance(value, dict):
            # Deleting and appending keys normally preserves the desired iteration order.
            if list(old) != list(value) and [k for k in old | value if k in value] != list(value):
                patch[key] = [value]
            elif nested := _changes(old, value):
                patch[key] = nested
        elif isinstance(value, (list, float)):
            # Python considers [True] == [1], even inside nested containers.
            if _json(old) != _json(value):
                patch[key] = [value]
        elif old != value:
            patch[key] = [value]
    return patch


def context_changes(before, after):
    """Expose changes to rendered facts, not the internal storage envelopes."""
    changed, removed = {}, []

    def collect(patch, target, path):
        for key, operation in patch.items():
            if isinstance(operation, dict):
                nested = {}
                collect(operation, nested, [*path, key])
                if nested:
                    target[key] = nested
            elif operation:
                target[key] = operation[0]
            else:
                removed.append([*path, key])

    collect(_changes(before, after), changed, [])
    return {'changed': changed, 'removed': removed}


def _apply(target, patch):
    """Consume a decoded patch into a private replay buffer, never a caller's state."""
    require(isinstance(patch, dict) and patch, '无效的增量对象')
    for key, operation in patch.items():
        if isinstance(operation, dict):
            require(isinstance(target.get(key), dict), '增量路径不是对象')
            _apply(target[key], operation)
        elif isinstance(operation, list) and len(operation) == 1:
            target[key] = operation[0]
        else:
            require(operation == [] and key in target, '无效的增量操作或删除目标')
            del target[key]


def _digest(value):
    data = _json(value, sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


_ROWS = '''SELECT n.id,n.parent_id,n.step,n.snapshot,b.step
           FROM nodes n LEFT JOIN nodes b ON b.id=n.parent_id '''


def _decode(row):
    require(row is not None, '节点不存在')
    node, base, step, raw, base_step = row
    require(type(step) is int and ((node == 0 and base is None and step == 0) or
            (type(base) is int and 0 <= base < node and type(base_step) is int and step == base_step + 1)),
            '节点父链或步数无效')
    require(isinstance(raw, str), '快照必须是文本')
    try:
        data = json.loads(raw, object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite)
    except RecursionError as exc:
        raise ValueError('快照嵌套过深') from exc
    require(isinstance(data, dict), '快照必须是对象')
    if MARKER in data:
        require(data.keys() == {MARKER, 'parent', 'patch', 'result', 'sha256'} and data[MARKER] == DELTA
                and type(data['parent']) is int and data['parent'] == base and step % INTERVAL
                and isinstance(data['patch'], dict), '无效的增量封套、父节点或关键帧位置')
        require(_digest([base, data['patch'], data['result']]) == data['sha256'], '增量校验失败')
    return data


_HOT_KEYS = (TYPES['core.Snapshot']['fields'].keys() - blocks.COLD) | {
    blocks.ROOT, '$serial', '$custom', '$types', 'evolution'}
_FLAGS = {'$rulesets', '$simulation'}


def _frame(data, step):
    require(type(data.get('schema_version')) is int and data['schema_version'] == VERSION, '不支持的快照版本')
    resources = data.get('resources', {})
    require(_HOT_KEYS <= data.keys() <= _HOT_KEYS | _FLAGS | {'author', 'resources'} and
            isinstance(data.get('author', {}), dict) and isinstance(data.get('evolution'), dict) and isinstance(resources, dict) and
            resources.get('catalog') is None, '区块清单无效')
    cas.root_digest(data[blocks.ROOT])
    require(isinstance(data['$types'], str) and re.fullmatch('[0-9a-f]{64}', data['$types'])
            and type(data['$serial']) is int and data['$serial'] >= 0
            and type(data['$custom']) is bool and all(data.get(k, True) is True for k in _FLAGS)
            and all(isinstance(data[k], dict) for k in ('world', 'turn', 'tracking', 'memory', 'components', 'generations'))
            and type(data['tracking'].get('turn')) is int and 0 <= data['tracking']['turn'] <= step
            and isinstance(data['tracking'].get('expiry'), dict) and isinstance(data['tracking'].get('stamps'), dict)
            and type(data['world'].get('elapsed_minutes')) is int and data['world']['elapsed_minutes'] >= 0,
            '区块清单无效')
    require(type(data['step']) is int and data['step'] == step, '节点与快照步数不一致')
    return data


def _verify(delta, state):
    require(_digest(state) == delta['result'], '还原状态校验失败')


def _chain(db, node):
    """Return one replay segment, newest first, never crossing a full frame."""
    chain = []
    for _ in range(INTERVAL):
        row = db.execute(_ROWS + 'WHERE n.id=?', (node,)).fetchone()
        data = _decode(row)
        chain.append((*row[:3], data))
        if MARKER not in data:
            return chain
        node = row[1]
    raise ValueError('增量链过长')


def _restore(state, step, data):
    """Apply one decoded delta before validating the resulting frame."""
    _apply(state, data['patch'])
    require(type(state.get('step')) is int and state['step'] == step, '增量步数不一致')
    return state


def _replay(state, step, data):
    return _frame(_restore(state, step, data) if MARKER in data else data, step)


def _materialize(chain):
    state = None
    for _, _, step, data in reversed(chain):
        state = _replay(state, step, data)
    if len(chain) > 1:
        _verify(chain[0][3], state)
    return state


def _expand(db, frame):
    return blocks.View(db, frame).full()


def reader(db, node):
    return blocks.View(db, _materialize(_chain(db, node)))


def load(db, node):
    return reader(db, node).full()


def window(db, node, observer=None, *, context=False):
    return reader(db, node).window(observer, context=context)


def play(db, turn, *, branch=None, report=None, agent_version=None):
    """Commit against the locked branch head, using a local slice when closed."""
    from building_protocol import Review
    head = position(db, branch)[1]
    chain = _chain(db, head)
    hot = _materialize(chain)
    review = Review.prepare(hot, turn, agent_version)
    if review:
        turn = review.draft
    if hot.get('$simulation') or (isinstance(turn, dict) and 'simulation' in turn):
        from simulation import SimulationPipeline
        result = SimulationPipeline().execute_turn(branch, None, db, turn=turn, agent_version=agent_version,
                                                   review=review)
        if report is not None:
            report.update(result)
        return result['node']
    return _play(db, turn, branch, head, hot, len(chain) > 1, review=review)


def _play(db, turn, branch, head, hot, is_delta, simulation=None, *, review=None, report=None):
    from state import advance
    view = blocks.View(db, hot)
    if hot.get('resources', {}).get('building', {}).get('enabled') and not review:
        raise ValueError('世界构建回合须通过 timeline.play 提交')
    result = view.commit(turn, simulation=simulation, review=review)
    if result is None:
        before = view.full()
        after = advance(before, turn)
        if review:
            review.evaluate(before, after, report, commit=True)
        if after['rewrites']['projections']:
            from action_projection import project_causal
            next_id = db.execute('SELECT max(id)+1 FROM nodes').fetchone()[0]
            project_causal(simulation, after, next_id)
        result = view.update(before, after, simulation=simulation)
    return _append(db, head, hot, result, is_delta, branch, simulation)


def _summarize(db, node, frame):
    meta = {k: frame[k] for k in ('story_id', 'world_id', 'origin', 'step', 'controlled_id')}
    meta['world'] = {k: v for k, v in frame['world'].items() if k != 'extensions'}
    turn = frame['turn']
    meta['turn'] = {'input': turn['input'][:256], 'narration': narrative.plain(turn['narration'])[:256],
                    'minutes': turn['minutes']}
    db.execute('INSERT INTO summaries VALUES (?,?)', (node, _json(meta)))


def summary(db, node):
    row = db.execute('SELECT data FROM summaries WHERE id=?', (node,)).fetchone()
    require(row, '节点摘要缺失')
    return json.loads(row[0])


def summaries(db):
    sql = 'SELECT n.id,n.parent_id,n.step,s.data FROM nodes n LEFT JOIN summaries s ON s.id=n.id ORDER BY n.id'
    for node, parent_id, step, raw in db.execute(sql):
        require(raw is not None, '节点摘要缺失')
        yield node, parent_id, step, json.loads(raw)


def recent(db, node, limit):
    for key, in db.execute(ANCESTORS + 'SELECT id FROM path LIMIT ?', (node, limit)):
        yield key, summary(db, key)


def history(db, head, limit):
    """Newest first. Buffer at most one segment, including for unlimited history."""
    while head is not None and limit != 0:
        chain = _chain(db, head)
        state, segment = None, []
        for index in reversed(range(len(chain))):
            node, _, step, data = chain[index]
            state = _replay(state, step, data)
            if limit < 0 or index < limit:
                if MARKER in data:
                    _verify(data, state)
                segment.append((node, _expand(db, state)))
        for item in reversed(segment):
            yield item
            limit -= 1
            if limit == 0:
                return
        head = chain[-1][1]


def parent(db, node):
    result = db.execute('SELECT parent_id FROM nodes WHERE id=?', (node,)).fetchone()
    require(result and result[0] is not None, '已经是起点')
    return result[0]


# Walk only node metadata; snapshots are loaded only for the requested rows.
ANCESTORS = '''WITH RECURSIVE path(id,parent_id,step) AS (
    SELECT id,parent_id,step FROM nodes WHERE id=?
    UNION ALL SELECT n.id,n.parent_id,n.step FROM nodes n JOIN path p ON n.id=p.parent_id AND n.id<p.id
) '''


def resolve(db, args, *, branch=None):
    head = position(db, branch)[1]
    if getattr(args, 'node', None) is not None:
        row = db.execute('SELECT id FROM nodes WHERE id=?', (args.node,)).fetchone()
    elif getattr(args, 'tag', None) is not None:
        row = db.execute('SELECT node FROM tags WHERE name=?', (args.tag,)).fetchone()
    elif getattr(args, 'step', None) is not None:
        row = db.execute(ANCESTORS + 'SELECT id FROM path WHERE step=?', (head, args.step)).fetchone()
    else:
        return head
    require(row is not None, '找不到指定节点、标签或本分支的步数')
    return row[0]


def _forward(db, rows):
    # Keep one private buffer. In id order the previous row may be on another branch.
    last, state = None, None
    for row in rows:
        node, base, step = row[:3]
        data = _decode(row)
        if MARKER in data and base != last:
            state = _materialize(_chain(db, base))
        state = _replay(state, step, data)
        if MARKER in data:
            _verify(data, state)
        last = node
        yield row, state


def iter_nodes(db):
    for row, state in _forward(db, db.execute(_ROWS + 'ORDER BY n.id')):
        yield row[0], row[1], row[2], _expand(db, state)


def rebuild(source, dest, snapshots):
    """Offline import into a fresh database, retaining the complete node topology."""
    schema(dest)
    expected = list(source.execute('SELECT id,parent_id,step FROM nodes ORDER BY id'))
    for meta, (node, parent_id, step, snapshot) in zip(expected, snapshots, strict=True):
        require(meta == (node, parent_id, step), '导入节点拓扑不匹配')
        state = normalize(snapshot)
        frame = _frame(blocks.pack(dest, state), step)
        dest.execute('INSERT INTO nodes VALUES (?,?,?,?)', (*meta, _json(frame)))
        _summarize(dest, node, frame)
        require(_digest(load(dest, node)) == _digest(state), f'迁移节点 {node} 回读不一致')
    for table, columns in [('branches', 'name,head'), ('tags', 'name,node'), ('active', 'singleton,branch,revision'),
                           ('branch_revisions', 'branch,revision'), ('turn_receipts', 'request_id,digest,result')]:
        sql = f'SELECT {columns} FROM {table} ORDER BY 1'
        rows = list(source.execute(sql))
        args = ','.join('?' for _ in columns.split(','))
        dest.executemany(f'INSERT INTO {table}({columns}) VALUES ({args})', rows)
        require(list(dest.execute(sql)) == rows, f'迁移元数据不一致：{table}')
    identity, = source.execute('SELECT id FROM save_identity').fetchall()
    dest.execute('UPDATE save_identity SET id=?', identity)


def export(source, dest, node):
    rows = source.execute(ANCESTORS + _ROWS + 'JOIN path p ON n.id=p.id ORDER BY n.id', (node,))
    store = cas.Store(source)
    copied = 0
    for row, frame in _forward(source, rows):
        store.copy_to(frame[blocks.ROOT], dest)
        dest.execute('INSERT INTO nodes VALUES (?,?,?,?)', row[:4])
        _summarize(dest, row[0], frame)
        copied += 1
    if not copied:
        raise sqlite3.IntegrityError('导出节点不存在')
    initialize(dest, node)


def checkout(db, name):
    require(db.execute('SELECT 1 FROM branches WHERE name=?', (name,)).fetchone(), '分支不存在')
    db.execute('UPDATE active SET branch=?, revision=revision+1', (name,))


def _promote(db, node, state):
    db.execute('UPDATE nodes SET snapshot=? WHERE id=?', (_json(state), node))


def mark(db, name, node, *, branch, activate=True):
    require(re.fullmatch(r'[\w-][\w -]{0,47}', name) and not name.endswith(' '), '名称无效')
    if branch:
        chain = _chain(db, node)
        state = _materialize(chain)
        db.execute('INSERT INTO branches VALUES (?,?)', (name, node))
        if len(chain) > 1:
            _promote(db, node, state)
        if activate:
            checkout(db, name)
    else:
        db.execute('INSERT INTO tags VALUES (?,?)', (name, node))


def move(db, node, *, branch=None):
    target = active(db)[0] if branch is None else branch
    changed = db.execute('UPDATE branches SET head=? WHERE name=?', (node, target))
    require(changed.rowcount == 1, '分支不存在')
    db.execute('UPDATE active SET revision=revision+1 WHERE branch=?', (target,))
    db.execute('''INSERT INTO branch_revisions VALUES (?,1)
                  ON CONFLICT(branch) DO UPDATE SET revision=revision+1''', (target,))


def append(db, state, previous=None, *, branch=None, simulation=None):
    """Full validation for imports, management operations and global graph edits."""
    head = position(db, branch)[1]
    state = normalize(state)
    chain = _chain(db, head)
    frame = _materialize(chain)
    view = blocks.View(db, frame)
    before = view.full()
    if previous is not None:
        require(_digest(previous) == _digest(before), '前态与分支头不符')
    after = view.update(before, state, simulation=simulation)
    return _append(db, head, frame, after, len(chain) > 1, branch, simulation)


def _append(db, head, previous, state, is_delta, branch=None, simulation=None):
    step = state['step']
    require(step == previous['step'] + 1, '追加步数不连续')
    if simulation is not None or previous.get('$simulation'):
        state['$simulation'] = True
    payload = _frame(state, step)
    if step % INTERVAL:
        patch = _changes(previous, state)
        result = _digest(state)
        payload = {MARKER: DELTA, 'parent': head, 'patch': patch, 'result': result,
                   'sha256': _digest([head, patch, result])}
    # Appending after undo also creates a fork. At the latest id this range is empty.
    if is_delta and db.execute('SELECT 1 FROM nodes WHERE id>? AND parent_id=? LIMIT 1', (head, head)).fetchone():
        _promote(db, head, previous)
    result = db.execute('INSERT INTO nodes(parent_id,step,snapshot) VALUES (?,?,?)',
                        (head, step, _json(payload)))
    _summarize(db, result.lastrowid, state)
    move(db, result.lastrowid, branch=branch)
    return result.lastrowid


def diff(left, right, path=''):
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys()):
            if not path and key == 'turn':
                continue
            yield from diff(left.get(key), right.get(key), f'{path}.{key}' if path else key)
    elif left != right:
        yield f'{path}: {left} → {right}'
