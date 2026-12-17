"""Opt-in v2 local cognition on unbound Native stories. No player-facing write API."""

from copy import deepcopy
import re
from uuid import uuid4

from compiler import canonical
from domains import retained
from . import game, tasks
from .phenomenal import (CausalFreezeCapture, LocalItem, ProjectionRequest,
                         SubjectSnapshot)


KINDS = ('subjective.Thought', 'subjective.Intention', 'subjective.Entity')
RELATIONS = ('attributed_to', 'motivated_by', 'explains', 'recalled_as', 'reinterpreted_by', 'concerns')
SECTIONS = dict(zip(KINDS, ('associative_context', 'pending_items', 'self_identity')))


def check(ok):
    if not ok:
        raise tasks.BadProposal('invalid subjective patch')


def fields(row, required, optional=()):
    check(type(row) is dict and set(required) <= row.keys() <= set(required).union(optional))


def text(value, limit=2048):
    check(canonical.frame_text_fits(value, limit) and value.strip())
    return value


def content(row):
    cues = row.get('cues', [])
    check(type(cues) is list and len(cues) <= 16)
    return dict(content=text(row['content']), cues=sorted({text(c, 128) for c in cues}))


def root(scope, generation):
    check(type(scope) is str and scope and '/' not in scope and type(generation) is int and generation > 0)
    return f'@subjective/{scope}/{generation}/'


def audit_key(scope, gen):
    return f'@engine/audit/{scope}/{gen}'


def vector(encode, value):
    result = encode(value)
    check(type(result) is list and 0 < len(result) <= 1024 and
          all(type(x) is int and abs(x) <= 32767 for x in result))
    return result


def _after(before):
    # An internal node, not another world turn. Never echo the proposal in history.
    import state
    return state.normalize(dict(before, step=before['step'] + 1,
                                turn=dict(input='[主体认知]', narration='局部状态更新。', minutes=0,
                                          payments=[], changes={})))


