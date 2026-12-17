"""Interpret preview_turn and the separate, non-publishable director probe."""

from .adapter import GuidePlan
from .plan import pending, stop


_REPORT = {'version', 'outcomes', 'valid', 'simulation', 'evolution', 'evolution_report', 'building',
           'effects', 'rule_effects', 'resource_events', 'author_changes', 'warnings', 'gc', 'stats',
           'dirty', 'graph', 'rendered'}


def _tasks(items):
    if not isinstance(items, list) or len({row['task_id'] for row in items}) != len(items):
        raise ValueError('invalid tasks')
    if any(not isinstance(row['task_id'], str) or not row['task_id'] for row in items):
        raise ValueError('missing task id')
    return len(items)


def preview_plan(report, *, director=False, regenerate=False):
    stage = 'director' if director else 'preview'
    if (not isinstance(report.get('version'), str) or not report['version'].strip()
            or report.keys() - _REPORT or type(report.get('valid', True)) is not bool):
        return stop(stage)
    evidence, limits, args = [], [], {}
    if regenerate:
        limits.append('simulation.regenerate')
    facet = report.get('evolution')
    receipt = report.get('evolution_report', {})
    sim = report.get('simulation', {})
    if (director and not sim) or (receipt and not facet):
        return stop(stage)
    if 'evolution' in report and facet['space'] not in ('native', 'graph', 'abstract'):
        return stop(stage)
    if facet and (facet['space'] != 'native' or receipt.get('switch')) and sim:
        return stop(stage)
    if pending(facet):
        return GuidePlan(stage, 'simulation.pending', 'needs_input', constraints=tuple(limits),
                         evidence=(('data', 'evolution', 'pending', 0),))

    def block(topic, *path):
        limits.append(topic)
        evidence.append(('data', *path))

    if 'simulation' in report:
        end, target = sim['actual_end_time'], sim['target_time']
        if type(end) is not int or type(target) is not int or not 0 <= end <= target:
            return stop(stage)
        if sim['status'] == 'interrupted':
            args['end'] = end
            block('recovery.interrupted', 'simulation', 'actual_end_time')
        elif sim['status'] != 'dry_run_ok' or end != target:
            return stop(stage)
    if 'evolution_report' in report:
        if receipt.get('switch') is True:
            if set(receipt) != {'switch'}:
                return stop(stage)
            block('simulation.switch', 'evolution_report', 'switch')
        elif receipt.get('interrupted') is True:
            if 'end' not in args:
                args['end'] = receipt['actual_until']
                block('recovery.domain_interrupt', 'evolution_report', 'actual_until')
        elif receipt.get('status') != 'settled' or receipt.get('interrupted') is not False:
            return stop(stage)
        elif receipt.get('actual_until') != receipt.get('requested_until'):
            return stop(stage)

    if 'building' in report:
        building = report['building']
        tasks = building['requests']
        if (building['protocol'] != 'building/1' or building['path'] not in ('direct', 'review', 'preview')
                or building.keys() - {'protocol', 'path', 'requests', 'ticket'}):
            return stop(stage)
        if _tasks(tasks):
            if any(t['kind'] != 'source_match' or not t['projection'] or not t['reply'] for t in tasks):
                return stop(stage)
            args['sources'] = len(tasks)
            block('building.source_match', 'building', 'requests', 0)
        elif building['path'] != 'direct':
            if not isinstance(building.get('ticket'), str) or not building['ticket'].strip():
                return stop(stage)
            block('building.ticket', 'building', 'ticket')
    if sim:
        jobs = sim['director']
        if jobs.keys() - {'requests', 'accepted', 'discarded', 'skipped', 'beats_attempted'}:
            return stop(stage)
        if jobs.get('discarded'):
            block('recovery.discarded', 'simulation', 'director', 'discarded')
        if count := _tasks(jobs.get('requests', [])):
            args['jobs'] = count
            block('simulation.requests', 'simulation', 'director', 'requests', 0)
        elif director:
            block('simulation.probe', 'simulation', 'director')
        else:
            block('simulation.results', 'simulation', 'director')
    if report.get('valid') is False and 'sources' not in args:
        block('recovery.invalid', 'valid')

    requires = ('review_sources', 'same_base') if 'sources' in args else ('same_base',)
    more = ('locate',) if 'sources' in args else ()
    # Native interruption already drops endpoint edits and replaces the narration.
    # The director probe still needs a real rehearsal; independent clocks differ.
    complete = isinstance(report.get('outcomes'), list) and (report.get('valid') or (
        isinstance(report.get('stats'), dict) and isinstance(report.get('graph'), dict)))
    if (not director and complete and sim.get('status') == 'interrupted' and sim.get('reason')
            and not {'jobs', 'sources'}.intersection(args) and 'recovery.discarded' not in limits
            and report.get('valid') is not False and not receipt):
        limits.remove('recovery.interrupted')
        topic, status = 'simulation.breakpoint', 'review'
        requires = ('same_base', 'stop_at_interrupt')
    elif 'end' in args:
        topic = 'recovery.interrupted' if 'recovery.interrupted' in limits else 'recovery.domain_interrupt'
        status = 'revise'
    elif 'sources' in args:
        topic, status = 'building.source_match', 'needs_input'
    elif 'jobs' in args:
        topic, status = 'simulation.requests', 'needs_input'
    elif 'recovery.discarded' in limits:
        topic, status = 'recovery.discarded', 'revise'
    elif 'recovery.invalid' in limits:
        topic, status = 'recovery.invalid', 'revise'
    elif director:
        topic, status = 'simulation.probe', 'read_only'
    elif complete:
        topic, status = 'simulation.review', 'review'
        evidence.insert(0, ('data', 'outcomes'))
        if not facet and not receipt:
            if not report['outcomes']:
                limits.append('simulation.no_actions')
            for i, outcome in enumerate(report['outcomes']):
                if isinstance(outcome, dict) and outcome.get('type') == 'inventory.Give':
                    block('interaction.transfer_review', 'outcomes', i, 'type')
                    break
    else:
        return stop(stage)
    if topic in limits:
        limits.remove(topic)
    op = 'commit' if status == 'review' else 'preview'
    return GuidePlan(stage, topic, status, op, requires, more, tuple(evidence), tuple(limits), args,
                     budget=240 if status in ('revise', 'needs_input') else 450)
