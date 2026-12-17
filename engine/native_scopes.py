"""Trusted, request-local scope adapter for native_story.Story.

Pass a deployment-owned story_server.turn_binding.TurnBinding directly, or
pin a separate application and live save ACL (use the same lock for revocation):

    turn = TurnBinding.assemble(assembly, packages, bindings=mounts,
        authority=session, host=host, policies=reducers, ref='hearing/1',
        plan=channel.plan, sample=channel.sample, project=project,
        render=render, validate=validate)
    binding = Binding('studio', turn, authorize=lambda sid: sid in allowed,
                      lock=deployment_lock)
    story = Story(path, binding=binding)
    story.play({'input': 'Listen', 'minutes': 1}, branch='main',
               expected=position, request_id='listen-1')

The host grants access to a new save at start (its id is generated there).
Never construct bindings or commands from request JSON. Bump ref when changing
callbacks. A bare TurnBinding uses its ref as app and assumes the caller has
already authorized the save. Use a guarded authority for concurrent revocation.

For mixed stories set continuation(projected, tail) on Binding at creation.
Return a list of unchanged actions in original order (possibly empty). Like
plan/render, this is a deployment policy: bump the turn ref when changing it.

Enter the guard returned by run around the one native preview/commit. Before
returning an existing receipt, use `with replay_guard(binding, private,
save_id=save_id): ...` with the PRIVATE FRAME OF THE RECEIPT'S RESULT NODE.
Never replay by running settle, the plan, or an inference again.
"""

from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
import json
import re
from typing import Callable

from compiler import canonical
import narrative
from native_facts import NativeFacts
from runtime import Conflict, SemanticRequired
from runtime.persistent import PersistentRuntime
from runtime.programs import programs_cid


PREFIX = 'scope/program/'
CONTENT, META, EXEC, ARTIFACT = (PREFIX + key for key in ('content/', 'meta', 'exec', 'artifact'))
TURN_POLICY = 'native_turn_v1'
_SECRET = re.compile(r'(?i)\bbearer\s+\S+|\bsk-[\w-]{12,}|(?:api[_-]?key|authorization|password|access[_-]?token|'
                     r'story_(?:admin_|author_)?token|client_secret)[\\"\s]*[:=]')


@dataclass(frozen=True)
class Binding:
    app: str
    turn: object
    authorize: Callable[[str], bool] | None = None
    lock: object | None = None
    initial: dict | None = None
    programs: dict | None = None
    continuation: Callable[[dict, list], list] | None = None

    def require(self, save_id):
        if (type(self.app) is not str or not self.app.strip() or type(save_id) is not str or not save_id
                or self.authorize is not None and self.authorize(save_id) is not True):
            raise PermissionError('native application not authorized')

    def check(self, save_id):
        self.require(save_id)
        self.turn.check()
        pins = {TURN_POLICY: self.turn.key, 'app': self.app, 'save_id': save_id}
        if self.continuation is not None:
            if not callable(self.continuation):
                raise ValueError('expected a trusted continuation')
            pins['causal_prefix'] = True
        return pins

    def guard(self):
        return self.lock if self.lock is not None else nullcontext()


class MissingBinding(PermissionError):
    """An ordinary endpoint attempted to enter a formally bound program."""


def _binding(binding):
    if binding is None:
        raise MissingBinding('native turn binding required')
    return binding if isinstance(binding, Binding) else Binding(binding.ref, binding)


def _encode(value):
    return json.loads(canonical.canonical_bytes(value))


