"""Local trust decisions. No network access and no private keys."""

import json
import time

from . import attest
from .locks import Conflict, entries, serialize
from .storage import plan_scope, scope, writing


SCHEMA = '''
CREATE TABLE IF NOT EXISTS trusted_packages (
    package_id TEXT PRIMARY KEY, issuer TEXT NOT NULL, basis TEXT NOT NULL, confirmed INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS trusted_histories (
    issuer TEXT PRIMARY KEY, history TEXT NOT NULL, observed INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS trusted_releases (
    package_id TEXT, version TEXT, digest TEXT NOT NULL, sha TEXT NOT NULL, PRIMARY KEY(package_id, version));
CREATE TABLE IF NOT EXISTS revoked_statements (
    issuer TEXT, target TEXT, PRIMARY KEY(issuer, target));
'''


def _history(db, issuer):
    row = db.execute('SELECT history FROM trusted_histories WHERE issuer=?', (issuer,)).fetchone()
    return json.loads(row[0]) if row else []


def _resolve(db, issuer, envelopes):
    stored = _history(db, issuer)
    incoming = [e for e in envelopes if e['statement']['issuer'] == issuer and 'sequence' in e['statement']]
    length = min(len(stored), len(incoming))
    if stored[:length] != incoming[:length]:
        raise Conflict('授权历史分叉，请离线核实，不能按序号选择')
    # A historical signature is always evaluated against the latest *known* authority.
    history = stored if len(stored) >= len(incoming) else incoming
    state = attest.authority(issuer, history)
    state.revoked.update(row[0] for row in db.execute('SELECT target FROM revoked_statements WHERE issuer=?', (issuer,)))
    for e in envelopes:
        s = e['statement']
        if (s['issuer'] == issuer and s['key_id'] == state.master and s['type'] == 'revocation'):
            state.revoked.add(s['target'])
    return state, history


def _remember(db, issuer, state, history):
    db.execute('INSERT OR REPLACE INTO trusted_histories VALUES(?,?,?)',
               (issuer, serialize(history), int(time.time())))
    db.executemany('INSERT OR IGNORE INTO revoked_statements VALUES(?,?)', ((issuer, k) for k in state.revoked))


def security(db, entry, *, remember=False):
    uid = entry['package_id']
    row = db.execute('SELECT issuer FROM trusted_packages WHERE package_id=?', (uid,)).fetchone()
    pinned = row[0] if row else None
    envelopes = entry.get('attestations', [])
    statements = attest.validate(envelopes, entry)
    signers, reviews, authorities = [], [], {}
    now = int(time.time())
    for envelope, s in zip(envelopes, statements, strict=True):
        if s['type'] not in ('release', 'content_review'):
            continue
        issuer = s['issuer']
        if issuer not in authorities:
            authorities[issuer] = _resolve(db, issuer, envelopes)
        state, history = authorities[issuer]
        valid = (state.authorized(s, now) and attest.fingerprint(envelope) not in state.revoked
                 and (s['expires_at'] is None or now < s['expires_at']))
        if s['type'] == 'content_review':
            reviews.append(dict(issuer=issuer, result=s['result'], active=valid, policy=s['policy']))
        else:
            signers.append(dict(issuer=issuer, key_id=s['key_id'], authorized=valid))
    status = 'untrusted' if signers else 'unsigned'
    reason = None
    if pinned:
        previous = db.execute('SELECT digest,sha FROM trusted_releases WHERE package_id=? AND version=?',
                              (uid, entry['version'])).fetchone()
        if previous and (previous[1] != entry['sha256'] or previous[0] != entry.get('release_digest')):
            reason = '已信任包的同一版本存在不同发行摘要'
        elif not any(s['authorized'] and s['issuer'] == pinned for s in signers):
            reason = '缺少已信任发行者的有效授权，签名可能已被撤销、换钥或过期'
        else:
            status = 'trusted'
            if remember:
                _remember(db, pinned, *authorities[pinned])
                db.execute('INSERT OR IGNORE INTO trusted_releases VALUES(?,?,?,?)',
                           (uid, entry['version'], entry['release_digest'], entry['sha256']))
    if reason:
        status = 'blocked'
    return dict(status=status, pinned=pinned, signers=signers, reviews=reviews, reason=reason)


def _sources(lock):
    if lock['source'] != '@local':
        return list(entries(lock))
    selected = {e['sha256'] for e in entries(lock)}
    return [p for remote in lock.get('remote_locks', []) for p in entries(remote) if p['sha256'] in selected]


def enforce(db, lock, *, remember=True):
    """On install also save new evidence, then check again against the combined history."""
    sources = _sources(lock)
    for save in ((True, False) if remember else (False,)):
        for entry in sources:
            details = security(db, entry, remember=save)
            if details['status'] == 'blocked':
                raise Conflict(f"{entry['id']}：{details['reason']}")
    if lock['source'] == '@local':
        for e in entries(lock):
            if not db.execute('SELECT 1 FROM trusted_packages WHERE package_id=?', (e['package_id'],)).fetchone():
                continue
            if scope() is not None:
                raise Conflict(f"{e['id']}：个人组合缺少当前受信任的发行签名")
            if not db.execute('SELECT 1 FROM trusted_releases WHERE package_id=? AND version=? AND sha=?',
                              (e['package_id'], e['version'], e['sha256'])).fetchone():
                raise Conflict(f"{e['id']}：本地原文不能替代受信任发行者的签名更新，请附上已签名的远程来源")


def pin(manager, package_id, issuer, basis):
    """An explicit first pin must reference a locally observed, authorized release."""
    db = manager.db
    if not basis.strip():
        raise ValueError('请记录核对依据或明确标注首次信任')
    user = scope()
    with writing(db, 256 * 1024):
        if db.execute('SELECT 1 FROM trusted_packages WHERE package_id=?', (package_id,)).fetchone():
            raise Conflict('这个包已绑定发行者，不可覆盖')
        query = "SELECT json_extract(data,'$.lock') FROM plans WHERE kind='profile' AND result IS NULL AND created>=?"
        params = [time.time() - 1800]
        if user is not None:
            query += ' AND owner=?'
            params.append(plan_scope(user))
        rows = db.execute(query + ' ORDER BY created DESC', params)
        installed = db.execute('SELECT data FROM locks JOIN profiles ON profiles.current_id=locks.id')
        import itertools
        for row in itertools.chain(rows, installed):
            for entry in _sources(json.loads(row[0])):
                if entry['package_id'] != package_id:
                    continue
                info = security(db, entry)
                if any(s['issuer'] == issuer and s['authorized'] for s in info['signers']):
                    db.execute('INSERT INTO trusted_packages VALUES(?,?,?,?)',
                               (package_id, issuer, basis.strip(), int(time.time())))
                    return security(db, entry, remember=True)
        raise Conflict('没有可核对的有效发行签名，请先预览安装计划')


def update_history(db, issuer, history):
    state = attest.authority(issuer, history)
    with writing(db, len(serialize(history).encode())):
        if not db.execute('SELECT 1 FROM trusted_packages WHERE issuer=?', (issuer,)).fetchone():
            raise Conflict('发行者尚未受信任')
        old = _history(db, issuer)
        if history[:len(old)] != old:
            raise Conflict('授权历史回退或分叉，未更改信任记录')
        _remember(db, issuer, state, history)
        return dict(issuer=issuer, master=state.master, sequence=len(history), revoked=sorted(state.revoked))
