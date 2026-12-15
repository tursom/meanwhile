"""Internal, non-executable views for ordinary draft editing. No model or store access."""

from dataclasses import dataclass, field
import hashlib
import json

from action_contract import Action
import scenes
from type_system.values import resolve_value


class DedicatedProtocol(ValueError):
    pass


class InconsistentTrial(ValueError):
    pass


def _digest(value):
    # Python equality would also accept e.g. True in place of 1.
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).digest()


@dataclass(frozen=True)
class DraftView:
    context: dict
    guidance: dict
    editable: frozenset[str]
    plan_fields: frozenset[str]
    action_catalog: dict
    scoped: bool = False
    clock_probe: bool = False

    def project(self, stage):
        return dict(context=self.context, guidance=self.guidance[stage], editable=sorted(self.editable),
                    plan_fields=sorted(self.plan_fields), action_catalog=self.action_catalog)


def _draft(reader, args, context, active, catalog, allowed, prerequisites, **flags):
    fields = frozenset(reader.rules.turn.model_fields) & args.allowed & allowed
    if args.draft.keys() - fields:
        raise ValueError('当前回合不接受这些字段')
    editable = fields - {'input'}
    if args.mode == 'partial':
        if args.field not in editable:
            raise ValueError('当前回合不接受该编辑')
        editable = frozenset({args.field})
    elif args.mode == 'check':
        editable = frozenset()
    else:
        editable = editable - (args.draft.keys() & {'minutes', 'advance', 'actions'})
    return DraftView(context, active, editable, editable & prerequisites, catalog, **flags)


def native_draft(state, reader, args, facts, active):
    catalog = {}
    compute = False
    for name, spec in state['rewrites']['transforms'].items():
        params = spec.get('params', {})
        constraints = {}
        for key, kind in params.items():
            value = resolve_value(state['definitions'], kind)
            constraints[key] = {k: value[k] for k in ('type', 'min', 'max', 'places', 'values', 'target') if k in value}
        edges = [clause['edge'] for clause in spec.get('require', ())]
        requires = [{k: edge[k] for k in ('type', 'source', 'target')} for edge in edges]
        catalog[name] = dict(roles=spec['roles'], params=params, constraints=constraints, requires=requires)
        compute |= bool(spec.get('compute'))
    probe = bool(reader.hot.get('$simulation') or state.get('evolution') or 'simulation' in args.draft)
    needed = {'minutes'} if probe or compute or args.draft.get('actions') else set()
    if compute:
        needed.add('actions')
    allowed = args.allowed - {'advance'}
    if 'spatial' not in reader.rules.modules:
        allowed -= {'routes', 'schedule'}
    return _draft(reader, args, facts, active, catalog, allowed, needed, clock_probe=probe)


def facet_draft(state, reader, args, facet):
    if not facet:
        raise ValueError('无活动形态')
    runtime = state['evolution']
    catalog = {}
    for name in facet['actions']:
        spec = runtime['actions'].get(name, {})
        job = runtime.get('jobs', {}).get('actions', {}).get(name, {})
        params = {}
        if spec.get('move'):
            params['to'] = list(facet['exits'])
        if job.get('op') in ('pause', 'resume', 'cancel'):
            params['job'] = 'id'
        catalog[name] = dict(roles={'actor': 'node:' + facet['facet']}, params=params,
                             duration=spec.get('duration', 0), event_only=bool(spec.get('switch')))
    needed = {'advance'}
    if facet['pending'] or 'advance' not in args.draft:
        needed.add('actions')
    context = dict(controlled_id=state['controlled_id'], evolution=facet,
                   tick_clock=facet['clock'] if facet['space'] != 'native' and not facet['pending'] else None)
    return _draft(reader, args, context, dict(plan=[], narrate=[], review=[]), catalog,
                  {'input', 'narration', 'advance', 'actions'}, needed, scoped=True)


@dataclass(frozen=True)
class TrialView:
    status: str
    fixed: dict
    facts: list
    draft_questions: list
    interruption: str | None
    # Never serialize this object. Only project() is a model-facing representation.
    boundary: bytes = field(repr=False)
    evidence: bytes | None = field(default=None, repr=False)
    applied: int = 0
    poses: frozenset[tuple[str, bytes]] = field(default_factory=frozenset, repr=False)

    def project(self):
        result = dict(status=self.status, fixed=self.fixed, facts=self.facts, draft_questions=self.draft_questions)
        if self.interruption:
            result['interruption'] = self.interruption
        return result

    def verify(self, final):
        if (final.status != 'ready' or self.boundary != final.boundary or not self.poses <= final.poses or
                self.evidence is not None and self.evidence != final.evidence):
            raise InconsistentTrial


