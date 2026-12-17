"""Calibrate and freeze blind semantic extractions before any ledger comparison."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from . import calibration, judges
from .archive import _decode, _directory, _identifier, _read, _records, _stage, _write


def digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(',', ':')).encode()).hexdigest()


def corpus(raw, rubric, targets):
    examples = _records(raw)
    excluded = {judges.normalize(text) for text in targets}
    ids = set()
    seen = set()
    for example in [*rubric['anchors'], *examples]:
        key = judges.normalize(example['text'])
        if not key or key in seen or key in excluded:
            raise ValueError('duplicate or contaminated calibration text')
        seen.add(key)
    for example in examples:
        if (example.keys() != {'id', 'player', 'text', 'group', 'expected'}
                or any(type(example[k]) is not str or not example[k].strip() for k in ('id', 'player', 'text', 'group'))
                or example['id'] in ids or not isinstance(example['expected'], dict)
                or example['expected'].keys() != rubric['fields'].keys()
                or any(type(v) is not bool for v in example['expected'].values())):
            raise ValueError('invalid reference case')
        ids.add(example['id'])
    return examples


def require_review(path, golden_digest):
    if not path.is_file():
        raise ValueError('human review required: ' + golden_digest)
    review = _decode(path.read_bytes())
    if (review.get('golden_set_digest') != golden_digest or review.get('approved') is not True
            or not all(isinstance(review.get(k), str) and review[k].strip() for k in ('reviewer', 'reviewed_at'))):
        raise ValueError('missing or stale human review')
    return review


class BlindJudge:
    def __init__(self, transport, rubric, before, golden_digest):
        self.transport = transport
        self.rubric = rubric
        self.before = before
        self.identity = deepcopy(transport.identity)
        if not all(self.identity.get(k) for k in ('provider', 'model', 'executor', 'response_model')):
            raise ValueError('judge identity missing')
        self.fingerprint = dict(
            judge=deepcopy(self.identity), golden_set_digest=golden_digest,
            rubric_digest=digest(rubric), policy_digest=digest(calibration.POLICY),
            judge_prompt_digest=digest([judges.SYSTEM_PROMPT, self.prompt('PLAYER', 'TARGET')]),
            implementation_digest=digest([sha256(Path(module).read_bytes()).hexdigest() for module in
                                          (__file__, judges.__file__, calibration.__file__)]))

    def prompt(self, player, text):
        return judges.blind_prompt(self.rubric, player=player, text=text, before=self.before)

    def extract(self, player, text):
        if self.identity != self.transport.identity:
            raise ValueError('judge identity changed')
        raw = self.transport.extract(judges.SYSTEM_PROMPT, self.prompt(player, text))
        if self.identity != self.transport.identity:
            raise ValueError('judge identity changed')
        return judges.validate_result(self.rubric, text, raw)

    def run(self, directory, assessment_id, examples, review_path, targets, *, baseline=None):
        """Always recalibrate. No caller-supplied flag can authorize a failed judge."""
        target = directory / _identifier(assessment_id)
        if (target / 'blind').exists():
            raise FileExistsError(target)
        golden_digest = digest(examples)
        if golden_digest != self.fingerprint['golden_set_digest']:
            raise ValueError('golden set changed')
        review = require_review(review_path, golden_digest)
        if ('rubric_digest' in review or self.rubric['version'] >= 2) and review.get('rubric_digest') != self.fingerprint['rubric_digest']:
            raise ValueError('missing or stale rubric review')
        if baseline is not None and (baseline['fingerprint']['golden_set_digest'] != golden_digest
                                     or baseline['passed'] is not True):
            raise ValueError('incompatible calibration baseline')
        checkpoint = directory / ('.pending-' + assessment_id)
        checkpoint.mkdir(mode=0o700, exist_ok=True)
        _directory(checkpoint)
        pin = dict(fingerprint=self.fingerprint, review=review, baseline=digest(baseline),
                   targets=digest(targets))
        config = checkpoint / 'config.json'
        if not config.exists():
            _write(config, [pin])
        if _decode(_read(config)) != pin:
            raise ValueError('cannot resume with a changed calibration or cohort')

        def once(stage, index, player, text):
            folder = checkpoint / f'{stage}-{index:03d}'
            if not folder.exists():
                value = self.extract(player, text)
                with _stage(folder) as tmp:
                    _write(tmp / 'result.json', [dict(input=digest([player, text]), result=value)])
            _directory(folder)
            value = _decode(_read(folder / 'result.json'))
            if value['input'] != digest([player, text]):
                raise ValueError('checkpoint input mismatch')
            return value['result']

        results = {row['id']: once('calibration', i, row['player'], row['text']) for i, row in enumerate(examples)}
        report = calibration.calibrate(examples, results, fields=list(self.rubric['fields']), baseline=baseline)
        report.update(fingerprint=self.fingerprint, review=review, results=results,
                      baseline_digest=digest(baseline) if baseline is not None else None)
        if target.exists():
            _directory(target)
            if _decode(_read(target / 'calibration.json')) != report:
                raise ValueError('changed calibration report')
        else:
            with _stage(target) as stage:
                _write(stage / 'calibration.json', [report])
        if not report['passed']:
            return report, None
        # Keep the join key local. Neither the expected facts nor the ledger
        # are visible to the extractor, even for calibration examples.
        outputs = []
        for i, (key, player, text) in enumerate(targets):
            outputs.append(dict(key=key, evidence_digest=digest([player, text]),
                                result=once('target', i, player, text)))
        with _stage(target / 'blind') as stage:
            _write(stage / 'extractions.jsonl', outputs)
        frozen = _records((target / 'blind/extractions.jsonl').read_bytes())
        return report, frozen
