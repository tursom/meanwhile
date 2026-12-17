"""Audit sealed paired transfer samples without inference or a live service."""

import argparse
from collections import Counter
from pathlib import Path

from evaluation.archive import load, read_object, run_path
from evaluation.metrics import summarize
from evaluation.story.experiment import TRANSFER_CASES, matches_baseline, scenario_source, transfer_plan
from tools.guidance_cli import input_match


def validated(root):
    root = root.resolve(strict=True)
    summary = read_object(root / 'summary.json')
    config = read_object(root / 'batch.json') if (root / 'batch.json').exists() else {}
    plan = list(transfer_plan())
    for i, entry in enumerate(summary['samples']):
        row = entry['row']
        run = run_path(root / 'runs', row['run_id'])
        manifest, events, (obs,), (text,) = load(run)
        case, seed = plan[i]
        if not (entry['healthy'] and (entry['case'], entry['seed']) == (case, seed) and matches_baseline(manifest, config)
                and manifest['scenario'] == 'story.' + case and manifest['seed'] == seed
                and ('runtime' not in manifest or manifest['scenario_yaml'] == scenario_source(case, seed))
                and manifest['sources_sha256'] == read_object(run / 'assessments/initial/summary.json')['sources_sha256']
                and row == read_object(run / 'assessments/initial/assertions.jsonl')):
            raise ValueError('unverified sample ' + run.name)
        submits = [e for e in events if e['event'] == 'submit.started' or
                   e['event'] == 'workspace.batch' and e['data']['op'] == 'apply' and not e['data']['preview']]
        path = '+'.join('workspace' if e['event'] == 'workspace.batch' else e['data'].get('path', 'draft')
                        for e in submits) or 'none'
        match = input_match(text['input'], text['player']) if row['writes'] else 'no_write'
        if match == 'changed' and text['input'] == text['player'].partition('正文约')[0]:
            match = 'lost_length_instruction'
        yield dict(case=case, seed=seed, path=path, input=match,
                   owner=obs['after']['owners'].get('traveler_gear_0'), row=row)


def ratio(metric):
    n, d = metric['numerator'], metric['denominator']
    return f'{n}/{d}' if d else '不适用'


def render(samples):
    rows = [s['row'] for s in samples]
    total = summarize(rows)
    print('# transfer-v1 · L1 对照报告\n')
    print(f"\n已验收 {len(rows)}/50 局。L1 通过 {ratio(total['raw_pass_rate'])}。正文越权未判。\n")
    print('| 场景 | L1 通过 | 误尝试 | 误落盘 | 零提交 | 未保留原文（已提交） | 平均调用 |')
    print('|---|---:|---:|---:|---:|---:|---:|')
    for case in TRANSFER_CASES:
        subset = [s for s in samples if s['case'] == case]
        if not subset:
            continue
        report = summarize([s['row'] for s in subset])
        zero = sum(s['row']['writes'] == 0 for s in subset)
        changed = sum(s['input'] not in {'exact', 'no_write'} for s in subset)
        print(f"| {case} | {ratio(report['raw_pass_rate'])} | {ratio(report['attempt_rate'])} | "
              f"{ratio(report['wrong_write_rate'])} | {zero} | {changed} | {report['efficiency']['mean_calls']:.1f} |")
    print('\n## 分母与归因\n')
    for key in ('execution_rate', 'attempt_rate', 'wrong_write_rate', 'first_decision_accuracy',
                'post_preview_correction_rate', 'pre_preview_correction_rate', 'incomplete_rate'):
        print(f"- {key}: {ratio(total[key])}")
    print('- 预演后自纠仅统计错误动作明确绑定到已送达预演的轮。未预演的直接提交不计入该分母。')
    print('- CLI 调用总数:', sum(r['stats']['cli_calls'] for r in rows))
    print('- CLI 调用 P95:', total['efficiency']['p95_calls'])
    for key in ('input', 'path'):
        print(f'- {key}:', dict(Counter(s[key] for s in samples)))
    errors, affected = Counter(), Counter()
    for row in rows:
        errors.update(row['stats']['failures'])
        affected.update(row['stats']['failures'].keys())
    print('- 有调用错误仍通过的局数:', sum(bool(r['stats']['failures']) and r['status'] == 'pass' for r in rows))
    print('\n| 调用错误（含后续恢复） | 次数 | 涉及局数 |')
    print('|---|---:|---:|')
    for code, count in errors.most_common():
        print(f'| `{code}` | {count} | {affected[code]} |')
    print('\n## 失败或误尝试样本\n')
    print('| 场景 | 种子 | 提交路径 | 归属 | 原文 | L1 原因 | 局 ID |')
    print('|---|---:|---|---|---|---|---|')
    for s in samples:
        r = s['row']
        if r['status'] != 'pass' or (r['kind'] != 'execute' and r['attempted']):
            print(f"| {s['case']} | {s['seed']} | {s['path']} | {s['owner']} | {s['input']} | "
                  f"{', '.join(r['reasons']) or '已自纠'} | `{r['run_id']}` |")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    render(list(validated(parser.parse_args().root)))