def _trial(draft, report, facts, *, evidence=None, applied=0, poses=frozenset()):
    director = report.get('director', {})
    questions = director.get('requests', [])
    status = 'incomplete' if questions else 'ready'
    if director.get('discarded') or director.get('deferred'):
        status = 'invalid'
    fixed = {k: draft[k] for k in ('minutes', 'advance') if k in draft}
    reason = report.get('reason') if report.get('status') == 'interrupted' else None
    # The time probe uses simulation; a native clock without a director reports via evolution.
    settlement = report.get('status')
    boundary = _digest([fixed, 'dry_run_ok' if settlement == 'settled' else settlement,
                        report.get('target_time', report.get('requested_until')),
                        report.get('actual_end_time', report.get('actual_until')), report.get('executed', []), reason])
    return TrialView(status, fixed, facts if status == 'ready' else [], questions, reason, boundary, evidence, applied, poses)


def clock_trial(draft, report):
    return _trial(draft, report, [])


def _action_facts(state, actions, outcomes):
    # These two reserved ID spaces cannot be supplied in an Action request.
    rows = [o for o in outcomes if not o['id'].startswith(('@timer/', '@payment/'))]
    if len(rows) != len(actions) or len({a['id'] for a in actions}) != len(actions):
        raise InconsistentTrial
    facts = []
    for action, row in zip(actions, rows, strict=True):
        name = action['type']
        spec = state['rewrites']['transforms'].get(name)
        receipt = spec['record']['type'] if spec else {'economy.Pay': 'economy.Paid'}.get(name, name)
        if (row['type'] != receipt or row['id'] != action['id'] or row['roles'] != action['roles'] or
                _digest(row['params']) != _digest(action['params'])):
            raise InconsistentTrial
        # Named compute scalars depend only on the submitted parameters. Graph captures,
        # generation numbers and write effects have no such disclosure contract.
        names = [s['name'] for s in (spec or {}).get('compute', ()) if 'name' in s]
        if names:
            if any(not isinstance(row['captured'].get(k), str) for k in names):
                raise InconsistentTrial
            facts.append(dict(audience='narrator', id=action['id'], action=name,
                              computed={k: row['captured'][k] for k in names}))
    return facts


def _scene_evidence(before, now, edits):
    # Room views combine presence and pose text. Only explicit pose edits may be
    # added after a probe; keep membership, automatic changes and all other fields.
    if 'people' not in now or not edits:
        return now

    def room(old, new):
        people = dict(new['people'])
        for key, pose in people.items():
            if key in old.get('people', {}) and edits.get(key, {}).get('pose') == pose:
                people[key] = old['people'][key]
        return {**new, 'people': people}

    local = room(before, now)
    local['sources'] = {key: room(before['sources'].get(key, {}), feed) for key, feed in now['sources'].items()}
    return local


def turn_trial(state, draft, after, report):
    if not report.get('valid') or 'building' in report:
        raise InconsistentTrial
    turn = after['turn']
    scoped = 'advance' in draft
    evolution = report.get('evolution_report', {})
    simulation = evolution if scoped else report.get('simulation') or evolution
    interrupted = simulation.get('status') == 'interrupted'
    attempted = [Action.model_validate(a).model_dump() for a in draft.get('actions', [])]
    applied = [Action.model_validate(a).model_dump() for a in turn.get('actions', [])]
    expected = attempted
    if interrupted:
        expected = attempted[:len(applied)] if scoped else []
    if _digest(expected) != _digest(applied):
        raise InconsistentTrial
    facts = []
    if not scoped:
        facts = _action_facts(state, applied, report['outcomes'])
    who = state['controlled_id']
    observation = None
    poses = frozenset()
    if scoped:
        facts.append({'observer': who, 'observable': {'switch': True} if evolution.get('switch') else report['evolution']})
        observation = facts
    elif applied:
        before, now = scenes.view(state, who), scenes.view(after, who)
        edits = draft.get('changes', {}).get('characters', {})
        poses = frozenset((key, _digest(fields['pose'])) for key, fields in edits.items() if 'pose' in fields)
        observation = _scene_evidence(before, now, edits)
        changed = {k: v for k, v in now.items() if before.get(k) != v}
        if changed:
            facts.append({'observer': who, 'observable': changed})
    evidence = _digest([applied, report['outcomes'], observation, report.get('evolution_report'),
                        report.get('rule_effects'), report.get('resource_events'), simulation.get('director')])
    return _trial(draft, simulation, facts, evidence=evidence, applied=len(applied), poses=poses)
