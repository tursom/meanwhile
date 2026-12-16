"""Deployment-owned model grants and durable internal quotas. No prompt storage.

Call configure(accounts, {id: ModelSettings(...)}, ...) at deployment startup.
Only install providers with a guaranteed fixed input charge (included in
call_micros) and metered output. Native transports can use upstream_id() as
their client request ID. lookup(model_id, client_request_id) must return a
trusted completion-token count, or None if still unknown; never retry generation.
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread
from time import time
from types import MappingProxyType
from uuid import uuid4

from fastapi import HTTPException
import local_files
from user_scope import current
from .account_store import _create, _private


_upstream = ContextVar('model_client_request_id', default=None)
upstream_id = _upstream.get
_DAY = 86400
_registry = {}
_lock = Lock()


@dataclass(frozen=True, kw_only=True)
class Limits:
    concurrent: int
    daily_tokens: int
    daily_micros: int

    def __post_init__(self):
        if any(type(x) is not int or not 0 < x <= 10**15 for x in vars(self).values()):
            raise ValueError('finite model limits required')


@dataclass(frozen=True, kw_only=True)
class ModelSettings:
    model: str
    max_output_tokens: int
    max_calls: int
    call_micros: int
    token_micros: int
    assistant: frozenset[str] = frozenset()
    execution: frozenset[str] = frozenset()
    base_url: str = field(default='', repr=False)
    api_key: str = field(default='', repr=False)

    def __post_init__(self):
        if (not isinstance(self.model, str) or not self.model.strip()
                or any(type(x) is not int or x < 0 for x in (self.max_output_tokens, self.max_calls,
                                                             self.call_micros, self.token_micros))
                or not 1 <= self.max_calls <= 128 or not 1 <= self.max_output_tokens <= 2**31 - 1
                or self.max_calls * self.max_fee > 10**15
                or any(type(group) is not frozenset for group in (self.assistant, self.execution))):
            raise ValueError('invalid model grant or unbounded tariff')

    @property
    def max_fee(self):
        return self.call_micros + self.max_output_tokens * self.token_micros


def require(feature=None):
    user = current()
    if user is None and upstream_id() is not None:
        raise HTTPException(403, '推理进程无权访问存档或调用其他模型。')
    if user is not None:
        if user.principal.kind != 'session' or (feature and feature not in user.features):
            raise HTTPException(403, '未获准使用此模型功能。')
        user.recheck()
    return user


def configure(accounts, models, *, per_user: Limits, total: Limits, lookup=None):
    """Trusted startup API. Reconfiguration invalidates outstanding quotes."""
    key = accounts.deployment_id, Path(accounts.root)
    budget = Budget(*key, models, per_user, total)
    with _lock:
        old = _registry.get(key)
        if old:
            with old.gate:
                old.stop.set()
        _registry[key] = budget
    Thread(target=budget.poll, args=(lookup,), daemon=True, name='model-accounting').start()
    return budget


def select(feature, model_id=None):
    user = require(feature)
    if user is None:
        return None
    key = user.deployment_id, user.accounts.root
    with _lock:
        budget = _registry.get(key)
    if not budget:
        raise HTTPException(503, '尚未配置模型额度。')
    if feature == 'assistant':
        data = user.accounts.preferences(user.principal)['data']
        model_id = data.get('model_id')
        if model_id is None:
            available = [k for k, m in budget.models.items() if user.user_id in m.assistant]
            if len(available) == 1:
                model_id = available[0]
    model = budget.models.get(model_id) if type(model_id) is str else None
    if model is None or user.user_id not in getattr(model, feature):
        raise HTTPException(403, '模型不可用或未获授权。')
    return Grant(budget, user.user_id, feature, model_id, model)


@dataclass(frozen=True)
class Grant:
    budget: 'Budget'
    user_id: str
    feature: str
    model_id: str
    settings: ModelSettings

    @property
    def calls(self):
        return min(3, self.settings.max_calls) if self.feature == 'assistant' else self.settings.max_calls

    def check(self):
        if select(self.feature, self.model_id) != self:
            raise HTTPException(409, '模型条件已变化，请重新核对。')

    @contextmanager
    def active(self):
        # No registry lookups while holding this gate: configure takes _lock first.
        with self.budget.gate:
            if self.budget.stop.is_set():
                raise HTTPException(409, '模型条件已变化，请重新核对。')
            yield

    def available(self):
        with self.budget.transaction() as db:
            self.budget.capacity(db, self, int(time()), new=True)


class Budget:
    def __init__(self, deployment, root, models, per_user, total):
        self.deployment, self.path = deployment, root / 'model-budget.sqlite'
        self.models = MappingProxyType(dict(models))
        if (not all(type(k) is str and k and type(v) is ModelSettings for k, v in self.models.items())
                or not all(type(x) is Limits for x in (per_user, total))):
            raise ValueError('invalid model configuration')
        self.per_user, self.total = per_user, total
        self.generation = uuid4().hex
        self.stop = Event()
        self.gate = Lock()
        with local_files.directory(root) as folder, local_files.locked(folder):
            if not self.path.exists():
                _create(folder, self.path.name)
        with self.transaction() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS requests(
                deployment TEXT, user TEXT, save TEXT, request TEXT, digest TEXT, ticket TEXT UNIQUE,
                PRIMARY KEY(deployment,user,save,request))''')
            db.execute('''CREATE TABLE IF NOT EXISTS calls(
                id TEXT PRIMARY KEY, deployment TEXT, user TEXT, model TEXT, ticket TEXT,
                period INTEGER, deadline INTEGER, state TEXT, cap INTEGER, base INTEGER, rate INTEGER,
                tokens INTEGER, micros INTEGER)''')
            db.execute('CREATE INDEX IF NOT EXISTS period ON calls(deployment,period,user)')
            db.execute('CREATE INDEX IF NOT EXISTS ticket ON calls(ticket,state)')
            db.execute('CREATE INDEX IF NOT EXISTS pending ON calls(deployment,state,deadline)')
            db.execute('CREATE TABLE IF NOT EXISTS corrections(id TEXT PRIMARY KEY, at INTEGER, tokens INTEGER)')

    @contextmanager
    def transaction(self):
        try:
            _private(self.path.lstat())
            for suffix in ('-journal', '-wal', '-shm'):
                try:
                    _private(Path(str(self.path) + suffix).lstat())
                except FileNotFoundError:
                    pass
            with closing(sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                yield db
        except (sqlite3.Error, OSError):
            raise HTTPException(503, '模型额度服务不可用。') from None

    def capacity(self, db, grant, now, *, new):
        model = grant.settings
        for user, limit in ((None, self.total), (grant.user_id, self.per_user)):
            args = self.deployment, user, user
            active, = db.execute('''SELECT count(*) FROM calls WHERE deployment=? AND (? IS NULL OR user=?)
                                    AND state='sent' AND deadline>?''', (*args, now)).fetchone()
            tokens, fee = db.execute('''SELECT coalesce(sum(tokens),0),coalesce(sum(micros),0) FROM calls
                WHERE deployment=? AND (? IS NULL OR user=?) AND period=?''', (*args, now // _DAY)).fetchone()
            count = grant.calls if new else 0
            if (active >= limit.concurrent or tokens + model.max_output_tokens * count > limit.daily_tokens
                    or fee + model.max_fee * count > limit.daily_micros):
                raise HTTPException(429, '模型并发、用量或费用已达上限。')

    def check_request(self, user, save, request, digest):
        with self.transaction() as db:
            self._unused(db, user, save, request, digest)

    def _unused(self, db, user, save, request, digest):
        row = db.execute('''SELECT digest FROM requests WHERE deployment=? AND user=? AND save=? AND request=?''',
                         (self.deployment, user, save, request)).fetchone()
        if row:
            raise HTTPException(409, '请求已派发，请核对回执，勿重复执行。' if digest == row[0]
                                else 'request_id 已用于不同请求')

    def dispatch(self, grant, ticket, save, request, digest):
        model, user = grant.settings, grant.user_id
        with self.transaction() as db:
            now = int(time())
            new = not db.execute('SELECT 1 FROM calls WHERE ticket=?', (ticket,)).fetchone()
            if new and request:
                self._unused(db, user, save, request, digest)
            self.capacity(db, grant, now, new=new)
            if new:
                if request:
                    db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?)',
                               (self.deployment, user, save, request, digest, ticket))
                db.executemany('INSERT INTO calls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                               ((uuid4().hex, self.deployment, user, grant.model_id, ticket, now // _DAY,
                                 now + 300, 'held', model.max_output_tokens, model.call_micros, model.token_micros,
                                 model.max_output_tokens, model.max_fee) for _ in range(grant.calls)))
            row = db.execute("SELECT id FROM calls WHERE ticket=? AND state='held' AND deadline>? LIMIT 1",
                             (ticket, now)).fetchone()
            if not row:
                raise HTTPException(429, '本次推理已达上限。')
            db.execute("UPDATE calls SET state='sent', deadline=? WHERE id=?", (now + _DAY, row[0]))
            return row[0]

    def release(self, ticket):
        with self.transaction() as db:
            db.execute("UPDATE calls SET state='unused', tokens=0, micros=0 WHERE ticket=? AND state='held'", (ticket,))

    def pending(self, client_id):
        """The sender returned without a meter. Keep the cap, free the worker."""
        with self.transaction() as db:
            db.execute("UPDATE calls SET state='pending' WHERE deployment=? AND id=? AND state='sent'",
                       (self.deployment, client_id))

    def settle(self, client_id, tokens):
        with self.transaction() as db:
            row = db.execute('SELECT state,cap FROM calls WHERE deployment=? AND id=?',
                             (self.deployment, client_id)).fetchone()
            if (not row or row[0] not in ('sent', 'pending', 'capped')
                    or type(tokens) is not int or not 0 <= tokens <= row[1]):
                return False
            if row[0] == 'capped':
                db.execute('INSERT INTO corrections VALUES(?,?,?)', (client_id, int(time()), tokens))
            db.execute("UPDATE calls SET state='settled', tokens=?, micros=base+rate*? WHERE id=?",
                       (tokens, tokens, client_id))
            return True

    def reconcile(self, lookup=None):
        now = int(time())
        with self.transaction() as db:
            db.execute("""UPDATE calls SET state='unused', tokens=0, micros=0
                          WHERE deployment=? AND state='held' AND deadline<=?""", (self.deployment, now))
            db.execute("UPDATE calls SET state='capped' WHERE deployment=? AND state IN ('sent','pending') AND deadline<=?",
                       (self.deployment, now))
            pending = db.execute("SELECT id,model FROM calls WHERE deployment=? AND state IN ('sent','pending')",
                                 (self.deployment,)).fetchall() if lookup else []
        for client_id, model in pending:
            try:
                tokens = lookup(model, client_id)
            except Exception:
                continue
            if tokens is not None:
                self.settle(client_id, tokens)

    def poll(self, lookup):
        while not self.stop.is_set():
            try:
                self.reconcile(lookup)
            except HTTPException:
                pass  # Fail closed on dispatch; resume accounting when storage recovers.
            self.stop.wait(60)


class Ticket:
    """A single request. The first sender atomically reserves the entire ceiling."""

    def __init__(self, grant, *, save=None, request=None, digest=None):
        self.grant = grant
        self.args = uuid4().hex, save, request, digest
        self.lock = Lock()
        self.closed = self.started = False

    def dispatch(self):
        # Caller holds the original user's publication guard until this handoff.
        with self.lock:
            if self.closed:
                raise HTTPException(409, '本次推理已结束。')
            self.grant.check()
            with self.grant.active():
                client_id = self.grant.budget.dispatch(self.grant, *self.args)
            self.started = True
            return client_id

    def close(self):
        with self.lock:
            self.closed = True
            if self.started:
                self.grant.budget.release(self.args[0])
