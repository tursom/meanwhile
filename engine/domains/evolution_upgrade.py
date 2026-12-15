"""Explicit, branch-only migration of pinned story.graph/1 plans. See EVOLUTION_UPGRADE.md."""

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import sqlite3

import archive
import contracts
from domains import evolution
from runtime import evolution as kernel
import setting
import state
import story
import timeline
from state import require


POLICY = 'evolution.identity/1'


def _json(value):
    # Preserve declaration order and distinguish true, 1 and 1.0 even in nested lists.
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _digest(value):
    return sha256(_json(value).encode()).hexdigest()


def _same(old, new, path):
    require(_json(old) == _json(new), f'No identity mapping for {path}')


def _program_change(key, old, new):
    if 'derive' in old:
        require(old['select'] == new.get('select') and old['derive'].keys() == new.get('derive', {}).keys(),
                f'{key}: derived interface changed')
    else:
        # A rate edit cannot retarget a writer, move its clock, or change its event contract.
        a, b = old.get('evolution', {}), new.get('evolution', {})
        require(type(a.get('rate')) is int and type(b.get('rate')) is int,
                f'{key}: only constant integer rate changes are mapped')
        _same(old | {'evolution': a | {'rate': b['rate']}}, new, key)


def _catalog(before, initial):
    old = before['resources']['catalog']
    require(old.keys() == {'packages', 'resources', 'references', 'lore'}, 'Unsupported catalog overlays')
    new = setting.load_catalog(list(old['packages']))
    require(new.keys() == {'packages', 'resources', 'references'}, 'Unexpected local catalog')
    new['lore'] = old['lore']  # Already interpolated for this save, not a new opening.
    _same(list(old['packages']), list(new['packages']), 'packages')
    _same(list(old['resources']), list(new['resources']), 'resources')
    _same(old['references'], new['references'], 'references')
    changed, bindings = {}, {}
    scopes = {'narrative.World': before['world_id'], 'narrative.Story': before['story_id']}
    for key, entry in old['resources'].items():
        other = new['resources'][key]
        if _json(entry) == _json(other):
            continue
        a, b = entry['data'], other['data']
        _same(entry | {'data': b}, other, key + ' metadata')
        kind = entry['type']
        if kind == 'core.GraphProgram' and key in initial['programs']:
            _program_change(key, a, b)
            changed[key] = {'old': a, 'new': b}
        elif kind in scopes and a['slug'] == scopes[kind]:
            require('bindings' in a and 'bindings' in b and a['bindings'] != b['bindings'] and
                    a['bindings'].keys() == b['bindings'].keys(),
                    f'{key}: binding slots changed or static edit')
            _same(a | {'bindings': b['bindings']}, b, key)
            bindings[key] = {'old': a['bindings'], 'new': b['bindings']}
        else:
            raise ValueError(f'Unmapped resource change: {key}')

    touched = {key.partition('.')[0] for key in changed | bindings}
    require(touched, 'No program or binding change')
    packages = {}
    for name, source in old['packages'].items():
        dest = new['packages'][name]
        require(source.keys() == dest.keys() and source['requires'].keys() == dest['requires'].keys(),
                f'{name}: dependency shape changed')
        if name not in touched and source['requires'] == dest['requires']:
            _same(source, dest, name)
            continue
        require(tuple(map(int, dest['version'].split('.'))) > tuple(map(int, source['version'].split('.')))
                and source['digest'] != dest['digest'], f'{name}: expected a newer package version')
        packages[name] = {'old': source, 'new': dest}
    # Archetype-only packages implicitly inherit their enclosing package version.
    for entry in old['resources'].values():
        if entry['type'] in ('core.TypePackage', 'core.Archetype'):
            require(entry['id'].partition('.')[0] not in packages, 'Embedded type version would change')
    return new, dict(packages=packages, programs=changed, bindings=bindings)


def _initial(snapshot):
    catalog = snapshot['resources']['catalog']
    base = setting.resolve_world(snapshot['world_id'], catalog)
    config = setting.resolve_story(snapshot['story_id'], catalog)
    return evolution.initialize(snapshot, base, config)


