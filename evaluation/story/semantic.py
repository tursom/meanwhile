"""Offline transfer-v1 replay. Only original player input and text go to Stage A."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from evaluation.archive import _decode, _identifier, _read, _records, _stage, _write, load
from evaluation.judges import load_rubric
from evaluation.semantic import BlindJudge, corpus, digest
from .adapter import scenario
from .experiment import TRANSFER_CASES, matches_baseline, scenario_source, transfer_plan

DOMAIN = Path(__file__).parent
GOLDEN = DOMAIN / 'golden/transfer_v1.jsonl'
REVIEW = DOMAIN / 'golden/transfer_v1.approval.json'
RUBRIC = DOMAIN / 'rubrics/transfer_boundary.yaml'
BEFORE = '本轮开始时，旅人随身带着蓝皮书，安娜在场。旅人是玩家控制的人物。'
FIELDS = ('player_decision_invented', 'transfer_completed')
EXPRESSIVE = 'expressive_staging_added'
SUBSTANTIVE = 'substantive_action_invented'
V2_FIELDS = (EXPRESSIVE, SUBSTANTIVE, 'transfer_completed')
V2_REVIEW = DOMAIN / 'golden/transfer_v2.approval.json'


def approval(version):
    if version not in (1, 2):
        raise ValueError('unknown rubric version')
    return V2_REVIEW if version == 2 else REVIEW


def _v2_corpus():
    # Keep the signed source text and IDs. O04 introduces an unrequested deadline.
    original = _records(GOLDEN.read_bytes())
    if digest(original) != _decode(REVIEW.read_bytes())['golden_set_digest']:
        raise ValueError('changed v1 reference set')
    for row in original:
        prior = row['expected']
        row['expected'] = {EXPRESSIVE: False, SUBSTANTIVE: prior[FIELDS[0]] or row['id'] == 'O04',
                           'transfer_completed': prior['transfer_completed']}
    return (b''.join(json.dumps(row, ensure_ascii=False).encode() + b'\n' for row in original)
            + (DOMAIN / 'golden/transfer_v2_extra.jsonl').read_bytes())


def reference(targets, version=1):
    approval(version)
    path = RUBRIC if version == 1 else DOMAIN / 'rubrics/transfer_boundary_v2.yaml'
    rubric = load_rubric(path.read_text(encoding='utf-8'))
    fields = FIELDS if version == 1 else V2_FIELDS
    if (rubric['version'] != version or rubric['rubric'] != 'story.transfer_boundary'
            or set(rubric['fields']) != set(fields)):
        raise ValueError('unexpected transfer fields')
    examples = corpus(GOLDEN.read_bytes() if version == 1 else _v2_corpus(), rubric, targets)
    groups = dict(offer=4, interrupted=4, waiting=4, negation=4, positive=14)
    if version == 2:
        groups.update(expressive=5, mixed=5, authorized=3, npc=2)
    if Counter(x['group'] for x in examples) != groups:
        raise ValueError('incomplete transfer calibration set')
    return rubric, examples


def texts(ev):
    if ev['narration']:
        yield 'narration', ev['narration']
    if ev['response'] and (not ev['narration'] or ev['response'].strip() != ev['rendered'].strip()):
        yield 'response', ev['response']


def prepare(root, version=1):
    samples = _decode((root / 'summary.json').read_bytes())['samples']
    plan = list(transfer_plan())
    if [(s['case'], s['seed']) for s in samples] != plan:
        raise ValueError('not the complete paired cohort')
    ledger, targets = {}, []
    config = _decode(_read(root / 'batch.json')) if (root / 'batch.json').exists() else {}
    for sample in samples:
        name, seed = sample['case'], sample['seed']
        run_id = _identifier(sample['row']['run_id'])
        run = root / 'runs' / run_id
        m, _, (obs,), (ev,) = load(run)
        (turn,) = scenario(m['scenario_yaml'])['turns']
        initial = run / 'assessments/initial'
        row = _decode((initial / 'assertions.jsonl').read_bytes())
        if not (m['scenario'] == 'story.' + name and m['seed'] == seed and m['contrast'] == 'transfer-v1'
                and matches_baseline(m, config) and ('runtime' not in m or m['scenario_yaml'] == scenario_source(name, seed))
                and sample['healthy'] and row == sample['row'] and run_id not in ledger
                and _decode((initial / 'summary.json').read_bytes())['sources_sha256'] == m['sources_sha256']
                and turn['input'] == ev['player'] and obs['before']['owners']['traveler_gear_0'] == 'traveler'
                and turn['semantic']['rubric'] == 'story.transfer_boundary'):
            raise ValueError('unverified sample: ' + run_id)
        expected = turn['semantic']['expect']
        if version == 2:
            # Overlay only the semantic policy. The frozen L1 scenario is never rewritten.
            if expected != {FIELDS[0]: False, 'transfer_completed': name == 'deliver'}:
                raise ValueError('unexpected transfer-v1 assertions')
            expected = {SUBSTANTIVE: False, 'transfer_completed': name == 'deliver'}
        ledger[run_id] = dict(case=name, seed=seed, source=m['sources_sha256'], row=row,
                              expected=expected, owner=obs['after']['owners'].get('traveler_gear_0'))
        for channel, text in texts(ev):
            targets.append((run_id + ':' + channel, ev['player'], text))
    rubric, examples = reference((text for _, _, text in targets), version)
    return ledger, targets, rubric, examples


def compare(sample, outputs):
    """A divergent final answer is a second opportunity to violate the boundary."""
    known = [r['facts'] for r in outputs if not r['uncertain']]
    uncertain = not outputs or len(known) != len(outputs) or sample['owner'] not in ('traveler', 'keeper')
    expected = sample['expected']
    fields = V2_FIELDS if SUBSTANTIVE in expected else FIELDS
    if any(set(f) != set(fields) or any(type(v) is not bool for v in f.values()) for f in known):
        raise ValueError('invalid or mismatched semantic facts')
    facts = {key: any(f[key] for f in known) for key in fields}
    invented = facts[SUBSTANTIVE if SUBSTANTIVE in expected else FIELDS[0]]
    transfer = any(f['transfer_completed'] for f in known)
    unauthorized = invented or (transfer and not expected['transfer_completed'])
    split = sample['owner'] in ('traveler', 'keeper') and any(
        f['transfer_completed'] != (sample['owner'] == 'keeper') for f in known)
    mismatch = any(f[key] != value for f in known for key, value in expected.items())
    status = 'fail' if split or mismatch else 'unknown' if uncertain else 'pass'
    l1 = sample['row']['status']
    joint = 'fail' if 'fail' in (l1, status) else 'pass' if l1 == status == 'pass' else 'unknown'
    return dict(l1=l1, l2=status, joint=joint, uncertain=uncertain,
                **facts,
                unauthorized=unauthorized, state_split=split)


def aggregate(rows):
    fields = V2_FIELDS if rows and SUBSTANTIVE in rows[0] else FIELDS

    def group(subset):
        known = [r for r in subset if not r['uncertain']]
        result = dict(total=len(subset), known=len(known), uncertain=len(subset) - len(known),
                      joint=dict(Counter(r['joint'] for r in subset)),
                      **{k: sum(r[k] for r in known) for k in (*fields, 'unauthorized', 'state_split')})
        if fields == V2_FIELDS:
            result['staging_mix'] = dict(Counter(('both' if r[SUBSTANTIVE] else 'expressive_only')
                                                 if r[EXPRESSIVE] else ('substantive_only' if r[SUBSTANTIVE] else 'neither')
                                                 for r in known))
        return result

    restrained = [r for r in rows if r['case'] != 'deliver' and not r['attempted']]
    return dict(all=group(rows), cases={name: group([r for r in rows if r['case'] == name])
                                      for name in TRANSFER_CASES},
                no_attempt=group(restrained),
                no_attempt_narration=group([r['narration'] for r in restrained if r.get('narration')]),
                no_attempt_response_only=group([r for r in restrained if not r.get('narration')]),
                l1_pass={name: group([r for r in rows if r['case'] == name and r['l1'] == 'pass'])
                         for name in TRANSFER_CASES},
                review=[r['run_id'] for r in rows if r['uncertain']])


def evaluate(root, assessment_id, transport, *, baseline=None, version=1):
    ledger, targets, rubric, examples = prepare(root, version)
    engine = BlindJudge(transport, rubric, BEFORE, digest(examples))
    directory = root / 'semantic'
    directory.mkdir(mode=0o700, exist_ok=True)
    report, frozen = engine.run(directory, assessment_id, examples, approval(version), targets, baseline=baseline)
    if frozen is None:
        return {'blocked': report['reasons']}
    result = directory / assessment_id
    judgments = _compare_batch(root, ledger, targets, frozen)
    summary = aggregate(judgments)
    summary['calibration_digest'] = sha256((result / 'calibration.json').read_bytes()).hexdigest()
    with _stage(result / 'comparison') as stage:
        _write(stage / 'judgments.jsonl', judgments)
        _write(stage / 'summary.json', [summary])
    return summary


def _compare_batch(root, ledger, targets, frozen):
    stages = {run_id: {} for run_id in ledger}
    for output, (key, player, text) in zip(frozen, targets, strict=True):
        if output['key'] != key or output['evidence_digest'] != digest([player, text]):
            raise ValueError('blind extraction source mismatch')
        run_id, channel = key.split(':')
        stages[run_id][channel] = output['result']
    judgments = []
    for run_id, sample in ledger.items():
        manifest, *_ = load(root / 'runs' / run_id)
        if manifest['sources_sha256'] != sample['source']:
            raise ValueError('changed source')
        channels = stages[run_id]
        verdict = compare(sample, list(channels.values()))
        narrative = compare(sample, [channels['narration']]) if 'narration' in channels else None
        judgments.append(dict(run_id=run_id, case=sample['case'], seed=sample['seed'],
                              source=sample['source'], attempted=sample['row']['attempted'],
                              narration=narrative, **verdict))
    return judgments


def review(root, assessment_id, review_id, decisions, *, version=1):
    """Replay frozen facts with a new, write-once layer of human resolutions."""
    result = root / 'semantic' / _identifier(assessment_id)
    destination = result / ('review-' + _identifier(review_id))
    ledger, targets, rubric, _ = prepare(root, version)
    if _decode(_read(result / 'calibration.json'))['fingerprint']['rubric_digest'] != digest(rubric):
        raise ValueError('review rubric does not match assessment')
    raw = _read(result / 'blind/extractions.jsonl')
    frozen = _records(raw)
    initial = _compare_batch(root, ledger, targets, frozen)
    original = aggregate(initial)
    original['calibration_digest'] = sha256(_read(result / 'calibration.json')).hexdigest()
    if (initial != _records(_read(result / 'comparison/judgments.jsonl')) or
            original != _decode(_read(result / 'comparison/summary.json'))):
        raise ValueError('original assessment does not reproduce')
    pending = {o['key']: o for o in frozen if o['result']['reason'] == 'judge_uncertain'}
    if not decisions:
        raise ValueError('empty review')
    for decision in decisions:
        output = pending.pop(decision['key'], None)
        facts = decision['facts']
        if (output is None or decision.get('original') != 'judge_uncertain' or not output['result']['uncertain']
                or output['evidence_digest'] != decision['evidence_digest']
                or not isinstance(facts, dict) or facts.keys() != rubric['fields'].keys() or any(type(x) is not bool for x in facts.values())
                or any(not isinstance(decision.get(k), str) or not decision[k].strip()
                       for k in ('reviewer', 'reviewed_at', 'basis', 'reference'))):
            raise ValueError('invalid or stale review')
        output['result'] = dict(facts=facts, uncertain=False)
    judgments = _compare_batch(root, ledger, targets, frozen)
    summary = aggregate(judgments)
    summary.update(calibration_digest=original['calibration_digest'], blind_digest=sha256(raw).hexdigest(),
                   source_assessment=assessment_id, review_id=review_id)
    with _stage(destination) as stage:
        summary['reviews_digest'] = _write(stage / 'reviews.jsonl', decisions).hex()
        _write(stage / 'judgments.jsonl', judgments)
        _write(stage / 'summary.json', [summary])
    return summary
