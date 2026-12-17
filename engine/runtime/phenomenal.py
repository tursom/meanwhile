"""Isolated subjective input. Only the rendered payload crosses the model boundary."""

from dataclasses import dataclass, field
from itertools import groupby
import secrets
from threading import Lock

from compiler import canonical
from domains import retained
from domains.communication import CONTRACT
from . import tasks


SECTIONS = ('self_identity', 'current_state', 'new_perceptions', 'associative_context', 'pending_items')


def _natural(n):
    return type(n) is int and 0 <= n <= canonical.MAX_INT


@dataclass(frozen=True)
class ProjectionRequest:
    snapshot_root: str
    scope: str
    generation: int
    minute: int
    causal_seq: int
    watermark: int
    max_items: int = 32
    max_bytes: int = 4096
    recall_calls: int = 4


@dataclass(frozen=True)
class LocalItem:
    """A subject-owned representation, never a world description or audit row."""
    section: str
    text: str
    minute: int
    causal_seq: int
    local_seq: int
    about: int | None = None
    salience: int = 0
    fidelity: str = 'vivid'
    node: str | None = None
    affordance: str | None = None
    feedback: int | None = None


@dataclass(frozen=True)
class SubjectSnapshot:
    """Trusted reader's already authorized snapshot; proxy numbers are scope-local."""
    snapshot_root: str
    scope: str
    generation: int
    appearances: tuple[tuple[str, int], ...]
    items: tuple[LocalItem, ...]
    cognition_policy: str = retained.LEGACY
    signals: tuple = ()


@dataclass(frozen=True)
class FrozenCognitiveInput:
    request: ProjectionRequest
    payload: bytes
    recall: tuple[tuple[str, str, str], ...]
    bindings: tuple = ()  # host only: evidence alias -> typed local reference


def _render(rows, handles=None):
    def ref(key):
        # Reserve exactly the wire width of Deliveries.issue's token_urlsafe(12).
        return {'handle': 'x' * 16 if handles is None else handles[key]}

    result = {name: [] for name in SECTIONS}
    for i, (section, content, about) in enumerate(rows):
        row = dict(content, ref=ref(f's{i}'))
        if about is not None:
            row['about'] = ref(about)
        result[section].append(row)
    return result


def _read_only(*_):
    raise tasks.BadProposal('input-only contract')


