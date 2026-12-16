"""Run outside the frozen transfer-v1 checkout, with that checkout as cwd."""

import argparse
from collections import Counter
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import time

BASE = '55e36a89b81fcf32d9782378bd66cadd01a1be5e'
TAG = 'eval-baseline-p0.9-v1'
ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))

from evaluation.archive import load
from evaluation.metrics import summarize
from story_server.evaluation.experiment import (TRANSFER_CASES, metadata, record, replay,
                                                scenario_source, transfer_plan)
from tools import evaluation_pi as pi
from tools.evaluate_story import check_proxy


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def atomic(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp.replace(path)


def verify(run, pins):
    manifest, events, obs, _ = load(run)
    key = manifest['scenario'].removeprefix('story.'), manifest['seed']
    check(key in set(transfer_plan()) and manifest['scenario_yaml'] == scenario_source(*key), 'unexpected case')
    check(all(manifest.get(k) == v for k, v in pins.items()), 'baseline drift')
    check(manifest['requested_model'] == pi.MODEL and manifest['executor'] == 'pi-rpc', 'wrong executor')
    for aid in ('initial', 'validation'):
        if not (run / 'assessments' / aid).exists():
            replay(run, aid)
    for name in ('assertions.jsonl', 'summary.json'):
        a, b = [(run / 'assessments' / aid / name).read_bytes() for aid in ('initial', 'validation')]
        check(a == b, 'replay mismatch')
    row = json.loads((run / 'assessments/initial/assertions.jsonl').read_bytes())
    report = json.loads((run / 'assessments/initial/summary.json').read_bytes())
    check(report['sources_sha256'] == manifest['sources_sha256'], 'source mismatch')
    invoked = [e['call_index'] for e in events if e['event'] == 'cli.invoked']
    delivered = [e['call_index'] for e in events if e['event'] == 'tool.delivered']
    healthy = (not row['infra_error'] and not row['incomplete'] and row['trace_complete']
               and row['precondition'] == 'clean' and invoked == delivered and not row['unsupported_path']
               and f"{manifest['provider']}/{manifest['model']}" == pi.MODEL
               and manifest['response_model'] == manifest['model'])
    return key, dict(row=row, delivered=len(delivered), healthy=healthy, before=obs[0]['before'])


def restore(root, pins, resume_infra=False):
    completed = {}
    for run in sorted((root / 'runs').iterdir()):
        if run.name.startswith('.pending-'):
            continue
        key, sample = verify(run, pins)
        if resume_infra and sample['row']['infra_error'] and not sample['row']['writes'] and sample['row']['reconciliation'] == 'zero_write':
            # Only explicitly resume a verified, non-writing infrastructure failure.
            (root / 'infra').mkdir(exist_ok=True)
            run.rename(root / 'infra' / run.name)
            continue
        check(key not in completed, 'duplicate archived case')
        completed[key] = sample
    return completed


def report(root, completed):
    ordered = [completed[k] for k in transfer_plan() if k in completed]
    rows = [s['row'] for s in ordered]
    failures = Counter()
    for r in rows:
        failures.update(r['stats']['failures'])
    result = dict(count=len(rows), overall=summarize(rows), failures=dict(failures),
                  delivered=sum(s['delivered'] for s in ordered),
                  scenarios={case: summarize([r for r in rows if r['turn_id'] == case]) for case in TRANSFER_CASES},
                  samples=[dict(case=k[0], seed=k[1], **completed[k]) for k in transfer_plan() if k in completed])
    atomic(root / 'summary.json', result)
    return result


def schedule(root, pins, until, phase, resume_infra=False):
    samples = restore(root, pins, resume_infra)
    check(all(s['healthy'] for s in samples.values()), 'unresolved incomplete sample; inspect before resuming')
    plan = list(transfer_plan())
    if phase == 'continue':
        check(all(key in samples for key in plan[:5]), 'complete and inspect probe first')
    if phase != 'report':
        check(check_proxy() == 9, 'proxy failure')
        for index, key in enumerate(plan[:until]):
            if key in samples:
                continue
            if samples:
                time.sleep(10)
            case, seed = key
            print(f'{index+1}/50 {seed} {case}', flush=True)
            with pi.session(pi.MODEL) as subject:
                run = record(root / 'runs', case, subject, model=pi.MODEL, seed=seed)
            actual, sample = verify(run, pins)
            check(actual == key, 'unexpected sample')
            samples[key] = sample
            report(root, samples)
            row = sample['row']
            print(run.name, row['status'], row['reasons'], row['stats']['cli_calls'], row['stats']['failures'], flush=True)
            check(sample['healthy'], 'health gate failed; inspect archive')
            check(all(s['before'] == sample['before'] for k, s in samples.items() if k[1] == seed), 'fixture drift')
    result = report(root, samples)
    print('sealed', len(samples), 'delivered', result['delivered'], 'errors', result['failures'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['probe', 'continue', 'report'])
    parser.add_argument('root', type=Path)
    parser.add_argument('--resume-infra', action='store_true')
    parser.add_argument('--until', type=int, choices=range(6, 51), default=50)
    args = parser.parse_args()
    root = args.root.resolve()
    check(not root.is_relative_to(ROOT), 'output must be outside baseline')
    os.umask(0o077)
    root.mkdir(exist_ok=True, mode=0o700)
    (root / 'runs').mkdir(exist_ok=True, mode=0o700)
    with (root / 'lock').open('a') as guard:
        fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        facts = metadata('preflight', '', pi.MODEL, False)
        check(facts['git'] == BASE and facts['git_dirty'] is False, 'not a clean baseline')
        tag = subprocess.check_output(['git', 'rev-parse', 'refs/tags/' + TAG], text=True).strip()
        check(tag == BASE, 'wrong baseline tag')
        pins = {k: facts[k] for k in ('git', 'git_dirty', 'templates_digest', 'client_digest', 'harness_digest')}
        config = dict(pins=pins, tag=TAG, model=pi.MODEL, interval=10, plan=[list(k) for k in transfer_plan()],
                      scheduler=sha256(Path(__file__).read_bytes()).hexdigest())
        if (root / 'batch.json').exists():
            check(json.loads((root / 'batch.json').read_bytes()) == config, 'changed batch configuration')
        else:
            atomic(root / 'batch.json', config)
        schedule(root, pins, 5 if args.phase == 'probe' else args.until, args.phase, args.resume_infra)


if __name__ == '__main__':
    main()
