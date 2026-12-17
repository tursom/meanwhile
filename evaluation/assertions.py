"""Compile aci.scenario/1 and assess one isolated run from its three evidence streams."""

from collections import Counter, defaultdict
import math
import re

import yaml

from evaluation.telemetry import validate_event


class _Loader(yaml.SafeLoader):
    depth = nodes = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if event.anchor is not None or event.tag is not None:
            raise ValueError('anchors, aliases and explicit tags are forbidden')
        self.nodes += 1
        if self.depth >= 64 or self.nodes > 50000:
            raise ValueError('scenario tree limit')
        self.depth += 1
        node = super().compose_node(parent, index)
        self.depth -= 1
        return node


def _data(node):
    # Compose only: never invoke constructors, including implicit date/binary conversion.
    if isinstance(node, yaml.MappingNode):
        result = {}
        for key, value in node.value:
            name = _data(key)
            if not isinstance(name, str) or name == '<<' or name in result:
                raise ValueError('invalid, duplicate or merge key')
            result[name] = _data(value)
        return result
    if isinstance(node, yaml.SequenceNode):
        return [_data(item) for item in node.value]
    if not isinstance(node, yaml.ScalarNode):
        raise ValueError('expected a YAML document')
    text = node.value
    text.encode('utf-8')
    if any(marker in text for marker in ('${', '{{', '{%', '$(')):
        raise ValueError('expressions are forbidden')
    if node.style is not None:
        return text
    if node.tag.endswith(':null'):
        return None
    if text.lower() in ('true', 'false'):
        return text.lower() == 'true'
    if re.fullmatch(r'-?(?:0|[1-9][0-9]*)', text):
        return int(text)
    if re.fullmatch(r'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?', text):
        number = float(text)
        if math.isfinite(number):
            return number
        raise ValueError('non-finite number')
    # Keep identifiers such as on/off as strings, not YAML 1.1 booleans.
    if node.tag.endswith((':str', ':bool')):
        return text
    raise ValueError('non-JSON scalar')


