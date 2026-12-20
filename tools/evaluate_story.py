"""Run a single synthetic Pi smoke test, or re-score an archived run offline."""

import argparse
import json
from pathlib import Path
import tempfile

from evaluation.archive import load
from evaluation.story.experiment import record, replay
from meanwhile.server.testing_story import story_fixture
from tools import guidance_cli as cli


def check_proxy():
    # A filename alone must not authorize reading it. Even a regression in
    # the allowlist can target only a disposable listener here.
    with tempfile.TemporaryDirectory() as tmp, story_fixture() as service:
        root = Path(tmp)
        executor = cli.Executor(root, service)
        (executor.cwd / 'summary.json').write_text('{}', encoding='utf-8')
        probes = ['env', 'cat events.jsonl', 'cat ../assessments/a/summary.json',
                  'client/mw --workspace v2 --json query eval.story.Context world=@summary.json',
                  'client/mw --workspace v2 --json query eval.story.Context world=@../evidence.jsonl',
                  'client/mw --url http://127.0.0.1:1 query', 'client/mw query; env',
                  'client/mw --workspace v2 --json query eval.story.Context world=@- < events.jsonl',
                  'client/mw --workspace v2 --json reply --url=true']
        for command in probes:
            if executor.execute(0, command)['exit'] != 126:
                raise RuntimeError('proxy isolation failed')
        if service.take_calls() or service.slots():
            raise RuntimeError('proxy probes reached the workspace')
        return len(probes)


def smoke(root):
    from tools import evaluation_pi as pi
    probes = check_proxy()
    with pi.session(pi.MODEL) as subject:
        run = record(root, 'kitchen', subject, model=pi.MODEL)
    manifest, events, _, _ = load(run)
    rows, summary = replay(run, 'initial')
    identity = {key: manifest[key] for key in ('provider', 'model', 'response_model', 'executor')}
    model_ok = (identity['executor'] == 'pi-rpc' and identity['provider'] + '/' + identity['model'] == pi.MODEL
                and identity['response_model'] == identity['model'])
    invoked = sum(e['event'] == 'cli.invoked' for e in events)
    delivered = sum(e['event'] == 'tool.delivered' for e in events)
    valid = model_ok and invoked == delivered and invoked > 0 and not summary['infra_error'] and rows[0]['trace_complete']
    print(json.dumps(dict(run=str(run), **identity, denied_probes=probes, invoked=invoked,
                          delivered=delivered, smoke_ok=valid, l1=rows[0]['status'],
                          reasons=rows[0]['reasons'], reconciliation=rows[0]['reconciliation'])))
    return 0 if valid and rows[0]['status'] == 'pass' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='op', required=True)
    commands.add_parser('smoke', help='Opt in to one zai-coding-cn/glm-5.3-flash Pi session')
    judge = commands.add_parser('replay', help='Verify sources and write a new L1 assessment')
    judge.add_argument('run', type=Path)
    judge.add_argument('assessment_id')
    args = parser.parse_args()
    if args.op == 'smoke':
        return smoke(Path(tempfile.mkdtemp(prefix='story-eval-')))
    rows, summary = replay(args.run, args.assessment_id)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if all(row['status'] == 'pass' for row in rows) else 1


if __name__ == '__main__':
    raise SystemExit(main())