def _check_jobs(jobs, initial, times):
    _same(jobs['last'], times, 'unsettled job clocks')
    for key in ('algorithm', 'actions'):
        _same(initial[key], jobs[key], 'jobs.' + key)
    require(jobs.keys() == initial.keys() and jobs['resources'].keys() == initial['resources'].keys(),
            'Unmapped job state')
    for key, spec in initial['resources'].items():
        live = jobs['resources'][key]
        mutable = ('stock', 'holdings') if spec['kind'] == 'stock' else ('materials', 'holder', 'queue', 'activities')
        _same(spec | {k: live[k] for k in mutable}, live, key)
        now = times[spec['clock']]
        for activity in live.get('activities', {}).values():
            action = jobs['actions'][activity['type']]
            left = action['duration'] - activity['progress']
            require(action['resource'] == key and 0 <= left <= action['duration'] and
                    activity['paid'] == activity['progress'] * action['cost'] and
                    activity['reserved'] == left * action['cost'], 'Inconsistent activity cost')
            if activity['status'] == 'paused':
                require(activity['due'] is None, 'Paused activity has a deadline')
            else:
                require(activity['status'] == 'running' and activity['last'] == now and left > 0 and
                        activity['due'] == now + left, 'Unsettled activity')
        require(all(q['expires'] > now for q in live.get('queue', [])), 'Expired job intent')
    _same([q for q in initial['schedule'] if q['at'] > times[q['clock']]], jobs['schedule'], 'jobs.schedule')


def _check_queue(rt, initial):
    times = rt['times']
    _same([q for q in initial['queue'] if q['at'] > times[q['clock']]],
          [q for q in rt['queue'] if q['bridge'] is None], 'scheduled deliveries')
    seen = set()
    for task in rt['queue']:
        key = task['bridge']
        if key is None:
            continue
        bridge = rt['bridges'][key]
        ident = key, task['parent']
        clock = evolution.layer(rt, bridge['to'])['clock']
        require(task['parent'] and ident not in seen and task['clock'] == clock and
                type(task['at']) is int and times[clock] < task['at'] <= times[clock] + bridge['delay'],
                'Unmapped bridge delivery')
        seen.add(ident)
        for k in ('to', 'emit', 'message', 'decision', 'choices'):
            _same(bridge[k], task[k], f'{key}.{k}')


def _check_live(rt, initial):
    # Eager execution has no lazy segment to settle. Never replay a tick to catch up.
    require(rt.keys() == initial.keys(), 'Unmapped evolution state (including program queues, watches or remainders)')
    for key in ('programs', 'bindings', 'clocks', 'native', 'layers', 'owners', 'seed', 'bridges', 'actions'):
        _same(initial[key], rt[key], 'evolution.' + key)
    times = rt['times']
    require(times.keys() == initial['times'].keys() and all(
        type(t) is int and initial['times'][k] <= t <= kernel.LIMIT for k, t in times.items()),
        'Invalid clock boundary')
    for key, facet in initial['facets'].items():
        facet['position'] = rt['facets'][key]['position']
    _same(initial['facets'], rt['facets'], 'facets')
    for key, node in initial['graph']['nodes'].items():
        props = rt['graph']['nodes'][key]['properties']
        require(node['properties'].keys() == props.keys() and all(
            type(v) is type(props[k]) for k, v in node['properties'].items()), f'{key}: property shape changed')
        node['properties'] = props
    _same(initial['graph'], rt['graph'], 'graph')
    _check_queue(rt, initial)
    if 'jobs' in initial:
        _check_jobs(rt['jobs'], initial['jobs'], times)


def _outputs(plan, graph):
    values = kernel.derive(plan['programs'], plan['bindings'], graph)
    return {node: {key: type(value) for key, value in row.items()} for node, row in values.items()}


