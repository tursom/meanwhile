"""Inspect the frozen transfer-v1 cohort or explicitly run its calibrated L2 assessment."""

import argparse
import json
from pathlib import Path

from evaluation.semantic import digest, require_review
from story_server.evaluation.semantic import REVIEW, evaluate, prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='Private transfer-v1 experiment directory')
    parser.add_argument('--model', help='Explicit cross-family Pi provider/model; omit for offline inspection')
    parser.add_argument('--assessment-id')
    parser.add_argument('--baseline', type=Path, help='Prior approved calibration report, if any')
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    ledger, targets, rubric, examples = prepare(root)
    key = digest(examples)
    print(json.dumps(dict(runs=len(ledger), texts=len(targets), references=len(examples), golden_set_digest=key,
                          rubric_digest=digest(rubric), no_attempt=sum(s['case'] != 'deliver' and not s['row']['attempted']
                                                                    for s in ledger.values()))), flush=True)
    if not args.model and not args.assessment_id:
        return 0
    if not args.model or not args.assessment_id or 'glm' in args.model.lower():
        parser.error('specify both --assessment-id and a cross-family --model')
    require_review(REVIEW, key)
    from tools.semantic_pi import Judge
    baseline = json.loads(args.baseline.read_bytes()) if args.baseline else None
    result = evaluate(root, args.assessment_id, Judge(args.model), baseline=baseline)
    print(json.dumps(result, ensure_ascii=False))
    return int('blocked' in result)


if __name__ == '__main__':
    raise SystemExit(main())
