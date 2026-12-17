"""Trusted ar/1.0 boundary. No scheduling, token redemption, reduction or publication.

The embedding service supplies live deployment attestation, approved contracts and
already projected payloads. Neither a prompt nor a Python thread is a sandbox.
Only install a provider whose *inference environment* enforces the attested
restrictions, including destruction after each attempt. The transport can reach
the configured inference endpoint; the model cannot use it for retrieval.
"""

from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import Context
from dataclasses import dataclass, field, replace
from http.client import HTTPSConnection
import json
import math
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic
from typing import Callable
from urllib.parse import urlsplit


class HostError(ValueError):
    """Dispatch failed. Never interpret this as a negative proposal."""


class MalformedCompletion(HostError):
    """Only the generated JSON was invalid, not transport or metering."""


def _require(ok, message):
    if not ok:
        raise HostError(message)


def _positive(n):
    return type(n) is int and 0 < n <= 2**31 - 1


@dataclass(frozen=True, kw_only=True)
class Capabilities:
    # Positive assertions by the deployment operator, NOT provider/model reports.
    protocol_version: str = ''
    trusted: bool = False
    structured_output: bool = False
    history_scrubbing: bool = False
    isolated_context: bool = False
    restricted_tools: bool = False
    no_network: bool = False
    no_filesystem: bool = False
    no_retrieval: bool = False
    no_shared_history: bool = False
    no_cross_task_cache: bool = False
    no_session_reuse: bool = False
    max_concurrent_workers: int = 0
    max_payload_bytes: int = 0
    max_output_tokens: int = 0
    max_output_bytes: int = 0
    max_timeout_ms: int = 0


@dataclass(frozen=True)
class Contract:
    execution: str
    instruction: str  # Task and proposal format; never derived from a dispatch envelope.
    permanently_public: bool = False


@dataclass(frozen=True)
class Request:
    instruction: str
    input_json: str
    max_output_tokens: int
    timeout_ms: int


@dataclass(frozen=True)
class Completion:
    text: str
    output_tokens: int  # Trusted backend meter, not part of the generated JSON.


@dataclass(frozen=True)
class Admission:
    """Fresh L1 approval for the whole turn, including projection and retention."""
    projection: dict
    authorized: bool = False
    accepts_priors: bool = False
    permanently_public: bool = False


@dataclass
class Narrator:
    """One trusted, exclusively owned L1 session. Generate A and B in one call.

    scrub must discard all transient state including tools, drafts, summaries and
    prefix caches, or fail. published reads only externally committed public text.
    """
    admit: Callable[[str, dict], Admission]
    published: Callable[[], list[str]]
    generate: Callable[[Request], Completion]
    scrub: Callable[[], bool]
    sealed: bool = field(default=False, init=False)


@dataclass(frozen=True)
class Draft:
    """Both channels are untrusted. Never append a draft directly to history."""
    narrative_blocks: list[str]
    proposal: dict


_MAX_BYTES = 1 << 20
JSON_SUFFIX = '\nReturn the proposal as a single JSON object.'
_ENVELOPE = {'execution', 'contract_ref', 'payload', 'budget', 'delivery_token'}
_DENY = {'allow_network', 'allow_filesystem', 'allow_history', 'allow_cross_task_cache'}
_PRIVATE = frozenset('delivery_token task_key taskkey origin_cid root_cid branch_id save_id '
                     'branch_delivery_revision target_scope_gen objective_id global_sequence '
                     'entity_id source_id scope_id generation snapshot_cid epistemic_source '
                     'audit sandbox_policy tools messages main_conversation raw_history history '
                     'execution contract_ref budget'.split())


def _encode(value, limit, *, model_input=False):
    # Bound expansion before serializing even a cyclic/shared Python input.
    remaining = limit

    def visit(v, depth):
        nonlocal remaining
        remaining -= len(v) + 2 if type(v) is str else 1
        _require(remaining >= 0 and depth <= 48, 'JSON limit exceeded')
        if type(v) is dict:
            for k, item in v.items():
                _require(type(k) is str, 'invalid JSON key')
                visit(k, depth + 1)
                _require(not model_input or k.casefold() not in _PRIVATE, 'private input field')
                visit(item, depth + 1)
        elif type(v) is list:
            for item in v:
                visit(item, depth + 1)
        elif type(v) is float:
            _require(math.isfinite(v), 'non-finite JSON number')
        elif type(v) is int:
            _require(-2**63 <= v < 2**63, 'integer overflow')
        else:
            _require(v is None or type(v) in (str, bool), 'invalid JSON type')

    visit(value, 0)
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        _require(len(text.encode()) <= limit, 'JSON byte limit exceeded')
        return text
    except UnicodeError:
        raise HostError('invalid Unicode') from None


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), 'duplicate JSON key')
    return obj