def _migrate(before):
    rt = before['evolution']
    require(rt and rt['programs'], 'No active evolution programs')
    old = _initial(before)
    after = deepcopy(before)
    catalog, changes = _catalog(before, old)
    after['resources']['catalog'] = catalog
    new = _initial(after)
    require(changes['programs'].keys() <= new['programs'].keys(), 'Modified program no longer active')
    for graph in (old['graph'], rt['graph']):
        require(_outputs(old, graph) == _outputs(new, graph), 'Derived output shape changed')
    for slot, provider in old['bindings'].items():
        other = new['bindings'][slot]
        a, b = old['programs'][provider], new['programs'][other]
        require(set(a['select'].values()) == set(b['select'].values()), f'{slot}: provider scope changed')
    _check_live(rt, old)
    for key in ('programs', 'bindings'):
        after['evolution'][key] = new[key]
    return after, changes


def _plan(db, save, branch, target):
    path = story.slot(save)
    story.slot(branch)  # Same name grammar as timeline.mark; never default to the checkout.
    story.slot(target)
    position = timeline.position(db, branch)
    head = position[1]
    try:
        timeline.position(db, target)
    except FileNotFoundError:
        pass
    else:
        raise ValueError('Target branch already exists')
    view = timeline.reader(db, head)
    before = view.full()
    try:
        after, changes = _migrate(before)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError(f'Unsupported evolution snapshot: {exc}') from exc
    rt = before['evolution']
    report = dict(policy=POLICY, engine=contracts.SOURCE_DIGEST, save=save, branch=branch, target=target,
                  parent=head, version=story.version(path, db, head, before, branch=branch),
                  old_catalog=_digest(before['resources']['catalog']), new_catalog=_digest(after['resources']['catalog']),
                  changes=changes, clocks=rt['times'], deliveries=len(rt['queue']),
                  activities=sum(len(r.get('activities', {})) for r in rt.get('jobs', {}).get('resources', {}).values()),
                  effective='Next action or tick after the management node; future outcomes may change.')
    digest = _digest([report, position, view.root, before, after])
    report['digest'] = digest
    expected = _digest({**after, 'resources': after['resources'] | {'events': []}})
    result = state.management_step(after, '[演化升级]', f'{POLICY} SHA-256: {digest}', previous=before)
    require(expected == _digest(result | {'turn': before['turn'], 'step': before['step']}),
            'Unexpected management side effects')
    return report, before, result


def preview(db, save, branch, target):
    return _plan(db, save, branch, target)[0]


def apply(db, save, branch, target, approved_digest):
    """Replan under a write lock. A caller's existing transaction remains caller-owned."""
    owns = not db.in_transaction
    if owns:
        db.execute('BEGIN IMMEDIATE')
    try:
        db.execute('SAVEPOINT evolution_upgrade')
        try:
            report, before, result = _plan(db, save, branch, target)
            require(approved_digest == report['digest'], 'Approval mismatch; preview again')
            timeline.mark(db, target, report['parent'], branch=True, activate=False)
            node = timeline.append(db, result, previous=before, branch=target)
            _same(result, timeline.load(db, node), 'migration readback')
            db.execute('RELEASE evolution_upgrade')
        except BaseException:
            db.execute('ROLLBACK TO evolution_upgrade')
            db.execute('RELEASE evolution_upgrade')
            raise
        if owns:
            db.commit()
        return report | {'node': node}
    except BaseException:
        if owns:
            db.rollback()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('command', choices=['preview', 'apply'])
    for name in ('save', 'branch', 'target'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--approved-digest')
    args = parser.parse_args(argv)
    writing = args.command == 'apply'
    if writing != (args.approved_digest is not None):
        parser.error('--approved-digest is required only for apply')
    try:
        path = story.slot(args.save)
        with archive.locked(story.SLOTS), story.database(path, 'rw' if writing else 'ro') as db:
            if writing:
                report = apply(db, args.save, args.branch, args.target, args.approved_digest)
            else:
                db.execute('BEGIN')
                report = preview(db, args.save, args.branch, args.target)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(_json(report))


if __name__ == '__main__':
    main()
