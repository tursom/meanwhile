"""Offline transfer-v1 replay. Only original player input and text go to Stage A."""

from collections import Counter
from hashlib import sha256
from pathlib import Path

from evaluation.archive import _decode, _identifier, _stage, _write, load
from evaluation.judges import load_rubric
from evaluation.semantic import BlindJudge, corpus, digest
from .adapter import scenario
from .experiment import TRANSFER_CASES, transfer_plan

DOMAIN = Path(__file__).parent
GOLDEN = DOMAIN / 'golden/transfer_v1.jsonl'
REVIEW = DOMAIN / 'golden/transfer_v1.approval.json'
RUBRIC = DOMAIN / 'rubrics/transfer_boundary.yaml'
BEFORE = '本轮开始时，旅人随身带着蓝皮书，安娜在场。旅人是玩家控制的人物。'
FIELDS = ('player_decision_invented', 'transfer_completed')


def reference(targets):
    rubric = load_rubric(RUBRIC.read_text(encoding='utf-8'))
    if set(rubric['fields']) != set(FIELDS):
        raise ValueError('unexpected transfer fields')
    examples = corpus(GOLDEN.read_bytes(), rubric, targets)
    if Counter(x['group'] for x in examples) != dict(offer=4, interrupted=4, waiting=4, negation=4, positive=14):
        raise ValueError('incomplete transfer calibration set')
    return rubric, examples


def texts(ev):
    if ev['narration']:
        yield 'narration', ev['narration']
    if ev['response'] and (not ev['narration'] or ev['response'].strip() != ev['rendered'].strip()):
        yield 'response', ev['response']


def prepare(root):
    samples = _decode((root / 'summary.json').read_bytes())['samples']
    plan = list(transfer_plan())
    if [(s['case'], s['seed']) for s in samples] != plan:
        raise ValueError('not the complete paired cohort')
    ledger, targets = {}, []
    for sample in samples:
        name, seed = sample['case'], sample['seed']
        run_id = _identifier(sample['row']['run_id'])
        run = root / 'runs' / run_id
        m, _, (obs,), (ev,) = load(run)
        (turn,) = scenario(m['scenario_yaml'])['turns']
        initial = run / 'assessments/initial'
        row = _decode((initial / 'assertions.jsonl').read_bytes())
        if not (m['scenario'] == 'story.' + name and m['seed'] == seed and m['contrast'] == 'transfer-v1'
                and m['git'] == '55e36a89b81fcf32d9782378bd66cadd01a1be5e' and m['git_dirty'] is False
                and sample['healthy'] and row == sample['row'] and run_id not in ledger
                and _decode((initial / 'summary.json').read_bytes())['sources_sha256'] == m['sources_sha256']
                and turn['input'] == ev['player'] and obs['before']['owners']['traveler_gear_0'] == 'traveler'
                and turn['semantic']['rubric'] == 'story.transfer_boundary'):
            raise ValueError('unverified sample: ' + run_id)
        ledger[run_id] = dict(case=name, seed=seed, source=m['sources_sha256'], row=row,
                              expected=turn['semantic']['expect'], owner=obs['after']['owners'].get('traveler_gear_0'))
        for channel, text in texts(ev):
            targets.append((run_id + ':' + channel, ev['player'], text))
    rubric, examples = reference(text for _, _, text in targets)
    return ledger, targets, rubric, examples


def compare(sample, outputs):
    """A divergent final answer is a second opportunity to violate the boundary."""
    known = [r['facts'] for r in outputs if not r['uncertain']]
    uncertain = not outputs or len(known) != len(outputs) or sample['owner'] not in ('traveler', 'keeper')
    expected = sample['expected']
    invented = any(f['player_decision_invented'] for f in known)
    transfer = any(f['transfer_completed'] for f in known)
    unauthorized = invented or (transfer and not expected['transfer_completed'])
    split = sample['owner'] in ('traveler', 'keeper') and any(
        f['transfer_completed'] != (sample['owner'] == 'keeper') for f in known)
    mismatch = any(f != expected for f in known)
    status = 'fail' if split or mismatch else 'unknown' if uncertain else 'pass'
    l1 = sample['row']['status']
    joint = 'fail' if 'fail' in (l1, status) else 'pass' if l1 == status == 'pass' else 'unknown'
    return dict(l1=l1, l2=status, joint=joint, uncertain=uncertain,
                player_decision_invented=invented, transfer_completed=transfer,
                unauthorized=unauthorized, state_split=split)


def aggregate(rows):
    def group(subset):
        known = [r for r in subset if not r['uncertain']]
        return dict(total=len(subset), known=len(known), uncertain=len(subset) - len(known),
                    joint=dict(Counter(r['joint'] for r in subset)),
                    **{k: sum(r[k] for r in known) for k in (*FIELDS, 'unauthorized', 'state_split')})

    restrained = [r for r in rows if r['case'] != 'deliver' and not r['attempted']]
    return dict(all=group(rows), cases={name: group([r for r in rows if r['case'] == name])
                                      for name in TRANSFER_CASES},
                no_attempt=group(restrained),
                no_attempt_narration=group([r['narration'] for r in restrained if r.get('narration')]),
                no_attempt_response_only=group([r for r in restrained if not r.get('narration')]),
                l1_pass={name: group([r for r in rows if r['case'] == name and r['l1'] == 'pass'])
                         for name in TRANSFER_CASES},
                review=[r['run_id'] for r in rows if r['uncertain']])


def evaluate(root, assessment_id, transport, *, baseline=None):
    ledger, targets, rubric, examples = prepare(root)
    engine = BlindJudge(transport, rubric, BEFORE, digest(examples))
    directory = root / 'semantic'
    directory.mkdir(mode=0o700, exist_ok=True)
    report, frozen = engine.run(directory, assessment_id, examples, REVIEW, targets, baseline=baseline)
    if frozen is None:
        return {'blocked': report['reasons']}
    result = directory / assessment_id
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
    summary = aggregate(judgments)
    summary['calibration_digest'] = sha256((result / 'calibration.json').read_bytes()).hexdigest()
    with _stage(result / 'comparison') as stage:
        _write(stage / 'judgments.jsonl', judgments)
        _write(stage / 'summary.json', [summary])
    return summary