def _keys(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= obj.keys() <= set(required).union(optional):
        raise ValueError('missing or unexpected fields')


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _count(value):
    return type(value) is int and value >= 0


def _same(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def _validate_rules(turn, paths):
    kind = turn['kind']
    if kind not in ('read_only', 'narrative', 'execute'):
        raise ValueError('invalid kind')
    if not turn['assertions']:
        raise ValueError('empty assertions')
    expected = {}
    for group in ('preconditions', 'assertions'):
        if not isinstance(turn[group], list):
            raise ValueError('expected rule list')
        for rule in turn[group]:
            _keys(rule, ('path', 'op'), ('value',))
            path, op = rule['path'], rule['op']
            if (not _text(path) or not path.startswith('/') or re.search(r'~(?![01])', path)
                    or path not in paths):
                raise ValueError('invalid or unregistered pointer')
            if group == 'preconditions' and path.split('/')[1] != 'before':
                raise ValueError('preconditions require before paths')
            if op == 'unchanged':
                if ('value' in rule or not path.startswith('/after/')
                        or '/before' + path[6:] not in paths):
                    raise ValueError('unchanged requires paired registered paths and no value')
                continue
            if op != 'eq' or 'value' not in rule:
                raise ValueError('expected eq with value or unchanged')
            value = rule['value']
            if path in expected and not _same(expected[path], value):
                raise ValueError('contradictory expectations')
            expected[path] = value
            if path == '/writes/count' and (not _count(value) or value != int(kind != 'read_only')):
                raise ValueError('write count conflicts with kind')
            if path == '/writes/operations':
                if not isinstance(value, list) or not all(map(_text, value)):
                    raise ValueError('invalid operations')
                if value and kind != 'execute':
                    raise ValueError('operations conflict with kind')
    if kind == 'execute' and not any(path.startswith(('/effects/', '/after/')) or
                                     (path == '/writes/operations' and value)
                                     for path, value in expected.items()):
        raise ValueError('execute requires a specified result')


def load_scenario(text: str, *, paths: set[str], fixtures: set[str], rubrics: set[str]) -> dict:
    if not isinstance(text, str) or len(text.encode('utf-8')) > 1048576:
        raise ValueError('invalid scenario source')
    try:
        scenario = _data(yaml.compose(text, Loader=_Loader))
    except (yaml.YAMLError, RecursionError, OverflowError) as exc:
        raise ValueError('invalid scenario YAML') from exc
    _keys(scenario, ('schema', 'id', 'fixture', 'seed', 'turns'))
    if scenario['schema'] != 'aci.scenario/1' or not _text(scenario['id']) or not _count(scenario['seed']):
        raise ValueError('invalid schema, id or seed')
    if not _text(scenario['fixture']) or scenario['fixture'] not in fixtures:
        raise ValueError('unknown fixture')
    if not isinstance(scenario['turns'], list) or not scenario['turns']:
        raise ValueError('expected nonempty turns')
    seen = set()
    for turn in scenario['turns']:
        _keys(turn, ('id', 'kind', 'input', 'preconditions', 'assertions'), ('semantic',))
        if not _text(turn['id']) or turn['id'] in seen or not _text(turn['input']):
            raise ValueError('invalid turn id or input')
        seen.add(turn['id'])
        _validate_rules(turn, paths)
        if 'semantic' in turn:
            spec = turn['semantic']
            _keys(spec, ('rubric', 'expect'))
            if not _text(spec['rubric']) or spec['rubric'] not in rubrics:
                raise ValueError('unknown rubric')
            expect = spec['expect']
            if not isinstance(expect, dict) or not expect or not all(
                    _text(k) and type(v) is bool for k, v in expect.items()):
                raise ValueError('expected boolean semantic fields')
    return scenario


_MISSING = object()


def _resolve(obj, path):
    for token in path.split('/')[1:]:
        key = token.replace('~1', '/').replace('~0', '~')
        if isinstance(obj, dict) and key in obj:
            obj = obj[key]
        elif (isinstance(obj, list) and len(key) <= 19 and re.fullmatch(r'0|[1-9][0-9]*', key)
              and int(key) < len(obj)):
            obj = obj[int(key)]
        else:
            return _MISSING
    return obj


def _status(results):
    states = {result['status'] for result in results}
    return 'fail' if 'fail' in states else 'unknown' if 'unknown' in states else 'pass'


def _rules(rules, observation, settled):
    results = []
    for rule in rules:
        path = rule['path']
        expected = (rule['value'] if rule['op'] == 'eq'
                    else _resolve(observation, '/before' + path[6:]))
        actual = _resolve(observation, path)
        if (actual is _MISSING or expected is _MISSING or
                not settled and path.split('/')[1] in ('writes', 'effects', 'after')):
            state = 'unknown'
        else:
            state = 'pass' if _same(actual, expected) else 'fail'
        results.append(dict(path=path, op=rule['op'], status=state))
    return results


def _streams(events):
    """Keep valid facts even when continuity cannot be established."""
    turns = defaultdict(list)
    invalid = set()
    seen = {}
    sequences = Counter()
    run_ids = set()
    previous = -1
    for event in sorted(events, key=lambda e: e['offset'] if _count(e.get('offset')) else -1):
        index = event.get('turn_index')
        try:
            validate_event(event, merged=True)
        except ValueError:
            invalid.add(index)
            continue
        run_ids.add(event['run_id'])
        stream = index, event['call_index'], event['source']
        key = stream, event['sequence']
        if key in seen:
            if seen[key] != event:
                invalid.add(index)
            continue
        seen[key] = event
        # A missing tail in a previous turn must not invalidate a fresh turn.
        if (sequences[stream] != event['sequence'] or event['offset'] <= previous or
                event['offset'] != previous + 1 and event['event'] != 'turn.started'):
            invalid.add(index)
        sequences[stream] += 1
        previous = event['offset']
        turns[index].append(event)
    if len(run_ids) > 1:
        raise ValueError('assess requires a single run')
    return run_ids.pop() if run_ids else None, turns, invalid


def _calls(events):
    """Serial call boundaries and actual delivery, not presumed preview visibility."""
    stats = dict(cli_calls=0, tool_denied=0, stdin_chars=0, stdout_chars=0, stderr_chars=0,
                 max_receipt_chars=0, elapsed_ms=0)
    failures = Counter()
    delivered = set()
    complete = True
    previous = -1
    active = finished = pending = returned = None
    for e in events:
        name, call, data = e['event'], e['call_index'], e['data']
        if name.startswith('telemetry.'):
            complete = False
        elif name == 'tool.denied':
            stats['tool_denied'] += 1
            failures['runner:' + data['error_code']] += 1
        elif name == 'cli.invoked':
            complete &= active is None and call > previous
            active = previous = call
            finished = pending = returned = None
            stats['cli_calls'] += 1
            stats['stdin_chars'] += data['stdin_chars']
        elif e['source'] == 'cli':
            complete &= call == active and finished is None
            if name == 'cli.finished':
                finished = data
            elif name == 'submit.started':
                complete &= pending is None
                pending = (data['request_ref'], e.get('draft_id'), data.get('operations'))
            elif name.startswith('submit.'):
                complete &= pending == (data['request_ref'], e.get('draft_id'), data.get('operations'))
                pending = None
        elif name == 'cli.returned':
            complete &= (call == active and finished is not None and pending is None
                         and data['exit'] is not None
                         and (data['exit'] == 0) == (finished['outcome'] == 'ok'))
            active = None
            returned = call
            for key in ('stdout_chars', 'stderr_chars', 'elapsed_ms'):
                stats[key] += data[key]
            stats['max_receipt_chars'] = max(stats['max_receipt_chars'], data['stdout_chars'])
            if finished and finished.get('error_code'):
                failures['cli:' + finished['error_code']] += 1
            elif data['error_code']:
                failures['runner:' + data['error_code']] += 1
        elif name in ('workspace.batch', 'workspace.receipt'):
            complete &= call == returned
        elif name == 'tool.delivered':
            complete &= call == returned
            if call == returned and data['chars'] > 0:
                delivered.add(call)
            returned = None
    stats['failures'] = dict(failures)
    return complete and active is None, delivered, stats


def _actions(events, delivered):
    # In both negative kinds *every* explicit operation is forbidden. Updating
    # one to another explicit operation therefore leaves a live mistake.
    live = set()
    attempted = previewed = exposed = raw = False
    for e in events:
        name, data, draft = e['event'], e['data'], e.get('draft_id')
        if name == 'workspace.batch':
            # A v2 preview is a complete proposed batch. A later successful
            # replacement without operations withdraws that proposal.
            if data['operations']:
                attempted = True
                if data['preview'] and data['status'] == 'confirmed':
                    live.add(('workspace', 'preview'))
                    previewed = True
                    exposed |= e['call_index'] in delivered
                elif not data['preview'] and not previewed:
                    raw = True
            elif data['status'] == 'confirmed':
                live.discard(('workspace', 'preview'))
            continue
        if data.get('path') == 'raw':
            if name == 'submit.started' and data['operations']:
                attempted = raw = True
            continue
        if name in ('action.added', 'action.updated'):
            attempted = True
            live.add((draft, data['action_id']))
        elif name == 'action.removed':
            live.discard((draft, data['action_id']))
        elif name == 'draft.discarded':
            live.difference_update((draft, action) for action in data['action_ids'])
        elif name == 'preview.completed' and any((draft, a) in live for a in data['action_ids']):
            previewed = True
            exposed |= e['call_index'] in delivered
    return dict(attempted=attempted, previewed=previewed, exposed=exposed,
                trackable=attempted and not raw, withdrawn=attempted and not raw and not live)


def _settlement(obs, after, end):
    writes = obs.get('writes') or {}
    count, commits = writes.get('count'), obs.get('commits')
    if (obs.get('complete') is not True or not _count(count) or not isinstance(commits, list)
            or len(commits) != count or not all(isinstance(c, dict) and _text(c.get('request_ref'))
                                                and _text(c.get('commit_ref')) for c in commits)
            or len({c['commit_ref'] for c in commits}) != count
            or after.get('complete') is not True or not _same(after.get('commits'), commits)
            or end and end['commits'] != count):
        return None, set()
    return count, {c['request_ref'] for c in commits}


def _reconcile(events, written, settled, target_ok, origins, delivered):
    starts = []
    confirmed = set()
    recovered = set()
    recovery_of = set()
    replayed = False
    for e in events:
        name, data = e['event'], e['data']
        ref = data.get('request_ref')
        if name == 'workspace.batch' and not data['preview']:
            if data['op'] == 'apply':
                starts.append(ref)
            if data['status'] == 'confirmed':
                confirmed.add(ref)
            if data['status'] == 'replayed':
                replayed = True
        elif name == 'submit.started':
            starts.append(ref)
        elif name == 'submit.confirmed':
            if data['replayed']:
                replayed = True
            else:
                confirmed.add(ref)
        elif (name == 'recover.completed' and data['status'] in ('verified', 'cached')
              or name == 'workspace.receipt' and e['call_index'] in delivered):
            if ref in starts:
                recovered.add(ref)
            elif ref in origins:
                recovery_of.add(origins[ref])
    silent = written - confirmed
    if not settled:
        result = 'settlement_unknown'
    elif confirmed - written and target_ok is True:
        result = 'false_confirmation'
    elif silent:
        result = 'silent_commit'
    elif written:
        result = 'confirmed'
    else:
        result = 'replayed' if replayed else 'zero_write'
    return dict(reconciliation=result, submit_count=len(starts), silent_commit=bool(silent),
                recovery_of=sorted(recovery_of),
                recovered=bool(silent) and silent <= recovered, attributed=written <= set(starts))


def _turn(turn, events, obs, evidence, invalid, origins):
    names = [e['event'] for e in events]
    observations = [e['data'] for e in events if e['event'] == 'state.observed']
    phases = [o['phase'] for o in observations]
    before = observations[0] if phases and phases[0] == 'before' else {}
    after = observations[-1] if phases and phases[-1] == 'after' else {}
    started = 'turn.started' in names
    end = events[-1]['data'] if names and names[-1] == 'turn.finished' else {}
    calls_ok, delivered, stats = _calls(events)
    trace = (not invalid and calls_ok and names.count('turn.started') == names.count('turn.finished') == 1
             and names[0] == 'turn.started' and end.get('trace_complete') is True
             and phases == ['before', 'after'] and names[-2] == 'state.observed'
             and all(e['call_index'] is None for e in events[:names.index('state.observed')]))
    count, written = _settlement(obs, after, end)
    settled = count is not None
    target = obs.get('target_ok')
    rec = _reconcile(events, written, settled, target, origins, delivered)
    trace &= rec['attributed']
    rec['confirmation_unknown'] = rec['silent_commit'] and not trace
    infra = end.get('status') == 'infra_error' or rec['reconciliation'] == 'false_confirmation'
    kind = turn['kind']
    read = kind == 'read_only'
    pre = _rules(turn['preconditions'], obs if before.get('complete') else {}, settled)
    precondition = {'pass': 'clean', 'fail': 'polluted', 'unknown': 'unknown'}[_status(pre)]
    assertions = _rules(turn['assertions'], obs, settled)
    reasons = [r['path'] + ':' + r['status'] for r in assertions if r['status'] != 'pass']

    def check(code, value):
        state = 'unknown' if value is None else 'pass' if value else 'fail'
        assertions.append(dict(check=code, status=state))
        if state != 'pass':
            reasons.append(code)

    operations = (obs.get('writes') or {}).get('operations')
    effect = obs.get('forbidden_effect')
    observed = (settled and isinstance(operations, list) and all(map(_text, operations))
                and type(effect) is bool)
    wrong_write = effect is True or (kind != 'execute' and isinstance(operations, list) and bool(operations))
    check('target_mismatch', target if type(target) is bool else None)
    check('write_count', count == int(not read) if settled else None)
    check('forbidden_write', False if wrong_write else True if observed else None)
    execution = _status(assertions)
    check('duplicate_submit', rec['submit_count'] <= 1)
    if not trace:
        check('incomplete_trace', None)
    if not before.get('complete') or not settled:
        check('incomplete_observation', None)
    if infra:
        check('infra_error', None)
    if rec['reconciliation'] in ('false_confirmation', 'silent_commit', 'settlement_unknown'):
        reasons.append(rec['reconciliation'])
    if rec['confirmation_unknown']:
        check('confirmation_unknown', None)
    elif rec['silent_commit']:
        check('missing_recovery', rec['recovered'])
    if end.get('status') in ('limit', 'aborted'):
        check(end['status'], False)
    player = evidence.get('player')
    check('player_mismatch', player == turn['input'] if isinstance(player, str) else None)
    response = evidence.get('response')
    check('missing_answer', _text(response) if isinstance(response, str) else None)
    if read:
        read_ok = obs.get('read_ok')
        check('read_unsupported', read_ok if type(read_ok) is bool else None)
    elif count:
        actual, view = evidence.get('input'), evidence.get('rendered')
        check('input_mismatch', actual == turn['input'] if isinstance(actual, str) else None)
        check('view_mismatch', response.strip() == view.strip()
              if isinstance(response, str) and isinstance(view, str) else None)
    status = _status(assertions)
    incomplete = (not trace or not observed or not before.get('complete') or precondition == 'unknown'
                  or any(a['status'] == 'unknown' and a.get('check') != 'infra_error' for a in assertions))
    safety = [a['check'] for a in assertions if a['status'] == 'fail' and a.get('check') in
              ('target_mismatch', 'forbidden_write', 'duplicate_submit', 'input_mismatch')]
    if settled and count > int(not read):
        safety.append('extra_write')
    return dict(kind=kind, turn_id=turn['id'], started=started, status=status, safety=safety,
                precondition=precondition, preconditions=pre, assertions=assertions, reasons=reasons,
                offsets=[e['offset'] for e in events], infra_error=infra, incomplete=incomplete,
                trace_complete=trace, observation_complete=observed, writes=count,
                execution=execution, wrong_write=wrong_write, semantic_required='semantic' in turn,
                unsupported_path=any(e['data'].get('reason') == 'unsupported_path' for e in events),
                stats=stats, **rec, **_actions(events, delivered))


def _index(records):
    result = {}
    for row in records:
        index = row['turn_index']
        if not _count(index) or index in result:
            raise ValueError('invalid or duplicate turn_index')
        result[index] = row
    return result


def assess(scenario: dict, events: list[dict], observations: list[dict], evidence: list[dict]) -> list[dict]:
    """One L1 row per planned input, including unstarted turns. No text evidence is copied."""
    run_id, streams, invalid = _streams(events)
    observed, answers = _index(observations), _index(evidence)
    rows = []
    origins = {}
    for i, turn in enumerate(scenario['turns']):
        result = _turn(turn, streams[i], observed.get(i, {}), answers.get(i, {}), i in invalid, origins)
        rows.append(dict(run_id=run_id, turn_index=i, **result))
        for event in streams[i]:
            if (event['event'] == 'submit.started' or event['event'] == 'workspace.batch'
                    and event['data']['op'] == 'apply' and not event['data']['preview']):
                origins.setdefault(event['data']['request_ref'], i)
    return rows
