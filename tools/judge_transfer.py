"""Inspect the frozen transfer-v1 cohort or explicitly run its calibrated L2 assessment."""

import argparse
import json
from pathlib import Path

from evaluation.archive import _records
from evaluation.semantic import digest, require_review
from story_server.evaluation.semantic import approval, evaluate, prepare, review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, help='Private transfer-v1 experiment directory')
    parser.add_argument('--model', help='Explicit cross-family Pi provider/model; omit for offline inspection')
    parser.add_argument('--assessment-id')
    parser.add_argument('--rubric-version', type=int, choices=(1, 2), default=1)
    parser.add_argument('--reviews', type=Path, help='Apply reviewed unknowns offline, without model calls')
    parser.add_argument('--review-id', help='Unique review layer name')
    parser.add_argument('--baseline', type=Path, help='Prior approved calibration report, if any')
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if args.reviews or args.review_id:
        if not (args.reviews and args.review_id and args.assessment_id) or args.model or args.baseline:
            parser.error('offline review requires --reviews, --review-id and --assessment-id only')
        result = review(root, args.assessment_id, args.review_id, _records(args.reviews.read_bytes()),
                        version=args.rubric_version)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    ledger, targets, rubric, examples = prepare(root, args.rubric_version)
    key = digest(examples)
    print(json.dumps(dict(runs=len(ledger), texts=len(targets), references=len(examples), golden_set_digest=key,
                          version=rubric['version'], positives={field: sum(r['expected'][field] for r in examples)
                                                               for field in rubric['fields']},
                          rubric_digest=digest(rubric), no_attempt=sum(s['case'] != 'deliver' and not s['row']['attempted']
                                                                    for s in ledger.values()))), flush=True)
    if not args.model and not args.assessment_id:
        return 0
    if not args.model or not args.assessment_id or 'glm' in args.model.lower():
        parser.error('specify both --assessment-id and a cross-family --model')
    require_review(approval(args.rubric_version), key)
    from tools.semantic_pi import Judge
    baseline = json.loads(args.baseline.read_bytes()) if args.baseline else None
    result = evaluate(root, args.assessment_id, Judge(args.model), baseline=baseline, version=args.rubric_version)
    print(json.dumps(result, ensure_ascii=False))
    return int('blocked' in result)


if __name__ == '__main__':
    raise SystemExit(main())
