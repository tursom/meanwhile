"""Stage a single native story turn. The host owns version checks and publication."""

from bisect import bisect_left

from action_projection import project_causal
from building_protocol import Review
from contracts import for_registry
from director import refresh_watched
from domains import evolution_view
from overlay import Overlay, canonical_freeze
from simulation import SimulationPipeline
from worldgraph import WorldGraph


class PreviewOnly(Exception):
    """A read-only exchange, with no candidate graph or changeset to publish."""

    def __init__(self, report):
        super().__init__('Preview only')
        self.report = report


def initialize(facts):
    projections = facts['rewrites']['projections']
    return {'$simulation': True} if any(p.get('causal') for p in projections.values()) else {}


class _Records:
    """Read-only base of an Overlay. Only private indexes are prefix-scanned."""

    def __init__(self, facts, private):
        self.facts = facts
        self.private = private
        self.keys = sorted(private)

    def get(self, key):
        # Scene ancestry and the old watch value live in the logical graph,
        # not in the exported private keyspace.
        if key.startswith('scenes/'):
            value = self.facts['scenes'].get(key.removeprefix('scenes/'))
        elif key.startswith('graph/nodes/'):
            value = self.facts['graph']['nodes'].get(key.removeprefix('graph/nodes/'))
        else:
            value = self.private.get(key)
        return canonical_freeze(value)

    def scan_prefix(self, prefix):
        for i in range(bisect_left(self.keys, prefix), len(self.keys)):
            key = self.keys[i]
            if not key.startswith(prefix):
                break
            yield key, self.get(key)


def cognitive_prefix(draft, through, *, trigger):
    """Trusted action boundary. Never render the complete draft at the prefix."""
    if set(draft) - {'actions', 'minutes', 'input', 'narration'} or type(draft.get('actions')) is not list:
        raise ValueError('cognitive windows require an explicit action sequence')
    actions = draft['actions']
    if not actions or any(type(a) is not dict or type(a.get('id')) is not str for a in actions):
        raise ValueError('missing cognitive action boundary')
    ids = [a['id'] for a in actions]
    if through not in ids or len(set(ids)) != len(ids):
        raise ValueError('ambiguous cognitive action boundary')
    stop = ids.index(through) + 1
    if actions[stop - 1].get('type') != trigger or any(i.startswith('cognitive_reply_') for i in ids):
        raise ValueError('invalid conversation boundary or reserved response id')
    return (dict(input='[交互]', narration='等待回应。', minutes=draft.get('minutes', 0), actions=actions[:stop]),
            actions[stop:])


def settle(before, private, draft, *, head, next_id, version, preview, recorder=None):
    """Return a settled graph, additional private edits and the exchange report."""
    if not isinstance(version, str) or not version or not isinstance(draft, dict):
        raise ValueError('需要当前分支版本和回合对象')
    if type(head) is not int or type(next_id) is not int or not 0 <= head < next_id:
        raise ValueError('节点编号无效')
    graph = WorldGraph(before)
    before = graph._facts
    review = Review.prepare(before, draft, version)
    if review:
        draft = review.draft

    # A two-field director probe has no publishable narration, even if no
    # candidate wakes. Never fill in a missing narration on the commit path.
    probe = preview and draft.keys() == {'input', 'minutes'}
    if probe:
        draft = {**draft, 'narration': '[导演预演]'}
    store = None
    report = {}
    if probe or private.get('$simulation') or 'simulation' in draft or initialize(before):
        request = for_registry(before['definitions']).turn.model_validate(draft)
        store, draft, report = SimulationPipeline.plan_overlay(
            Overlay(_Records(before, private)), before, before['world']['elapsed_minutes'],
            request, draft, next_id, dry_run=preview, agent_version=version)
        if probe:
            raise PreviewOnly(report)

    settled = graph.commit(draft, recorder=recorder)
    after = settled._facts
    edits = {}
    if store is not None:
        if after['rewrites']['projections']:
            project_causal(store, after, next_id)
        nodes = {'/'.join(path): after['graph']['nodes'].get(path[2])
                 for path in settled.dirty if path[:2] == ('graph', 'nodes')}
        refresh_watched(store, nodes, after['world']['elapsed_minutes'])
        edits = store.edits()
        edits['$simulation'] = True

    if review:
        assessment = review.evaluate(before, after, report, commit=not preview)
        report.update(building=assessment, valid=not assessment['requests'])
        if assessment['requests']:
            raise PreviewOnly(report)

    local = evolution_view.view(after, after['controlled_id'])
    if local:
        receipt = evolution_view.report(after, local)
        if local['space'] != 'native' or receipt.get('switch'):
            # The planner's times describe the native clock, not this facet.
            report = {k: report[k] for k in ('building', 'valid') if k in report}
        report['evolution'] = local
        if receipt:
            report['evolution_report'] = receipt
    return settled, edits, report
