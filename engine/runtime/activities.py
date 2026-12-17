"""Version-pinned activity rules; the host owns time, emissions and leases."""

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Protocol
from uuid import uuid4

from compiler import canonical
from simulation import SimulationPipeline
from observation import local_scene, sense_level
from worldgraph import WorldGraph
from . import coordination as coord, tasks
from .subjective_patch import check, fields, root, target, visible

CATALOG = '@engine/activity/catalog'


def execution_record(db, node):
    records = db._call('private_batch', node=node, keys=[tasks.COGNITION, CATALOG])
    record = records.get(tasks.COGNITION)
    if CATALOG in records:
        book = records[CATALOG]
        book['entities'] = db.read(node, 'graph').get('activities', {})
        record['activity'] = book
    return record


class ActivityDomainSpec(Protocol):
    def configure(self, state, **options) -> tuple[dict, list, dict]: ...
    def schema(self, config) -> dict: ...
    def validate(self, args) -> None: ...
    def plan(self, frame, who, args) -> dict | None: ...
    def adjust(self, frame, activity, change) -> dict: ...
    def external(self, frame, event) -> None: ...
    def checkpoint(self, frame, activity, stage) -> None: ...
    def describe(self, plan, status) -> str: ...


class ActivityDomains:
    """Compose disjoint, versioned activity packages on one world graph."""
    def __init__(self, **packages):
        self.packages = packages
        self.routes = {}

    def configure(self, state, **options):
        check(options.keys() == self.packages.keys())
        configs, events, resources = {}, [], {}
        for name, domain in self.packages.items():
            configs[name], queue, values = domain.configure(state, **options[name])
            check(resources.keys().isdisjoint(values))
            resources.update(values)
            events.extend(dict(event, package=name) for event in queue)
        return configs, events, resources

    def schema(self, config):
        claims, signals, routes, ids = {}, {}, {}, {}
        check(config.keys() == self.packages.keys())
        for name, domain in self.packages.items():
            spec = domain.schema(config[name])
            ids[name] = spec['id']
            check(claims.keys().isdisjoint(spec['claims']))
            claims.update(spec['claims'])
            routes.update(dict.fromkeys(spec['claims'], name))
            for code, schema in spec['signals'].items():
                check(signals.setdefault(code, schema) == schema)
        self.routes = routes
        return dict(id=canonical.digest(ids), claims=claims, signals=signals)

    def select(self, row, frame=None):
        key = self.routes.get(row.get('kind'))
        check(key is not None)
        if frame is not None:
            frame.package = key
        return self.packages[key]

    def validate(self, args):
        self.select(args).validate(args)

    def describe(self, plan, status):
        return self.select(plan).describe(plan, status)

    def plan(self, frame, who, args):
        return self.select(args, frame).plan(frame, who, args)

    def adjust(self, frame, activity, change):
        return self.select(activity, frame).adjust(frame, activity, change)

    def external(self, frame, event):
        frame.package = event.pop('package')
        self.packages[frame.package].external(frame, event)

    def checkpoint(self, frame, activity, stage):
        self.select(activity, frame).checkpoint(frame, activity, stage)


def ongoing(book):
    return bool(book and (book['locks'] or book['events'] or any(
        a['status'] in ('active', 'paused') for a in book['entities'].values())))


def active(book, who):
    if book:
        return next((a for a in book['entities'].values() if a['actor'] == who
                     and a['status'] in ('active', 'paused')), None)


def resource(who, capability):
    return f'character:{who}/{capability}'


def check_local(book, who, activity, uses):
    check(type(activity) is str and activity in uses)
    if book and any(resource(who, slot) in book['locks'] for slot in uses[activity]):
        raise tasks.Blocked('occupied activity capability')


def bound(domain, book):
    check(domain is not None and book and 'spec' in book and domain.schema(book['config']) == book['spec'])
    return domain


def signal_view(book, row):
    schema = book['spec']['signals'][row['type']]
    data = dict(type=row['type'], minute=row['minute'])
    if schema['levels']:
        check(row['amplitude'] in schema['levels'])
        data['amplitude'] = row['amplitude']
    check(row.keys() == data.keys() | {'source'})
    return data