def _object(text, limit):
    _require(type(text) is str and len(text) <= limit, 'invalid or oversized output')
    try:
        _require(len(text.encode()) <= limit, 'oversized output')
        obj = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise HostError('invalid JSON output') from None
    _require(type(obj) is dict, 'expected a JSON object')
    _encode(obj, limit)  # Reject NaN, numeric overflow, surrogates and excessive depth.
    return obj


@dataclass(frozen=True)
class LocalProvider:
    """Offline test double. One simulated token per UTF-8 byte; no isolation claim."""
    reply: Callable[[Request], str]

    def __call__(self, request: Request) -> Completion:
        text = self.reply(request)
        return Completion(text, len(text.encode()))


@dataclass(frozen=True)
class ChatProvider:
    """Stateless OpenAI-compatible chat completions transport to one trusted URL.

    No ambient credentials, proxy, cookies, redirects, retries or agent SDK.
    Requires an endpoint with tools, retrieval and shared caching disabled there
    as well. store=False alone is *not* an attestation of those properties.
    """
    endpoint: str
    model: str
    api_key: str = field(default='', repr=False)
    wire_guard: Callable[[Request, bytes], None] | None = field(default=None, repr=False)

    def __post_init__(self):
        url = urlsplit(self.endpoint)
        _require(url.scheme == 'https' and url.hostname and not url.username and not url.password
                 and not url.query and not url.fragment and url.path.startswith('/')
                 and type(self.model) is str and self.model.strip(), 'invalid provider configuration')

    def __call__(self, request: Request) -> Completion:
        return self._complete(request)

    def _complete(self, request: Request, *, smoke_report=None) -> Completion:
        url = urlsplit(self.endpoint)
        body = dict(model=self.model, messages=[dict(role='system', content=request.instruction),
                    dict(role='user', content=request.input_json)], stream=False, store=False,
                    tool_choice='none', response_format={'type': 'json_object'},
                    max_completion_tokens=request.max_output_tokens)
        headers = {'Content-Type': 'application/json', 'Connection': 'close'}
        if self.api_key:
            headers['Authorization'] = 'Bearer ' + self.api_key
        data = _encode(body, 2 * _MAX_BYTES).encode()
        if self.wire_guard is not None:
            self.wire_guard(request, data)
        conn = HTTPSConnection(url.hostname, url.port, timeout=request.timeout_ms / 1000)
        try:
            conn.request('POST', url.path, data, headers)
            response = conn.getresponse()
            if smoke_report is not None:
                smoke_report(status=response.status)
            _require(response.status == 200, 'inference unavailable')
            raw = response.read(_MAX_BYTES + 1)
        finally:
            conn.close()
        result = _object(raw.decode('utf-8'), _MAX_BYTES)
        choices, usage = result['choices'], result['usage']
        cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        if smoke_report is not None:
            finish = choices[0].get('finish_reason') if choices else None
            smoke_report(cached_tokens=cached if type(cached) is int else None,
                         finish=finish if finish in ('stop', 'length', 'content_filter') else 'other')
        _require(type(choices) is list and len(choices) == 1 and choices[0]['finish_reason'] == 'stop',
                 'incomplete generation')
        msg = choices[0]['message']
        _require(msg['role'] == 'assistant' and not any(msg.get(k) for k in
                 ('tool_calls', 'function_call', 'refusal', 'annotations')) and
                 (not cached or smoke_report is not None), 'unexpected provider state')
        return Completion(msg['content'], usage['completion_tokens'])