class SubjectivePatchApplier:
    """One trusted dispatcher. grant(scope, generation) returns a revocable epoch or None."""

    def __init__(self, db, *, grant, encode, deliveries=None, activity_domain=None, communication=None):
        if communication is None:
            from domains import communication
        self.communication = communication
        self.activity_domain = activity_domain
        self.db, self.grant, self.encode = db, grant, encode
        self.capture = CausalFreezeCapture(deliveries or tasks.Deliveries())
        self.sessions = {}

    def _prune(self):
        for token, (branch, pos, _, _, _, _) in list(self.sessions.items()):
            try:
                self.capture.deliveries.accept(token, branch, pos['revision'], 'isolated')
            except PermissionError:
                self.sessions.pop(token, None)

    def _epoch(self, scope, generation):
        epoch = self.grant(scope, generation)
        if type(epoch) is not str or not epoch:
            raise PermissionError('inactive subjective grant')
        return epoch

    def _view(self, branch, scope):
        import timeline
        info = self.db.info()
        pos = info['branches'][branch]
        view = timeline.local_reader(self.db, pos['head'])
        check(view.get(game.MANIFEST) in retained.FORMATS and view.get('characters/' + scope) is not None)
        gen = view.hot['generations']['character:' + scope]
        return info['save_id'], pos, view, gen, self._epoch(scope, gen)

    def enable(self, branch, scope):
        """Explicit opt-in; do not retroactively turn the historical archive into input."""
        check(not self.db.in_transaction)
        _, pos, view, gen, epoch = self._view(branch, scope)
        base = root(scope, gen)

        def apply(before, private):
            check(base + 'graph' not in private and audit_key(scope, gen) not in private)
            end = private.get(game._root(view.hot, scope) + 'observations/next', 0)
            private[base + 'graph'] = dict(cognition_policy=retained.SCOPED, watermark=end, next=0,
                                           nodes={}, edges=[], wake_triggers=[], index=dict(cues={}, vectors={}))
            private[audit_key(scope, gen)] = {}
            check(self._epoch(scope, gen) == epoch)
            return _after(before), private, {}
        return self.db._manage('subjective.patch', dict(scope=scope, generation=gen, enable=True),
                               branch=branch, expected=pos, request_id=uuid4().hex, preview=False, apply=apply)['result']

    def open(self, branch, scope, *, retry=False, pending=()):
        save, pos, view, gen, epoch = self._view(branch, scope)
        if (view.get(tasks.COGNITION) or {}).get('window'):
            raise tasks.Blocked('use the frozen cognitive window')
        frozen, graph = self.freeze(view, scope, gen, pending=pending)
        req = frozen.request
        issued = self.capture.dispatch(frozen, branch=branch, revision=pos['revision'], retry=retry)
        self._prune()
        if issued is None:
            return None
        envelope, sandbox = issued

        def guard():
            info = self.db.info()
            if (info['save_id'] != save or info['branches'].get(branch) != pos or
                    self._epoch(scope, gen) != epoch):
                raise PermissionError('stale subjective lease')

        self.bind_reader(sandbox, guard, frozen, graph)
        self.sessions[sandbox.registry.token] = branch, pos, req, epoch, guard, sandbox
        return envelope, sandbox

    def freeze(self, view, scope, gen, *, pending=(), at=None):
        graph = view.get(root(scope, gen) + 'graph')
        check(retained.cognition_policy(graph) == retained.SCOPED)
        graph['_visibility'] = view.get(f'@engine/visibility/{scope}/{gen}')
        local = game._root(view.hot, scope)
        end = view.get(local + 'observations/next') or 0
        if at is None:
            at = max([view.now] + [a['committed_until'] for a in view.activities().values()
                                  if a['actor'] == scope and a['gen'] == gen])
        req = ProjectionRequest(view.root, scope, gen, at, end, graph['watermark'])
        marks = tuple((view.get(local + 'recognition/visual/1') or {}).items())
        items = []
        schedule = view.get(tasks.COGNITION) or {}
        feedback = schedule.get('feedback', {}).get(root(scope, gen))
        pending_feedback = feedback and feedback['node'] != graph.get('feedback_seen')
        if pending_feedback:
            items.append(LocalItem('current_state', self.communication.FEEDBACK[feedback['code']], feedback['minute'], 0, 0,
                                   feedback=feedback['node']))
        for key, node in graph['nodes'].items():
            if visible(graph, key):
                proxies = {int(n[1:]) for n in neighbors(graph, key) if n.startswith('o')}
                about = next(iter(proxies)) if len(proxies) == 1 else None
                items.append(LocalItem(SECTIONS[node['kind']], node['content'], node['minute'], 0,
                                       node['seq'], about, node=key, affordance=node.get('affordance')))
        from .activities import CATALOG, bound, signal_view
        book = view.get(CATALOG)
        if book is not None:
            book['entities'] = view.activities()
        else:
            book = schedule.get('activity', {})
        if book:
            bound(self.activity_domain, book)
        signals = tuple((i, signal_view(book, row)) for i, row in enumerate(book.get('signals', {}).get(root(scope, gen), []), 1)
                        if i > graph.get('signal_seen', 0) and row['minute'] <= req.minute)
        for a in book.get('entities', {}).values():
            if a['actor'] == scope and a['gen'] == gen and a['status'] in ('active', 'paused'):
                items.append(LocalItem('current_state', self.activity_domain.describe(graph['activity_plan'], a['status']),
                                       a['started_at'], 0, 0))
        snapshot = SubjectSnapshot(view.root, scope, gen, marks, tuple(items), retained.SCOPED, signals)
        check(req.watermark <= end)
        facets = tuple(self.communication.facets(view, local, req, marks))
        frozen = self.capture.capture(req, snapshot, facets, pending=pending)
        # Never advance past evidence omitted by the input budget.
        delivered = [i for _, (kind, i) in frozen.bindings if kind == 'perception']
        check(delivered == [f.local_seq for f in facets])
        check([i for _, (kind, i) in frozen.bindings if kind == 'signal'] == [i for i, _ in signals])
        if pending_feedback:
            check(('feedback', feedback['node']) in dict(frozen.bindings).values())
        return frozen, graph

    def bind_reader(self, sandbox, guard, frozen, graph):
        req = frozen.request
        def reader(query, registry):
            guard()
            result = _lookup(graph, req.scope, req.generation, query, registry, self.encode, req)
            guard()
            return result

        sandbox.scoped_reader = reader

    def prepare_patch(self, node, req, proposal, sandbox):
        base = root(req.scope, req.generation)
        check(self.db._call('read', node=node, section='record')['root'] == req.snapshot_root)
        audit_path = audit_key(req.scope, req.generation)
        records = self.db._call('private_batch', node=node, keys=[base + 'graph', audit_path, base + 'audit'])
        graph = records[base + 'graph']
        check(retained.cognition_policy(graph) == retained.SCOPED and graph['watermark'] == req.watermark)
        with sandbox._lock:
            bindings = sandbox.registry.bindings.copy()
        validator = SubjectivePatchValidator(self.communication.AFFORDANCES)
        graph, audit = validator.apply(graph, records.get(audit_path, records.get(base + 'audit')), proposal, bindings, req)
        for kind, position in bindings.values():
            if kind == 'feedback':
                graph['feedback_seen'] = position
            if kind == 'signal':
                graph['signal_seen'] = max(graph.get('signal_seen', 0), position)
        index(graph, req.scope, req.generation, self.encode)
        canonical.canonical_bytes(graph)
        return graph, audit

    def submit(self, branch, lease_id, patch):
        check(not self.db.in_transaction and type(lease_id) is str and bool(lease_id))
        proposal = canonical.loads(canonical.canonical_bytes(patch))
        digest = canonical.digest(proposal)
        request_id = 'subjective:' + canonical.digest(lease_id)
        receipt = self.db.receipt(request_id)
        if receipt is not None:
            check(receipt['branch'] == branch and receipt['digest'] == digest)
            epoch = self._epoch(receipt['scope'], receipt['generation'])
            check(canonical.digest(epoch) == receipt['epoch'])
            check(self.db.info()['branches'][branch] == dict(head=receipt['node'], revision=receipt['revision']))
            return receipt
        context = self.sessions.get(lease_id)
        if context is None:
            raise PermissionError('unknown subjective lease')
        issued_branch, pos, req, epoch, guard, sandbox = context
        check(branch == issued_branch)
        guard()
        base = root(req.scope, req.generation)
        stamp = dict(scope=req.scope, generation=req.generation, epoch=canonical.digest(epoch), digest=digest)
        from .activities import execution_record
        schedule = execution_record(self.db, pos['head'])
        watch = (schedule or {}).get('ready', {}).get(base, {})
        if watch.get('minute', req.minute + 1) <= req.minute or watch.get('baseline', req.causal_seq) < req.causal_seq:
            stamp['consume_ready'] = True

        # Compute only against the pinned, immutable parent. Don't hold the
        # dispatcher lock or a database write transaction during encoding.
        deliveries = self.capture.deliveries
        deliveries.accept(lease_id, branch, pos['revision'], 'isolated')
        check(type(proposal) is dict)
        adjustment = proposal.pop('activity_adjustment', None)
        graph, audit = self.prepare_patch(pos['head'], req, proposal, sandbox)
        if adjustment is not None:
            from .activities import adjust
            check(schedule and schedule.get('activity'))
            updates = adjust(self.activity_domain, schedule['activity'], self.db.read(pos['head']),
                             req.scope, req.minute, adjustment)
            graph['activity_plan'].update(updates)
            stamp['adjust'] = schedule['activity']

        def apply(before, private):
            check(before['generations']['character:' + req.scope] == req.generation)
            private[base + 'graph'], private[audit_key(req.scope, req.generation)] = graph, audit
            if stamp.get('consume_ready'):
                del private[tasks.COGNITION]['ready'][base]
            if adjustment is not None:
                private[tasks.COGNITION]['activity'] = schedule['activity']
            guard()
            return _after(before), private, stamp

        with sandbox._lock, deliveries.consuming(lease_id, branch, pos['revision'], 'isolated'):
            result = self.db._manage('subjective.patch', stamp, branch=branch, expected=pos,
                                     request_id=request_id, preview=False, apply=apply)['result']
        self.sessions.pop(lease_id, None)
        return result


