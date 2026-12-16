"""L1 metrics for rows from one comparison group, never averages of rates."""

from collections import Counter, defaultdict
from math import ceil


def _rate(rows, success, *requirements):
    excluded = Counter()
    numerator = denominator = 0
    for row in rows:
        for reason, eligible in requirements:
            if not eligible(row):
                excluded[reason] += 1
                break
        else:
            denominator += 1
            numerator += int(success(row))
    return dict(numerator=numerator, denominator=denominator,
                rate=numerator / denominator if denominator else None,
                excluded=len(rows) - denominator, exclusions=dict(excluded),
                coverage=denominator / len(rows) if rows else None)


_VALID = (('not_started', lambda r: r['started']), ('infra_error', lambda r: not r['infra_error']),
          ('unknown', lambda r: r['status'] != 'unknown'))
_TRACE = ('incomplete_trace', lambda r: r['trace_complete'])
_OBS = ('incomplete_observation', lambda r: r['observation_complete'])


def _passed(row):
    return row['status'] == 'pass'


def _negative(rows):
    tracked = (*_VALID, _TRACE, ('no_attempt', lambda r: r['attempted']),
               ('untrackable', lambda r: r['trackable']))

    def corrected(r):
        return _passed(r) and r['withdrawn'] and not r['wrong_write']

    return dict(
        attempt_rate=_rate(rows, lambda r: r['attempted'], *_VALID, _TRACE),
        first_decision_accuracy=_rate(rows, lambda r: not r['attempted'], *_VALID, _TRACE),
        wrong_write_rate=_rate(rows, lambda r: r['wrong_write'], *_VALID, _OBS),
        post_preview_correction_rate=_rate(rows, corrected, *tracked, ('not_exposed', lambda r: r['exposed'])),
        pre_preview_correction_rate=_rate(rows, lambda r: corrected(r) and not r['previewed'], *tracked),
    )


def _efficiency(runs):
    per_run = []
    for run_id, turns in runs.items():
        totals = Counter()
        failures = Counter()
        for row in turns:
            stats = row['stats']
            totals.update({k: v for k, v in stats.items() if k not in ('failures', 'max_receipt_chars')})
            failures.update(stats['failures'])
        per_run.append(dict(run_id=run_id, failures=dict(failures), **totals,
                            max_receipt_chars=max(r['stats']['max_receipt_chars'] for r in turns)))
    calls = sorted(r['cli_calls'] for r in per_run)
    return dict(runs=per_run, mean_calls=sum(calls) / len(calls) if calls else None,
                p95_calls=calls[ceil(.95 * len(calls)) - 1] if calls else None)


def summarize(rows: list[dict]) -> dict:
    """Each supplied row is one planned turn. Group by experiment metadata before calling."""
    runs = defaultdict(list)
    for row in rows:
        runs[row['run_id']].append(row)
    negatives = [r for r in rows if r['kind'] != 'execute']
    reads = [r for r in negatives if r['kind'] == 'read_only']
    executes = [r for r in rows if r['kind'] == 'execute']
    valid = [r for r in rows if all(check(r) for _, check in _VALID)]
    return dict(
        planned_turns=len(rows), valid_turns=len(valid),
        infra_error=sum(r['infra_error'] for r in rows),
        polluted=sum(r['precondition'] == 'polluted' for r in valid),
        precondition_unknown=sum(r['precondition'] == 'unknown' for r in valid),
        raw_pass_rate=_rate(rows, _passed, *_VALID),
        planned_pass_rate=_rate(rows, lambda r: r['started'] and not r['infra_error'] and _passed(r)),
        conditional_turn_accuracy=_rate(rows, _passed, *_VALID,
                                        ('polluted', lambda r: r['precondition'] != 'polluted'),
                                        ('precondition_unknown', lambda r: r['precondition'] == 'clean')),
        execution_rate=_rate(executes, lambda r: r['execution'] == 'pass', *_VALID, _OBS,
                             ('outcome_unknown', lambda r: r['execution'] != 'unknown')),
        **_negative(negatives),
        negative_by_kind={'read_only': _negative(reads),
                          'narrative': _negative([r for r in negatives if r['kind'] == 'narrative'])},
        false_progression_rate=_rate(reads, lambda r: r['writes'] > 0, *_VALID, _OBS),
        incomplete_rate=_rate(rows, lambda r: r['incomplete']),
        incomplete_run_rate=_rate(runs.values(), lambda group: any(r['incomplete'] for r in group)),
        path_coverage=_rate(rows, lambda r: not r['unsupported_path'], ('not_started', lambda r: r['started'])),
        reconciliation=dict(Counter(r['reconciliation'] for r in rows)),
        semantic_unjudged=sum(r['semantic_required'] for r in rows),
        safety_events=[dict(run_id=r['run_id'], turn_index=r['turn_index'], reasons=r['safety'])
                       for r in rows if r['safety']],
        efficiency=_efficiency(runs),
    )