class _Frame:
    """One immutable native baseline. No DB, transaction, or publication API."""

    in_transaction = False

    @property
    def _db(self):
        # PersistentRuntime and Waves check this before any worker dispatch.
        return self

    def __init__(self, save_id, private, branch='main', expected=None):
        self.save_id, self.private, self.branch = save_id, private, branch
        self.position = dict(head=0, revision=0) if expected is None else expected.copy()
        if (self.position.keys() != {'head', 'revision'} or not branch
                or any(type(n) is not int or n < 0 for n in self.position.values())):
            raise Conflict('invalid native position')

    def create(self, branch, artifact, state, execution, meta):
        records = {META: _encode(meta), EXEC: _encode(execution), ARTIFACT: artifact}
        for scope in meta['scopes']:
            sid = scope['id']
            records[CONTENT + sid] = [scope['gen'], _encode(state[sid])]
        self.private.update(records)

    def load(self, branch, *, head=None):
        if branch != self.branch or head not in (None, self.position['head']):
            raise Conflict('foreign native frame')
        records = self.private
        meta = records[META]
        state = {}
        for scope in meta['scopes']:
            sid = scope['id']
            row = records.get(CONTENT + sid)
            if (type(row) is not list or len(row) != 2 or type(row[0]) is not int
                    or row[0] != scope['gen'] or type(row[1]) is not dict):
                raise PermissionError('invalid native scope generation')
            state[sid] = deepcopy(row[1])
        if sum(k.startswith(PREFIX) for k in records) != len(state) + 3:
            raise PermissionError('unexpected native scope records')
        return dict(**self.position, branch=branch, delivery_revision=self.position['revision'],
                    artifact=records[ARTIFACT], state=state, execution=deepcopy(records[EXEC]), meta=deepcopy(meta))


def initialize(binding, facts, private, save_id):
    """Start only. Install a verified program alongside the native opening facts."""
    if any(k.startswith(PREFIX) for k in private):
        raise PermissionError('cannot rebind a scope program')
    if binding is None:
        return
    app = _binding(binding)
    turn = app.turn
    with app.guard():
        pins = app.check(save_id)
        pins['story'] = facts['story_id']
        PersistentRuntime.create(turn.ir, turn.authority, _Frame(save_id, private), initial=app.initial,
                                 contracts=turn.contracts, programs=app.programs, meta=pins)
        if mixed(app):
            # Private nodes may precede the first projection. Explicitly pin
            # its empty access set; a missing receipt must still fail closed.
            private[META]['receipt'] = dict(writes=[], reads=[], windows=[])


def _check(app, frame, story):
    meta = frame.private.get(META)
    pins = app.check(frame.save_id)
    if (type(meta) is not dict or meta.get('bindings') != dict(pins, story=story)
            or meta['bindings'].get('causal_prefix') is not pins.get('causal_prefix')
            or frame.private.get(ARTIFACT) != app.turn.ir['artifact_digest']
            or meta.get('scopes') != app.turn.ir['meta_topology']['scopes']
            or meta.get('programs_cid') != programs_cid(app.programs or {})):
        raise PermissionError('foreign or unbound native program')


def _open(app, frame, story):
    _check(app, frame, story)
    turn = app.turn

    # Runtime invokes this at dispatch and again before reducing every reply.
    def authority():
        app.require(frame.save_id)
        return turn.authority()

    authority.guard = getattr(turn.authority, 'guard', None)
    return PersistentRuntime.open(turn.ir, authority, frame, frame.branch,
                                  contracts=turn.contracts, programs=app.programs)


def mixed(binding):
    return isinstance(binding, Binding) and callable(binding.continuation)


@contextmanager
def replay_guard(binding, private, *, save_id, cognition=False):
    """Reauthorize the result node, even for a retry after undo or reopen."""
    if binding is None and not any(k.startswith(PREFIX) for k in private):
        yield
        return
    app = _binding(binding)
    if cognition and not mixed(app):
        raise PermissionError('mixed story binding required')
    meta = private.get(META, {})
    access = meta.get('receipt')
    if type(access) is not dict or not (access.get('writes') or mixed(app) and 'writes' in access):
        raise PermissionError('missing native receipt authorization')
    frame = _Frame(save_id, private)
    windows = [dict(op='window', routes=ids) for ids in access['windows']]
    with app.guard():
        runtime = _open(app, frame, meta['bindings']['story'])
        with runtime._guard(windows):
            runtime._engine._authorize(access['writes'], [i for w in windows for i in w['routes']], write=True)
            runtime._engine._authorize(access['reads'])
            yield