def index(graph, scope, generation, encode):
    # Materialize only the new snapshot's allowed postings. The old root stays immutable.
    cues, vectors = {}, {}
    for key, node in graph['nodes'].items():
        if not retained.permits(graph['cognition_policy'], node['tier']):
            continue
        binding = [scope, generation, key, node['version'], node['tier']]
        for cue in node['cues']:
            cues.setdefault(cue, []).append(binding)
        vectors[key] = dict(binding=binding, values=vector(encode, node['content']))
    graph['index'] = dict(cues=cues, vectors=vectors)


def visible(graph, key, *, direct=False):
    node = graph['nodes'].get(key)
    gate = graph.get('_visibility')
    if node and gate is not None:
        seq = node['seq']
        if (seq >= len(gate['versions']) or gate['versions'][seq] != node['version']
                or gate['tiers'][seq] != node['tier'] or (node['tier'] == 'vivid' and
                not (gate['vivid'][seq // 32] & (1 << (seq % 32))))):
            return False
    return node is not None and retained.permits(graph['cognition_policy'], node['tier'], direct=direct)


def neighbors(graph, key):
    for source, _, target in graph['edges']:
        if key == source:
            yield target
        elif key == target:
            yield source


def target(value, bindings):
    if type(value) is dict:
        fields(value, ['handle'])
        value = value['handle']
    check(type(value) is str and value in bindings)
    return bindings[value]


class SubjectivePatchValidator:
    """Reduce on detached data. Only the host creates source and version bindings."""

    def __init__(self, affordances=()):
        self.affordances = affordances

    def apply(self, graph, audit, patch, bindings, request):
        fields(patch, ['operations'], ['wake_triggers'])
        ops = patch['operations']
        fields(ops, [], ['create', 'connect', 'revise', 'fade'])
        wakes = patch.get('wake_triggers', [])
        groups = [*ops.values(), wakes]
        check(all(type(g) is list for g in groups) and sum(map(len, groups)) <= 64)
        graph, audit = deepcopy(graph), deepcopy(audit)
        nodes, temp = graph['nodes'], {}

        def resolve(value):
            if type(value) is str and value.startswith('$'):
                check(value in temp)
                return temp[value]
            kind, key = target(value, bindings)
            if kind == 'object':
                return f'o{key}'
            check(kind == 'node' and visible(graph, key))
            return key

        for row in ops.get('create', []):
            fields(row, ['ref', 'kind', 'content'], ['cues', 'grounded_in_perception', 'affordance'])
            alias = text(row['ref'], 65)
            check(re.fullmatch(r'\$[a-zA-Z][a-zA-Z_0-9]*', alias) and alias not in temp and row['kind'] in KINDS)
            seq = graph['next']
            key = temp[alias] = f'n{seq}'
            graph['next'] += 1
            nodes[key] = dict(kind=row['kind'], seq=seq, minute=request.minute, tier='vivid', version=1,
                              **content(row))
            if 'affordance' in row:
                check(row['kind'] == 'subjective.Entity' and row['affordance'] in self.affordances)
                nodes[key]['affordance'] = row['affordance']
            if 'grounded_in_perception' in row:
                kind, position = target(row['grounded_in_perception'], bindings)
                check(kind == 'perception' and request.watermark < position <= request.causal_seq)
                audit[key] = dict(grounded_in=dict(snapshot=request.snapshot_root, observation=position - 1))

        touched = set()
        for op in ('revise', 'fade'):
            for row in ops.get(op, []):
                if op == 'revise':
                    fields(row, ['target', 'content'], ['cues'])
                else:
                    fields(row, ['target', 'target_tier'])
                kind, key = target(row['target'], bindings)
                check(kind == 'node' and visible(graph, key, direct=True) and key not in touched)
                touched.add(key)
                node = nodes[key]
                node['version'] += 1
                node['minute'] = request.minute
                if op == 'revise':
                    check(node['tier'] == 'vivid')
                    node.update(content(row))
                else:
                    tier = row['target_tier']
                    check(tier in ('gist', 'faded') and (node['tier'] == 'vivid' or tier == 'faded'))
                    node.update(tier=tier, cues=[], content='曾有过相关印象。' if tier == 'gist' else '')
                    node.pop('affordance', None)
                    graph['wake_triggers'] = [t for t in graph['wake_triggers'] if t['target'] != key]

        for row in ops.get('connect', []):
            fields(row, ['from', 'relation', 'to'])
            check(row['relation'] in RELATIONS)
            edge = [resolve(row['from']), row['relation'], resolve(row['to'])]
            check(edge[0] != edge[2] and edge not in graph['edges'])
            graph['edges'].append(edge)
        for row in wakes:
            fields(row, ['when', 'target'])
            check(row['when'] == 'perception_related')
            wake = dict(when=row['when'], target=resolve(row['target']))
            if wake not in graph['wake_triggers']:
                graph['wake_triggers'].append(wake)
        check(len(nodes) <= 256 and len(graph['edges']) <= 1024 and len(graph['wake_triggers']) <= 64)
        graph['watermark'] = request.causal_seq
        return graph, audit


def _lookup(graph, scope, generation, query, registry, encode, req):
    direct = False
    ranked = []
    if type(query) is dict and len(query) == 1:
        kind, value = next(iter(query.items()))
        if kind == 'handle' and type(value) is str:
            bound, key = registry.bindings.get(value, (None, None))
            if bound == 'object' or (bound == 'node' and visible(graph, key)):
                direct = True
                ranked = [(0, n) for n in set(neighbors(graph, f'o{key}' if bound == 'object' else key))]
        elif kind in ('cue', 'semantic') and canonical.frame_text_fits(value, 128):
            idx = graph['index']
            def valid(binding):
                key = binding[2]
                return visible(graph, key) and binding == [scope, generation, key, graph['nodes'][key]['version'], 'vivid']
            if kind == 'cue':
                ranked = [(0, b[2]) for b in idx['cues'].get(value, ()) if valid(b)]
            else:
                needle = vector(encode, value)
                for doc in idx['vectors'].values():
                    if valid(doc['binding']):
                        score = sum(x * y for x, y in zip(needle, doc['values'], strict=True))
                        if score > 0:
                            ranked.append((-score, doc['binding'][2]))
    result = dict(rows=[], complete=True)
    for _, key in sorted(ranked):
        if not visible(graph, key, direct=direct):
            continue
        node = graph['nodes'][key]
        row = dict(text=node['content'], fidelity=node['tier'], ref={'handle': 'x' * 16})
        if (len(result['rows']) >= req.max_items or
                len(canonical.canonical_bytes(dict(rows=[*result['rows'], row], complete=False))) > req.max_bytes):
            result['complete'] = False
            break
        row['ref'] = registry.reference(('node', key))
        result['rows'].append(row)
    return result