@dataclass
class Frame:
    book: dict
    state: dict
    at: int
    actions: list = field(default_factory=list)
    changes: dict = field(default_factory=dict)
    decision: str | None = None
    package: str | None = None

    @property
    def config(self):
        cfg = self.book['config']
        return cfg if self.package is None else cfg[self.package]

    def action(self, op, who, params, **roles):
        self.actions.append(dict(type=op, id=f'checkpoint_{len(self.actions)}', params=params,
                                 roles=dict(actor='character:' + who, **roles)))

    def emit(self, kind, source, *, amplitude=None, recipient=None):
        schema = self.book['spec']['signals'][kind]
        channel = schema['channel']
        row = dict(type=kind, minute=self.at, source=source)
        if amplitude is not None:
            row['amplitude'] = amplitude
        signal_view(self.book, row)
        if channel == 'sound':
            graph = WorldGraph._from_validated(self.state)
            reach = {key: strength for key, _, strength, _ in graph._search(channel, 'scene:' + source, 2)}
        for who, person in self.state['characters'].items():
            if recipient is not None and who != recipient:
                continue
            room = local_scene(person)
            if not room or 'cognition.Memory' not in person['capabilities']:
                continue
            if channel == 'self':
                if who != source:
                    continue
            elif channel == 'sound':
                level = sense_level(self.state, who, channel)
                power = reach.get('scene:' + room, 0) * (0.5 if level == 'reduced' else 1)
                if level == 'blocked' or power < (0.6 if amplitude == 'low' else 0.25):
                    continue
            elif channel in ('sight', 'smell'):
                if (room != source and who != recipient) or sense_level(self.state, who, channel) != 'open':
                    continue
            else:
                raise tasks.BadProposal('unknown perception channel')
            gen = self.state['generations']['character:' + who]
            self.book['signals'].setdefault(root(who, gen), []).append(row.copy())

    def finish(self, a, status):
        check(status in ('completed', 'interrupted', 'failed') and a['status'] in ('active', 'paused'))
        a.update(status=status, committed_until=self.at)
        a['plan']['checkpoints'].clear()
        for lock in a['plan']['locks']:
            owners = self.book['locks'][lock]
            if isinstance(owners, list):
                key = next(k for k, value in self.book['entities'].items() if value is a)
                owners.remove(key)
                if owners:
                    continue
            del self.book['locks'][lock]
        self.emit('activity.' + status, a['actor'])

    def pause(self, a, stage):
        check(self.decision is None and a['status'] == 'active' and self.at < a['plan']['deadline'])
        a['completed_checkpoints'].append(dict(stage=stage, at=self.at))
        a['status'] = 'paused'
        self.decision = a['actor']


def lifecycle_signals():
    return {'activity.' + name: dict(channel='self', levels=[])
            for name in ('blocked', 'completed', 'interrupted', 'failed')}


def adjust(domain, book, state, who, now, change):
    a = active(book, who)
    check(a and a['status'] == 'active')
    return bound(domain, book).adjust(Frame(book, state, now), a, change)