def _intent(draft):
    if type(draft) is not dict or draft.keys() - {'input', 'minutes', 'actions'}:
        raise ValueError('expected a native action intent')
    intent = {'minutes': 0, **deepcopy(draft)}
    actions = intent.get('actions', [])
    text = json.dumps(intent, ensure_ascii=False, allow_nan=False)
    if (type(intent.get('input')) is not str or not intent['input'].strip()
            or type(intent['minutes']) is not int or intent['minutes'] < 0
            or type(actions) is not list or len(actions) > 32
            or len(text.encode()) > 128 * 1024 or _SECRET.search(text)):
        raise ValueError('invalid native action intent')
    return intent


def _render(turn, prepared, intent, facts):
    blocks = prepared.candidate_blocks
    if bool(blocks) != (turn.render is None):
        raise ValueError('ambiguous narrative source')
    text = '\n'.join(blocks) if blocks else turn.render(deepcopy(intent), deepcopy(facts))
    if (type(text) is not str or not text.strip() or len(text.encode()) > 128 * 1024 or _SECRET.search(text)
            or turn.validate(deepcopy(intent), deepcopy(facts), text) is not True):
        raise ValueError('unapproved narration')
    return text


def _prefix(draft, window, actor):
    from action_contract import Action

    # The scheduler has already split the intent. Never let fallback prose
    # or later actions into the plan, sampler, projector or renderer.
    intent = _intent({k: v for k, v in draft.items() if k != 'narration'})
    prefix = intent.get('actions')
    tail = window['tail']
    if not prefix or type(tail) is not list:
        raise ValueError('invalid cognitive prefix')
    actions = _intent(dict(intent, actions=prefix + tail))['actions']
    ids = set()
    for row in actions:
        action = Action.model_validate(row)
        if (action.id in ids or action.id.startswith('cognitive_reply_')
                or action.roles.get('actor') != 'character:' + actor):
            raise ValueError('unauthorized prefix or continuation action')
        ids.add(action.id)
    if prefix[-1]['id'] != window['through']:
        raise ValueError('action after cognitive boundary')
    return intent


def _decide(continuation, facts, tail):
    selected = continuation(facts, deepcopy(tail))
    if type(selected) is not list or len(selected) > len(tail):
        raise ValueError('expected a continuation subsequence')
    remaining = iter(tail)
    result = []
    for row in selected:
        key = canonical.canonical_bytes(row)
        for original in remaining:
            if canonical.canonical_bytes(original) == key:
                result.append(original)
                break
        else:
            raise ValueError('unauthorized continuation action')
    return result


def check_resume(window, command, draft, expected, before, branch, request_id):
    """A resolved conversation is not a general-purpose unbound play permit."""
    from observation import local_scene
    from runtime.subjective_patch import root

    if not window or window['status'] != 'resolved' or window['id'] != command.get('id'):
        raise PermissionError('no matching resolved prefix')
    revision = expected['revision'] - window['serial']
    if (command.get('revision') != revision
            or request_id != 'resume:' + canonical.digest([branch, window['id'], revision])):
        raise PermissionError('foreign prefix resume')

    # Only direct attempts can be verified without an extra domain binding.
    # Never infer a different actor, grant a new role or trust a reply id alone.
    replies = []
    feedback = {}
    for i, task in enumerate(window['tasks']):
        who = task['scope']
        for attempt in window['answers'][who]:
            room = local_scene(before['characters'][who])
            if root(who, task['gen']) in command['feedback']:
                from observation import sense_level
                if room and sense_level(before, who, 'speech') != 'blocked':
                    raise PermissionError('unexpected omitted reply')
                feedback[root(who, task['gen'])] = 'silent'
                continue
            replies.append(dict(id=f'cognitive_reply_{i}', type=attempt['operation'], params=attempt['arguments'],
                                roles=dict(actor='character:' + who, room='scene:' + room)))
    allowed = dict(input='[继续交互]', narration='交互继续。', minutes=0, actions=replies + window['tail'])
    if (canonical.canonical_bytes(draft) != canonical.canonical_bytes(allowed) or command['feedback'] != feedback
            or command['facets'].keys() - {action['id'] for action in replies}):
        raise PermissionError('unauthorized prefix resume')