class Host:
    """One deployment binding and worker quota shared by all callers.

    Pass handshake() to compiler Bindings.levels. Use check() for each selected
    contract at assembly and again before publication. A changed attestation
    requires a new binding; runtime failure never selects a fallback.
    """

    def __init__(self, *, attest: Callable[[], Capabilities], contracts: dict[str, Contract],
                 provider: Callable[[Request], Completion] | None = None,
                 narrator: Narrator | None = None, max_isolated_tasks_per_turn: int = 10):
        self._attest = attest
        self._caps = self._live()
        self._contracts = dict(contracts)
        self._provider = provider
        self._narrator = narrator
        self._public_only = False
        self._session = Lock()
        _require(_positive(max_isolated_tasks_per_turn), 'invalid batch quota')
        self._window = max_isolated_tasks_per_turn
        workers = self._caps.max_concurrent_workers
        self._slots = BoundedSemaphore(workers if _positive(workers) else 0)

    def _live(self):
        try:
            caps = self._attest()
        except Exception:
            raise HostError('attestation unavailable') from None
        _require(type(caps) is Capabilities, 'invalid attestation')
        return caps

    def handshake(self) -> frozenset[str]:
        caps = self._live()
        _require(caps == self._caps and all(type(value) is type(vars(self._caps)[key])
                 for key, value in vars(caps).items()), 'deployment changed')
        if (caps.protocol_version != 'ar/1.0' or caps.trusted is not True or caps.structured_output is not True
                or not all(map(_positive, (caps.max_payload_bytes, caps.max_output_bytes,
                                           caps.max_timeout_ms, caps.max_output_tokens)))
                or max(caps.max_payload_bytes, caps.max_output_bytes) > _MAX_BYTES):
            return frozenset()
        levels = set()
        if (callable(self._provider) and _positive(caps.max_concurrent_workers)
                and all(flag is True for flag in (caps.isolated_context, caps.restricted_tools,
                    caps.no_network, caps.no_filesystem, caps.no_retrieval, caps.no_shared_history,
                    caps.no_cross_task_cache, caps.no_session_reuse))):
            levels.add('isolated')
        n = self._narrator
        if (type(n) is Narrator and not n.sealed and
                all(map(callable, (n.admit, n.published, n.generate, n.scrub)))):
            levels.add('contextual')
        return frozenset(levels)

    def check(self, contract_ref: str, *, payload_bytes=0) -> Contract:
        _require(type(contract_ref) is str and contract_ref.strip(), 'invalid contract reference')
        contract = self._contracts.get(contract_ref)
        _require(type(contract) is Contract and type(contract.execution) is str and type(contract.instruction) is str
                 and contract.instruction.strip() and contract.execution in self.handshake(),
                 'contract unavailable')
        _require(type(payload_bytes) is int and 0 <= payload_bytes <= self._caps.max_payload_bytes,
                 'payload exceeds deployment limit')
        if contract.execution == 'contextual' and contract.permanently_public is not True:
            _require(self._caps.history_scrubbing is True and not self._public_only, 'scrubbing unavailable')
        return contract

    def _prepare(self, envelope, level):
        _require(type(envelope) is dict and envelope.keys() in (_ENVELOPE, _ENVELOPE | {'sandbox_policy'})
                 and type(envelope['execution']) is str and envelope['execution'] == level
                 and type(envelope['payload']) is dict,
                 'invalid dispatch envelope')
        # Optional wire declaration is a constraint, never a source of capabilities.
        if 'sandbox_policy' in envelope:
            policy = envelope['sandbox_policy']
            _require(type(policy) is dict and policy.keys() == _DENY | {'allow_tools'}
                     and type(policy['allow_tools']) is list and not policy['allow_tools']
                     and all(policy[k] is False for k in _DENY), 'unsupported sandbox policy')
        ref, budget, token = envelope['contract_ref'], envelope['budget'], envelope['delivery_token']
        contract = self.check(ref)
        _require(contract.execution == level and type(token) is str and token.strip(), 'invalid dispatch')
        _require(type(budget) is dict and budget.keys() == {'max_output_tokens', 'timeout_ms'}, 'invalid budget')
        count, timeout = budget['max_output_tokens'], budget['timeout_ms']
        _require(_positive(count) and count <= self._caps.max_output_tokens and _positive(timeout)
                 and timeout <= self._caps.max_timeout_ms, 'unsupported budget')
        data = _encode(envelope['payload'], self._caps.max_payload_bytes, model_input=True)
        instruction = contract.instruction
        if level == 'contextual':
            instruction += '\nReturn JSON: narrative_blocks (public strings) and semantic_envelope (proposal object).'
        else:
            instruction += JSON_SUFFIX
        _require(token not in instruction and token not in data and json.dumps(token, ensure_ascii=False)[1:-1]
                 not in data, 'transport token in model input')
        return ref, Request(instruction, data, count, timeout)

    def _context(self, n, ref, request, token):
        try:
            approval = n.admit(ref, json.loads(request.input_json))
            _require(type(approval) is Admission and approval.authorized is True
                     and approval.accepts_priors is True and type(approval.projection) is dict,
                     'context not authorized')
            if self._caps.history_scrubbing is not True or self._public_only:
                _require(approval.permanently_public is True, 'turn not public')
            history = n.published()
        except Exception:
            raise HostError('context not authorized') from None
        _require(type(history) is list and all(type(s) is str for s in history), 'invalid public history')
        data = _encode(dict(published=history, projection=approval.projection, payload=json.loads(request.input_json)),
                       self._caps.max_payload_bytes, model_input=True)
        _require(token not in data and json.dumps(token, ensure_ascii=False)[1:-1] not in data,
                 'transport token in context')
        return replace(request, input_json=data)

    def _generate(self, generate, request, ref, deadline):
        self.check(ref)
        remaining = math.ceil((deadline - monotonic()) * 1000)
        _require(remaining > 0, 'inference timeout')
        try:
            reply = generate(replace(request, timeout_ms=remaining))
        except TimeoutError:
            raise HostError('inference timeout') from None
        except Exception:
            raise HostError('generation failed') from None
        _require(monotonic() < deadline, 'inference timeout')
        _require(type(reply) is Completion and _positive(reply.output_tokens)
                 and reply.output_tokens <= request.max_output_tokens, 'output token limit')
        _require(type(reply.text) is str and len(reply.text.encode(errors='replace')) <= self._caps.max_output_bytes,
                 'invalid completion size')
        try:
            obj = _object(reply.text, self._caps.max_output_bytes)
        except HostError:
            raise MalformedCompletion('invalid generated JSON') from None
        self.check(ref)
        _require(monotonic() < deadline, 'inference timeout')
        return obj

    def piggyback(self, envelope: dict) -> Draft:
        """L1 only. Runs inline, not in an isolated worker. No implicit publication."""
        with self._session:
            ref, request = self._prepare(envelope, 'contextual')
            n = self._narrator
            try:
                request = self._context(n, ref, request, envelope['delivery_token'])
                obj = self._generate(n.generate, request, ref, monotonic() + request.timeout_ms / 1000)
                _require(obj.keys() == {'narrative_blocks', 'semantic_envelope'}
                         and type(obj['narrative_blocks']) is list
                         and all(type(s) is str for s in obj['narrative_blocks'])
                         and type(obj['semantic_envelope']) is dict, 'invalid L1 channels')
            finally:
                clean = False
                try:
                    clean = n.scrub() is True
                except Exception:
                    pass
                finally:
                    if not clean:
                        n.sealed = self._public_only = True
                _require(clean, 'session sealed')
            self.check(ref)
            return Draft(obj['narrative_blocks'], obj['semantic_envelope'])

    def rebuild(self, narrator: Narrator):
        """Install a fresh session after a scrub failure. Only public turns until reassembly."""
        with self._session:
            _require(self._narrator is not None and self._narrator.sealed
                     and type(narrator) is Narrator and not narrator.sealed, 'fresh session required')
            self._narrator = narrator  # Next turn rereads published text and current projection.

    def infer(self, envelope: dict) -> dict:
        if type(envelope) is dict and envelope.get('execution') == 'contextual':
            return self.piggyback(envelope).proposal
        return self._isolated(self._prepare(envelope, 'isolated'))

    def _isolated(self, prepared, submitted=None, timing=None):
        ref, request = prepared
        deadline = monotonic() + request.timeout_ms / 1000
        _require(self._slots.acquire(timeout=request.timeout_ms / 1000), 'worker timeout')
        result = Future()

        def run():
            try:
                if timing is None:
                    value = self._generate(self._provider, request, ref, deadline)
                else:
                    start = monotonic()
                    timing['queue_ms'] = (start - submitted) * 1000
                    try:
                        value = self._generate(self._provider, request, ref, deadline)
                    finally:
                        timing['worker_exec_ms'] = (monotonic() - start) * 1000
                result.set_result(value)
            except BaseException as exc:
                result.set_exception(exc)
            finally:
                # A late backend still occupies its slot, even after the caller leaves.
                self._slots.release()

        try:
            Thread(target=Context().run, args=(run,), daemon=True).start()
        except BaseException:
            self._slots.release()
            raise
        try:
            return result.result(timeout=max(0, deadline - monotonic()))
        except TimeoutError:
            raise HostError('inference timeout') from None

    @property
    def batch_limit(self):
        return self._window

    def infer_batch(self, envelopes: list[dict], *, timings=None) -> list[dict]:
        """One caller-selected L2 window. Reject overflow before dispatch; preserve input order."""
        _require(type(envelopes) is list and len(envelopes) <= self._window, 'batch quota exceeded')
        if not envelopes:
            return []
        requests = [self._prepare(envelope, 'isolated') for envelope in envelopes.copy()]
        if timings is not None:
            start = monotonic()
            timings.extend({} for _ in requests)
        if len(requests) == 1:
            if timings is not None:
                return [self._isolated(requests[0], start, timings[0])]
            return [self._isolated(requests[0])]
        with ThreadPoolExecutor(min(len(requests), self._caps.max_concurrent_workers)) as pool:
            if timings is not None:
                return list(pool.map(self._isolated, requests, [start] * len(requests), timings))
            return list(pool.map(self._isolated, requests))