class PhenomenalProjector:
    @staticmethod
    def freeze(req, snapshot, perceptions):
        if (req.snapshot_root, req.scope, req.generation) != (snapshot.snapshot_root, snapshot.scope, snapshot.generation):
            raise PermissionError('unbound subjective snapshot')
        if (not all(map(_natural, (req.generation, req.minute, req.causal_seq, req.watermark, req.recall_calls)))
                or not _natural(req.max_items) or not _natural(req.max_bytes)
                or not 0 < req.max_items <= 256 or not 0 < req.max_bytes <= canonical.MAX_BYTES):
            raise ValueError('invalid projection request')
        at = req.minute, req.causal_seq
        marks = dict(snapshot.appearances)
        if (len(marks) != len(snapshot.appearances) or
                any(not canonical.frame_text_fits(mark, 1440) or not _natural(proxy) for mark, proxy in marks.items())):
            raise ValueError('ambiguous subjective binding')
        ranked, recall = [], []
        policy = snapshot.cognition_policy
        if policy not in (retained.LEGACY, retained.SCOPED):
            raise ValueError('unsupported cognition policy')
        for item in snapshot.items:
            if not all(map(_natural, (item.minute, item.causal_seq, item.local_seq))):
                raise ValueError('invalid subjective position')
            if (item.minute, item.causal_seq) > at or item.fidelity == 'faded':
                continue
            if (item.section not in SECTIONS or item.section == 'new_perceptions'
                    or (item.about is not None and not _natural(item.about)) or not _natural(item.salience)
                    or item.fidelity not in ('vivid', 'gist') or not canonical.frame_text_fits(item.text, 4096)):
                raise ValueError('invalid subjective representation')
            key = (-item.salience, item.minute, item.local_seq)
            if item.section == 'associative_context' and item.about is not None:
                recall.append((key, item.about, item.fidelity, item.text))
            if item.fidelity == 'vivid' and retained.permits(policy, item.fidelity):
                data = dict(text=item.text)
                # The originating domain authorizes affordances before capture.
                if item.affordance is not None:
                    if type(item.affordance) is not str or not item.affordance:
                        raise ValueError('invalid affordance')
                    data['affordance'] = item.affordance
                binding = ('node', item.node)
                if item.feedback is not None:
                    data['type'] = 'proprioceptive.feedback'
                    binding = ('feedback', item.feedback)
                ranked.append((key, item.section, data, item.about, binding))
        for seq, signal in snapshot.signals:
            minute = signal['minute']
            if not _natural(seq) or not _natural(minute) or minute > req.minute:
                raise ValueError('invalid activity signal')
            data = dict(type=signal['type'])
            if 'amplitude' in signal:
                data['amplitude'] = signal['amplitude']
            ranked.append(((0, minute, seq), 'new_perceptions', data, None, ('signal', seq)))
        for facet in perceptions:
            if facet is None or (facet.scope, facet.generation) != (req.scope, req.generation):
                continue
            if (facet.minute, facet.causal_seq) > at or facet.local_seq <= req.watermark:
                continue
            ranked.append(((0, facet.minute, facet.local_seq), 'new_perceptions', facet.wire(),
                           marks.get(facet.appearance), ('perception', facet.local_seq)))

        # Do not split an indistinguishable class at the cutoff. A local proxy
        # number orders references *within* the class, never decides admission.
        def visible_key(row):
            return row[0], row[1], canonical.canonical_bytes(row[2])

        ranked.sort(key=lambda r: (visible_key(r), r[3] if r[3] is not None else -1))
        selected, objects, targets = [], {}, []
        if len(canonical.canonical_bytes(_render([]))) > req.max_bytes:
            raise ValueError('insufficient invocation budget')
        for _, group in groupby(ranked, visible_key):
            candidate, bindings = selected.copy(), objects.copy()
            refs = []
            for _, section, content, proxy, target in group:
                about = None if proxy is None else bindings.setdefault(proxy, f'p{len(bindings)}')
                candidate.append((section, content, about))
                refs.append(target)
            if len(candidate) > req.max_items or len(canonical.canonical_bytes(_render(candidate))) > req.max_bytes:
                break
            selected, objects = candidate, bindings
            targets.extend(refs)

        # The ar/1.0 evidence and object slots are frozen before any lease exists.
        payload = tasks.freeze(tasks.Contract(CONTRACT, _read_only), {'limits': {'max_bytes': canonical.MAX_BYTES}},
                               stimulus={f'{i:03}': list(row) for i, row in enumerate(selected)},
                               priors={f'{i:03}': None for i in range(len(objects))})
        rows = tuple((objects[proxy], fidelity, text) for _, proxy, fidelity, text in sorted(recall)
                     if proxy in objects)
        refs = [(f's{i}', target) for i, target in enumerate(targets)]
        refs.extend((alias, ('object', proxy)) for proxy, alias in objects.items())
        return FrozenCognitiveInput(req, canonical.canonical_bytes(payload), rows, tuple(refs))


@dataclass
class DeliveryLease:
    """Host-only registry. Paths are relative to a particular input or reply."""
    token: str
    snapshot_root: str
    issued_handles: frozenset[str]
    paths: dict = field(default_factory=dict)
    bindings: dict = field(default_factory=dict, repr=False)

    def reference(self, target):
        for token, bound in self.bindings.items():
            if bound == target:
                return {'handle': token}
        token = secrets.token_urlsafe(12)
        if token in self.issued_handles:
            raise PermissionError('ambiguous local handle')
        self.bindings[token] = target
        self.issued_handles |= {token}
        return {'handle': token}

    def register(self, label, payload):
        for section in SECTIONS if label == 0 else ('rows',):
            for index, row in enumerate(payload[section]):
                for slot in ('about', 'ref'):
                    if slot in row:
                        handle = row[slot]['handle']
                        if handle not in self.issued_handles:
                            raise PermissionError('unissued handle')
                        self.paths[label, section, index, slot] = handle