class Activities:
    def __init__(self, scheduler):
        self.host = scheduler
        self.domain = scheduler.api.activity_domain

    def install(self, **options):
        pos, record = self.host._state()
        check(self.domain and not record.get('activity') and not record['window'])
        state = self.host.db.read(pos['head'])
        config, events, resources = self.domain.configure(state, **options)
        check(len(events) <= 32 and all(type(e['at']) is int and e['at'] > state['world']['elapsed_minutes']
                                        for e in events))
        book = dict(config=config, spec=self.domain.schema(config), resources=resources, entities={}, next=1,
                    locks={}, signals={}, events=sorted(events, key=lambda e: e['at']))
        return self._commit(pos, Frame(book, state, state['world']['elapsed_minutes']))

    def prepare(self, attempt, graph, bindings):
        fields(attempt, ['operation', 'arguments'])
        args = attempt['arguments']
        check(self.domain and type(args) is dict and type(args.get('kind')) is str)
        check(type(args.get('time_budget')) is int and args['time_budget'] > 0)
        if 'intention_ref' in args:
            kind, key = target(args['intention_ref'], bindings)
            check(kind == 'node' and visible(graph, key) and graph['nodes'][key]['kind'] == 'subjective.Intention')
            args['intention_ref'] = key
        self.domain.validate(args)

    def start(self, book, state, task, args):
        domain = bound(self.domain, book)
        who, kind = task['scope'], args['kind']
        now = state['world']['elapsed_minutes']
        frame = Frame(book, state, now)
        claims = {r['key'].replace('$actor', who): r['mode'] for r in book['spec']['claims'][kind]}
        occupied = any(k in book['locks'] and (mode != 'shared' or not isinstance(book['locks'][k], list))
                       for k, mode in claims.items())
        plan = None if occupied or active(book, who) else domain.plan(frame, who, args)
        if not plan:
            frame.emit('activity.blocked', who)
            return
        key = f"@activity/{kind}_{book['next']}"
        book['next'] += 1
        plan.update(locks=list(claims), deadline=now + args['time_budget'])
        book['entities'][key] = dict(actor=who, gen=task['gen'], kind=kind, status='active', started_at=now,
                                     committed_until=now, completed_checkpoints=[], plan=plan)
        for lock, mode in claims.items():
            if mode == 'shared':
                book['locks'][lock] = sorted([*book['locks'].get(lock, []), key])
            else:
                check(mode == 'exclusive')
                book['locks'][lock] = key

    def decide(self, book, state, task, choice):
        bound(self.domain, book)
        a = active(book, task['scope'])
        check(a and a['status'] == 'paused' and choice in ('continue', 'stop'))
        if choice == 'continue':
            a['status'] = 'active'
        else:
            Frame(book, state, state['world']['elapsed_minutes']).finish(a, 'interrupted')

    def _boundary(self, frame, selected=None):
        book, at = frame.book, frame.at
        domain = bound(self.domain, book)
        while book['events'] and book['events'][0]['at'] == at:
            domain.external(frame, book['events'].pop(0))
        for key, a in book['entities'].items():
            if a['status'] != 'active' or selected is not None and selected != key:
                continue
            check(frame.state['generations']['character:' + a['actor']] == a['gen'])
            a['committed_until'] = at
            plan = a['plan']
            if plan['checkpoints'][0]['at'] == at:
                cp = plan['checkpoints'].pop(0)
                a['completed_checkpoints'].append(cp)
                domain.checkpoint(frame, a, cp['stage'])
                if a['status'] == 'active' and not plan['checkpoints']:
                    frame.finish(a, 'completed')
            if a['status'] == 'active' and at == plan['deadline']:
                frame.finish(a, 'interrupted')

    def _commit(self, pos, frame, *, local=False, selected=None):
        db = self.host.db
        check(not db.in_transaction)
        cmd = dict(op='activity', activity=frame.book, id=uuid4().hex, at=frame.at)
        if selected is not None:
            cmd['selected'] = selected
        if frame.decision:
            gen = frame.state['generations']['character:' + frame.decision]
            cmd.update(discovery=frame.decision, epoch=canonical.digest(self.host.api._epoch(frame.decision, gen)))
        draft = dict(input='[活动]', narration='时间流逝。', minutes=0 if local else frame.at - frame.state['world']['elapsed_minutes'],
                     actions=frame.actions, simulation={})
        if frame.changes:
            draft['changes'] = frame.changes

        def validate_prefix():
            window = coord.find(self.host.status(), cmd['id'])
            self.host._freeze(window, window['tasks'][0])

        return db.play(draft, branch=self.host.branch, expected=pos, request_id=cmd['id'],
                       cognitive_window=cmd, validate_prefix=validate_prefix if frame.decision else None)['result']

    def advance(self, until, *, activity_id=None):
        return SimulationPipeline.advance(self.host, until, activity_id=activity_id)

    def step(self, pos, record, state, at, until, selected=None):
        book = record['activity']
        frame = Frame(deepcopy(book), state, at)
        self._boundary(frame, selected)
        if record['window'] or selected is not None:
            cone = coord.activity_access(frame, book, selected)
            if selected is not None:
                for key, peer in book['entities'].items():
                    if key != selected and peer['status'] in ('active', 'paused'):
                        other = coord.accesses(state, actors=[peer['actor']], book=book)
                        if coord.intersects(other, cone):
                            raise tasks.BarrierPending([key])
            blocked = coord.blockers(record, cone)
            if blocked:
                wait = dict(at=at, until=until, on=blocked, cone=cone)
                if wait not in record.get('parked', []):
                    def park(current, view):
                        check(self.host.db.info()['branches'][self.host.branch] == pos)
                        current['parked'] = [wait]
                    self.host._step(park)
                raise tasks.BarrierPending(blocked)
        return self._commit(pos, frame, local=bool(record['window']) or selected is not None,
                            selected=selected), bool(frame.decision)
