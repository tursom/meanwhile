"""Frozen semantic calls and disposable transport leases for ar/1.0.

Only JSON records enter the execution root. Policy functions belong to the
trusted host, never to an author manifest or an inference response.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import secrets
from threading import Lock
from time import monotonic
from typing import Callable

from compiler import canonical


class Blocked(ValueError):
    """A prior computation owns a conflicting read or write set."""


class BarrierPending(Blocked):
    """Host-only retry signal. Never expose pending records or tokens."""

    def __init__(self, blocking_tasks):
        super().__init__('operation depends on pending semantic work')
        self.blocking_tasks = tuple(blocking_tasks)


class BadProposal(ValueError):
    """The worker returned data outside the approved semantic contract."""


COGNITION = '@cognition/window/1'


def cognitive_task(scope, generation, *, mode, at, seq, reads, writes, cause):
    """Execution metadata only. Ready work has no frozen inference input."""
    if mode not in ('deferred', 'ready', 'must_complete'):
        raise BadProposal('unknown cognitive scheduling mode')
    hard = mode == 'must_complete'
    return dict(scope=scope, gen=generation, blocking_mode=mode, cause=cause,
                delay_kind='technical' if hard else 'subjective',
                causal_watermark=[at, seq] if hard else None,
                reads=sorted(set(reads)), writes=sorted(set(writes)))


@dataclass(frozen=True)
class Contract:
    ref: str
    reduce: Callable[[dict, dict, str], dict]
    project: Callable[[dict], dict] | None = None
    version: str = '1'


def _require(ok, error):
    if not ok:
        raise BadProposal(error)


def _json(value):
    return canonical.loads(canonical.canonical_bytes(value))


def _aliases(payload):
    _require(type(payload) is dict and payload.keys() <= {'stimuli', 'active_priors'}, 'unexpected projection')
    names = set()
    for group in payload.values():
        _require(type(group) is list and len(group) <= 256, 'invalid evidence list')
        for row in group:
            _require(type(row) is dict, 'invalid evidence')
            alias = row.get('alias')
            _require(type(alias) is str and 0 < len(alias) <= 64 and alias not in names,
                     'missing or ambiguous evidence alias')
            names.add(alias)
    return names


def _check_public(value):
    if type(value) is list:
        for v in value:
            _check_public(v)
    if type(value) is dict:
        private = {'origin_cid', 'epistemic_source', 'scope_id', 'task_key', 'delivery_token',
                   'snapshot_cid', 'source_id', 'entity_id', 'generation', 'audit', 'raw_history'}
        _require(not private.intersection(value), 'protected field in external data')
        for v in value.values():
            _check_public(v)


def freeze(contract, task, *, stimulus, priors=None):
    """The caller supplies just the admitted frame or the current permitted stub."""
    source = {'stimulus': _json(stimulus), 'priors': _json(priors or {})}
    if contract.project is not None:
        payload = _json(contract.project(source))
    else:
        payload = {dest: [dict(alias=f'{prefix}{i}', value=value)
                          for i, value in enumerate(record.values())]
                   for dest, prefix, record in [('stimuli', 's', source['stimulus']),
                                                ('active_priors', 'p', source['priors'])]}
    _aliases(payload)
    _check_public(payload)
    _require(len(canonical.canonical_bytes(payload)) <= task['limits']['max_bytes'], 'projection too large')
    return payload


def task_key(save_id, branch, record):
    return canonical.digest([save_id, branch, record['event'], record['ordinal'], record['scope'],
                             record['gen'], record['artifact'], record['rule'], record['task'],
                             record['at'], record['contract'], record['version'], record['projection_cid']])


def conflicts(record, scope, *, reads=(), writes=()):
    """Slots are scope-local. None is a conservative whole-scope access."""
    if record.get('blocking_mode', 'must_complete') in ('deferred', 'ready') or record['scope'] != scope:
        return False
    if writes is None or reads is None:
        return True
    w = set(record['writes'])
    return not w.isdisjoint(reads) or not (w | set(record['reads'])).isdisjoint(writes)


def barrier(pending, scope, *, reads=(), writes=()):
    blocked = [r['id'] for r in pending if conflicts(r, scope, reads=reads, writes=writes)]
    if blocked:
        raise BarrierPending(blocked)


def _normalize(proposal, names):
    # Evidence references are structured. Never rewrite substrings in ordinary text.
    if type(proposal) is list:
        return [_normalize(v, names) for v in proposal]
    if type(proposal) is not dict:
        return proposal
    result = {}
    for key, value in proposal.items():
        if key == 'evidence':
            _require(type(value) is list and all(type(v) is str and v in names for v in value),
                     'unknown evidence alias')
            result[key] = [names[v] for v in value]
        else:
            result[key] = _normalize(value, names)
    return result


@dataclass(frozen=True)
class Lease:
    key: str
    branch: str
    generation: int
    expires: float
    audience: str
    aliases: dict
    record_id: str

    def normalize(self, proposal):
        # The wire contract may represent certainty as a decimal JSON number.
        # Normalize just that field before the integer-only IR boundary.
        if type(proposal) is dict and type(proposal.get('claims')) is list:
            claims = []
            for row in proposal['claims']:
                if type(row) is dict and type(row.get('certainty')) is float:
                    n = row['certainty']
                    _require(0 <= n <= 1, 'certainty outside [0, 1]')
                    row = dict(row, certainty=str(n))
                claims.append(row)
            proposal = dict(proposal, claims=claims)
        value = _json(proposal)
        _require(type(value) is dict, 'proposal must be a JSON object')
        _check_public(value)
        return _normalize(value, self.aliases)


class Deliveries:
    """One trusted dispatcher per branch. A restart forgets every old attempt."""

    def __init__(self, *, clock=monotonic, ttl=60):
        if not 0 < ttl <= 86400:
            raise ValueError('invalid delivery timeout')
        self._clock, self._ttl = clock, ttl
        self._leases = {}
        self._tokens = {}
        self._lock = Lock()

    def _remove(self, token):
        old = self._leases.pop(token, None)
        if old is not None:
            self._tokens.pop(old.key, None)

    def cancel(self, token):
        with self._lock:
            self._remove(token)

    def issue(self, record, key, branch, generation, *, retry=False, timeout_ms=15000):
        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise ValueError('invalid invocation timeout')
        with self._lock:
            now = self._clock()
            for token, lease in list(self._leases.items()):
                if lease.expires <= now or (lease.branch == branch and lease.generation != generation):
                    self._remove(token)
            prior = self._tokens.get(key)
            if prior and not retry:
                return None
            payload = deepcopy(record['payload'])
            aliases = {}
            for group in payload.values():
                for item in group:
                    opaque = secrets.token_urlsafe(12)
                    aliases[opaque] = item['alias']
                    item['alias'] = opaque
            if prior:
                self._remove(prior)
            token = secrets.token_urlsafe(32)
            self._tokens[key] = token
            self._leases[token] = Lease(key, branch, generation, now + self._ttl, record['execution'],
                                         aliases, record['id'])
            return dict(execution=record['execution'], delivery_token=token,
                        contract_ref=record['contract'], payload=payload,
                        budget=dict(max_output_tokens=record['max_output_tokens'],
                                    timeout_ms=min(timeout_ms, max(1, int(self._ttl * 1000)))))

    def accept(self, token, branch, generation, audience):
        with self._lock:
            return self._live(token, branch, generation, audience)

    def _live(self, token, branch, generation, audience):
        lease = self._leases.get(token) if type(token) is str else None
        if not lease or lease.branch != branch or lease.generation != generation or (
                lease.expires <= self._clock() or lease.audience != audience):
            raise PermissionError('invalid or expired delivery')
        return lease

    @contextmanager
    def consuming(self, token, branch, generation, audience):
        """Serialize final publication with cancellation and retry, never inference."""
        with self._lock:
            yield self._live(token, branch, generation, audience)
            self._remove(token)


def reduce_proposal(contract, record, proposal):
    """A trusted, version-bound reducer is mandatory even for contextual tasks."""
    if contract.ref != record['contract'] or contract.version != record['version']:
        raise PermissionError('contract changed')
    if canonical.digest(record['payload']) != record['projection_cid']:
        raise PermissionError('projection changed')
    try:
        output = contract.reduce(deepcopy(proposal), deepcopy(record['payload']), contract.ref)
        _require(type(output) is dict, 'expected a verified record')
        return _json(output)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise BadProposal('contract rejected semantic proposal') from exc


def subject_view(value):
    if type(value) is dict:
        return {k: subject_view(v) for k, v in value.items()
                if k not in ('epistemic_source', 'origin_cid', 'audit', 'evidence', 'task_key')}
    if type(value) is list:
        return [subject_view(v) for v in value]
    return value