class ScopedRecallSandbox:
    """A trusted, lease-bound read endpoint, not a world or database handle."""
    def __init__(self, frozen, deliveries, token, branch, revision):
        self._deliveries, self._frozen = deliveries, frozen
        self._args = token, branch, revision, 'isolated'
        lease = deliveries.accept(*self._args)
        self.registry = DeliveryLease(token, frozen.request.snapshot_root, frozenset(lease.aliases))
        refs = dict(frozen.bindings)
        self.registry.bindings.update({opaque: refs[name] for opaque, name in lease.aliases.items()})
        self.scoped_reader = None
        self._calls = 0
        self._lock = Lock()
        self._invocation = None

    def begin_invocation(self):
        """Claim this delivery once; never trust a caller's mutable envelope."""
        with self._lock:
            self.validate_delivery()
            if self._invocation is None or self._calls:
                raise PermissionError('delivery already in use')
            invocation, self._invocation = self._invocation, None
            return canonical.loads(invocation), self._frozen.request

    def validate_delivery(self):
        self._deliveries.accept(*self._args)

    def query_recall(self, ref):
        with self._lock:
            lease = self._deliveries.accept(*self._args)
            req = self._frozen.request
            if self._calls >= req.recall_calls:
                raise tasks.BadProposal('recall budget exhausted')
            self._calls += 1
            if self.scoped_reader is not None:
                result = self.scoped_reader(ref, self.registry)
                self.registry.register(self._calls, result)
                return result
            token = ref.get('handle') if type(ref) is dict and set(ref) == {'handle'} else None
            name = lease.aliases.get(token) if type(token) is str else None
            result = dict(rows=[], complete=True)
            for proxy, fidelity, text in self._frozen.recall:
                if proxy != name:
                    continue
                row = dict(about={'handle': token}, fidelity=fidelity, text=text)
                if (len(result['rows']) == req.max_items or
                        len(canonical.canonical_bytes(dict(rows=[*result['rows'], row], complete=False))) > req.max_bytes):
                    result['complete'] = False
                    break
                result['rows'].append(row)
            self.registry.register(self._calls, result)
            return result


class CausalFreezeCapture:
    """Trusted breakpoint driver. No post-settle hook and no publication rights."""
    max_output_tokens = 512
    timeout_ms = 15000

    def __init__(self, deliveries):
        self.deliveries = deliveries

    @staticmethod
    def capture(req, snapshot, perceptions, *, pending):
        # Same conservative whole-scope barrier as a PersistentRuntime read.
        tasks.barrier(pending, req.scope, reads=None)
        return PhenomenalProjector.freeze(req, snapshot, perceptions)

    def dispatch(self, frozen, *, branch, revision, retry=False):
        req = frozen.request
        key = canonical.digest([CONTRACT, branch, req.snapshot_root, req.scope, req.generation,
                                req.minute, req.causal_seq, req.watermark])
        record = dict(id=key, execution='isolated', contract=CONTRACT, max_output_tokens=self.max_output_tokens,
                      payload=canonical.loads(frozen.payload))
        envelope = self.deliveries.issue(record, key, branch, revision, retry=retry, timeout_ms=self.timeout_ms)
        if envelope is None:
            return None
        token = envelope['delivery_token']
        try:
            sandbox = ScopedRecallSandbox(frozen, self.deliveries, token, branch, revision)
            lease = self.deliveries.accept(token, branch, revision, 'isolated')
            handles = {name: handle for handle, name in lease.aliases.items()}
            envelope['payload'] = _render([r['value'] for r in record['payload']['stimuli']], handles)
            if len(canonical.canonical_bytes(envelope['payload'])) > req.max_bytes:
                raise ValueError('unexpected wire size')
            sandbox.registry.register(0, envelope['payload'])
            sandbox._invocation = canonical.canonical_bytes(dict(payload=envelope['payload'], budget=envelope['budget']))
            return envelope, sandbox
        except Exception:
            self.deliveries.cancel(token)
            raise