def run(binding, before, private, draft, *, branch, expected, save_id, preview, settle, prefix=None):
    """Settle exactly once; the caller owns the native CAS and all durable writes."""
    if type(preview) is not bool:
        raise ValueError('explicit preview mode required')
    app = _binding(binding)
    turn = app.turn
    frame = _Frame(save_id, private, branch, expected)
    story = before['story_id']
    runtime = _open(app, frame, story)
    if prefix is None:
        intent = _intent(draft)
        narration = '请确认行动后正式执行。'
    else:
        if preview or not mixed(app) or prefix['op'] != 'suspend':
            raise PermissionError('mixed prefix requires a dedicated commit')
        intent = _prefix(draft, prefix, before['controlled_id'])
        # Native Turn requires nonblank text even before projection.
        narration = '等待回应。'
    recorder = NativeFacts(turn.sample, verify=True) if turn.sample is not None else None
    settled, extra, report = settle(dict(deepcopy(intent), narration=narration), recorder=recorder)
    result = settled._facts['turn']
    director = (report or {}).get('director', {})
    if ('building' in (report or {}) or result['narration'] != narration
            or result.get('evolution_report', {}).get('interrupted')
            or (report or {}).get('status') == 'interrupted' or director.get('requests') or director.get('discarded')
            or any(k.startswith(PREFIX) for k in extra)):
        raise ValueError('unsettled or conflicting native turn')
    evidence = recorder.rows if recorder is not None else result['outcomes']
    commands = _encode(turn.plan(before['controlled_id'], deepcopy(intent), deepcopy(evidence)))
    if recorder is not None and not preview:
        recorder.verify()
    revision = frame.position['revision']
    edits = dict(extra)
    try:
        prepared = runtime.prepare_turn(commands, expected_revision=revision,
                                        host=None if preview else turn.host, project=turn.project)
    except SemanticRequired:
        if not preview:
            raise
        # Admission only. No answers, projection or model-dependent preview.
        @contextmanager
        def publication():
            with runtime._guard(commands):
                runtime._engine._authorize({c['scope'] for c in commands},
                                           [i for c in commands for i in c.get('routes', [])], write=True)
                yield
        checked = publication()
    else:
        try:
            _check(app, frame, story)
            facts = prepared.project()
            result['narration'] = _render(turn, prepared, intent, facts)
            narrative.validate(settled._facts)
            if prefix is not None:
                prefix['tail'] = _decide(app.continuation, facts, prefix['tail'])
            snapshot, writes, reads, checked = prepared.stage(frame, branch, revision)
        finally:
            prepared.discard()
        meta = snapshot['meta'].copy()
        meta['receipt'] = dict(writes=sorted(writes), reads=sorted(reads),
                               windows=[c['routes'] for c in commands if c['op'] == 'window'])
        edits[META] = _encode(meta)
        edits[EXEC] = _encode(snapshot['execution'])
        for sid in writes:
            key = CONTENT + sid
            edits[key] = [private[key][0], _encode(snapshot['state'][sid])]

    def program_roots():
        return {k: canonical.digest(v) for k, v in edits.items() if k.startswith(PREFIX)}

    sealed = program_roots() if runtime._engine._protected else None
    consumed = False

    @contextmanager
    def guard():
        nonlocal consumed
        with app.guard():
            if consumed or expected != frame.position:
                raise Conflict('consumed or stale native turn')
            consumed = True
            with checked:
                _check(app, frame, story)
                if sealed is not None and program_roots() != sealed:
                    raise Conflict('protected native edits changed')
                if recorder is not None and not preview:
                    recorder.verify()
                yield

    return settled, edits, report, guard
