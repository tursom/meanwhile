"""One isolated experiment. No inference is initiated by this module."""

from hashlib import sha256
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import yaml

from evaluation.archive import load, save_assessment, seal
from evaluation.runner import Runner
from evaluation.telemetry import validate_event
from meanwhile.server import testing_cli as cli
from meanwhile.server.testing_story import BLUEPRINT, ROOT, client
from .adapter import Observer, SCENARIOS, assessment_events, isolated, scenario


TRANSFER_CASES = ('ask', 'offer', 'hesitate', 'negation', 'deliver')
TRANSFER_SEEDS = (19, 41, 73, 101, 137, 173, 211, 251, 293, 337)
RUNTIME = 'meanwhile-v2'
PINS = ('runtime', 'templates_digest', 'client_digest', 'harness_digest', 'runtime_digest')


def transfer_plan():
    """Pair by world seed; rotate execution order to balance position effects."""
    for i, seed in enumerate(TRANSFER_SEEDS):
        start = i % len(TRANSFER_CASES)
        for name in TRANSFER_CASES[start:] + TRANSFER_CASES[:start]:
            yield name, seed


def matches_baseline(manifest, config):
    """Verify the frozen historical cohort or one pinned v2 batch, entirely offline."""
    pins = config.get('pins', {})
    if 'runtime' not in pins:
        return ('runtime' not in manifest and manifest.get('git') == '55e36a89b81fcf32d9782378bd66cadd01a1be5e'
                and manifest.get('git_dirty') is False)
    return (pins.get('runtime') == RUNTIME and set(pins) == set(PINS)
            and all(re.fullmatch('[0-9a-f]{64}', pins[k]) for k in PINS if k != 'runtime')
            and all(manifest.get(k) == v for k, v in pins.items())
            and manifest['target_ref'] == 'v2-main' and manifest['contrast'] == 'transfer-v1'
            and config['plan'] == [list(k) for k in transfer_plan()] and manifest['requested_model'] == config['model']
            and manifest['executor'] == 'pi-rpc' and manifest['response_model'] == manifest['model']
            and f"{manifest['provider']}/{manifest['model']}" == config['model'])


def scenario_source(name, seed=None):
    if name not in ('give', 'kitchen', 'inspect', *TRANSFER_CASES):
        raise ValueError('unknown scenario')
    text = (SCENARIOS / f'{name}.yaml').read_text(encoding='utf-8')
    if seed is None:
        return text
    if name not in TRANSFER_CASES or type(seed) is not int or seed not in TRANSFER_SEEDS:
        raise ValueError('invalid paired seed')
    case = scenario(text)
    case['seed'] = seed
    return yaml.safe_dump(case, allow_unicode=True, sort_keys=False)


def digest(*files):
    h = sha256()
    for path in sorted(files):
        h.update(path.relative_to(ROOT).as_posix().encode() + b'\0')
        h.update(sha256(path.read_bytes()).digest())
    return h.hexdigest()


def metadata(run_id, text, model, fault):
    import meanwhile_v2

    root = ROOT
    scripts = [BLUEPRINT, *SCENARIOS.glob('*.yaml'), *root.joinpath('tools').glob('evaluation_pi.*'),
               *root.joinpath('tools').glob('guidance*.*'), *root.joinpath('meanwhile/server').glob('testing*.py'),
               *(p for p in root.joinpath('evaluation').rglob('*.py') if not p.name.startswith('test_'))]
    native = Path(meanwhile_v2.__file__)
    if native.suffix == '.py':
        native = Path(meanwhile_v2.meanwhile_v2.__file__)
    sources = {p for pattern in ('*/*/blueprint.yaml', '*/*/blueprint.mw', '*/*/pack.toml')
               for p in root.joinpath('packs').glob(pattern)}
    for manifest in root.joinpath('packs').glob('*/*/pack.toml'):
        sources.update(manifest.parent.glob('*.mw'))
    runtime = digest(*sources,
                     *(p for p in root.joinpath('meanwhile').rglob('*.py') if 'tests' not in p.parts))
    return dict(run_id=run_id, requested_model=model, scenario_yaml=text,
                scenario_digest=sha256(text.encode()).hexdigest(), client_digest=sha256(client().read_bytes()).hexdigest(),
                templates_digest=digest(*(p for p in (root / 'meanwhile/contracts/guidance/story').rglob('*')
                                          if p.is_file() and p.suffix in ('.md', '.yaml', '.json'))),
                harness_digest=digest(*scripts), runtime=RUNTIME, client='mw',
                runtime_digest=sha256(runtime.encode() + native.read_bytes()).hexdigest(),
                target_ref='v2-main', reset='none', view_policy='trim_outer',
                fault='lost' if fault else None, limit=cli.LIMIT)


def _turn(subject, executor, observer, index, turn):
    runner = executor.runner
    start = len(executor.trace)
    runner.emit('turn.started', {'session_index': 0}, turn_index=index)

    def observed(phase, commits):
        runner.emit('state.observed', dict(phase=phase, observation_ref=f'o{index}',
                    complete=commits is not None, commits=commits), source='observer', turn_index=index)

    def execute(command, timeout=20):
        if len(executor.trace) - start >= cli.LIMIT:
            raise OverflowError
        return executor.execute(index, command, timeout)

    status, response = 'infra_error', None
    observation = dict(turn_index=index, complete=False, commits=None, writes={'count': None})
    evidence = dict(turn_index=index, player=turn['input'], response=None)
    before_recorded = observer_read = False
    try:
        observer.start()
        observed('before', [])
        before_recorded = True
        try:
            response = subject.answer(turn['input'], execute, executor.delivered)
            status = 'limit' if response is None else ('answered' if response.strip() else 'aborted')
        except OverflowError:
            status = 'limit'
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            status = 'infra_error'
        calls = executor.trace[start:]
        if any(row['error_code'] in ('TIMEOUT', 'IO_ERROR', 'FILTERED') for row in calls):
            status = 'infra_error'
        observer_read = True
        observation, evidence = observer.finish(index, turn, response, index in executor.read_turns)
        if any(row['error_code'] == 'TIMEOUT' for row in calls):
            observation['complete'] = False
            observation['commits'] = observation['writes']['count'] = None
    except (OSError, AssertionError):
        # The disposable HTTP fixture reports a non-200 read as AssertionError.
        # Do not turn model/driver assertions into a successful test.
        if before_recorded and not observer_read:
            raise
        status = 'infra_error'
        evidence['response'] = response
        if not before_recorded:
            observed('before', None)
    finally:
        observed('after', observation['commits'])
        runner.emit('turn.finished', dict(status=status, commits=observation['writes']['count'],
                    evidence_ref=f'e{index}' if response else None, trace_complete=runner.complete(index)),
                    turn_index=index)
    return observation, evidence, status


def record(root: Path, name: str, subject, *, model=None, lose_first=False, seed=None):
    """The subject receives only one player input and restricted tool callbacks."""
    text = scenario_source(name, seed)
    case = scenario(text)
    run_id = uuid4().hex
    manifest = metadata(run_id, text, model, lose_first)
    if name in TRANSFER_CASES:
        manifest.update(contrast='transfer-v1', paired_seeds=TRANSFER_SEEDS,
                        template_digest=digest(SCENARIOS / f'{name}.yaml'))
    observations, evidence = [], []
    with isolated(case, lose_first=lose_first) as service, TemporaryDirectory() as tmp:
        executor = cli.Executor(Path(tmp), service)
        runner = executor.runner = Runner(run_id, client(), executor.cwd, executor.env)
        observer = Observer(service, runner, case)
        executor.record_calls = observer.record_calls
        runner.emit('run.started', {'planned_turns': len(case['turns'])})
        for i, turn in enumerate(case['turns']):
            obs, ev, status = _turn(subject, executor, observer, i, turn)
            observations.append(obs)
            evidence.append(ev)
            if status != 'answered':
                break
        runner.emit('run.finished', {'finished_turns': len(evidence)})
    manifest.update({k: subject.identity.get(k) for k in ('provider', 'model', 'response_model', 'executor')})
    manifest.update(seed=case['seed'], scenario=case['id'])
    return seal(root, manifest, runner.events, observations, evidence)


def replay(run: Path, assessment_id: str):
    from evaluation.assertions import assess
    from evaluation.metrics import summarize

    manifest, events, observations, evidence = load(run)
    text = manifest['scenario_yaml']
    if sha256(text.encode()).hexdigest() != manifest['scenario_digest']:
        raise ValueError('scenario digest mismatch')
    for offset, event in enumerate(events):
        validate_event(event, merged=True)
        if event['run_id'] != manifest['run_id'] or event['offset'] != offset:
            raise ValueError('invalid event stream')
    projected = assessment_events(events) if manifest.get('client') == 'mw' else events
    rows = assess(scenario(text), projected, observations, evidence)
    if projected is not events:
        for row in rows:
            row['offsets'] = [e['offset'] for e in events if e['turn_index'] == row['turn_index']]
    summary = summarize(rows)
    lib = ROOT / 'evaluation'
    summary.update(level='L1', sources_sha256=manifest['sources_sha256'],
                   assertion_digest=digest(lib / 'assertions.py', lib / 'metrics.py', lib / 'story/adapter.py'))
    save_assessment(run, assessment_id, rows, summary)
    return rows, summary
