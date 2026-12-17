"""Content-free telemetry for the blind host. Only finalized Pi messages carry usage."""

from hashlib import sha256
from math import ceil, fsum, isfinite
import re
from time import monotonic


TOKENS = ('input', 'output', 'cacheRead', 'cacheWrite', 'reasoning', 'totalTokens')
STOPS = {'stop', 'toolUse', 'error', 'aborted', 'length', 'deferred'}


def model_id(value):
    if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9._:/+-]{1,160}', value):
        return value
    return None


def fingerprints(root, client):
    """Identify the files actually used, including edits not in a git commit."""
    def digest(paths):
        h = sha256()
        for path in sorted(paths):
            h.update(path.relative_to(root).as_posix().encode() + b'\0')
            h.update(sha256(path.read_bytes()).digest())
        return h.hexdigest()

    return dict(client=sha256(client.read_bytes()).hexdigest(),
                templates=digest(p for p in (root / 'meanwhile/contracts/guidance/story').rglob('*')
                                 if p.is_file() and p.suffix in ('.md', '.yaml', '.json')),
                harness=digest([root / 'evaluation/story/blueprint.yaml', *root.joinpath('tools').glob('guidance*.*'),
                                *root.joinpath('meanwhile/server').glob('testing*.py')]))


def attempt(message, elapsed_ms):
    usage = message.get('usage')
    if not isinstance(usage, dict):
        usage = {}
    tokens = {key: value for key in TOKENS if type(value := usage.get(key)) is int and value >= 0}
    prices = usage.get('cost')
    cost = prices.get('total') if isinstance(prices, dict) else None
    # Pi also emits zero-initialized usage for errors and models without pricing.
    if type(cost) not in (int, float) or cost <= 0 or not isfinite(cost):
        cost = None
    if not any(tokens.values()):
        tokens = {}
    stop = message.get('stopReason')
    return dict(stop=stop if stop in STOPS else 'unknown', elapsed_ms=elapsed_ms,
                provider=model_id(message.get('provider')), model=model_id(message.get('model')),
                response_model=model_id(message.get('responseModel')), tokens=tokens, estimated_usd=cost)


class MessageMeter:
    """One player message; never retain event payloads or tool arguments."""

    def __init__(self, index, clock=monotonic):
        self.clock = clock
        self.start = clock()
        self.row = dict(index=index, attempts=[], retries=0, compactions=0, tool_calls=0,
                        tool_errors=0, tool_ms=0, first_output_ms=None, visible_ms=None,
                        elapsed_ms=None, writes=0, accepted=False, delivery=None)
        self.pending = False
        self.completed = set()

    def elapsed(self):
        return round((self.clock() - self.start) * 1000)

    def tool(self, invoke, *args):
        start = self.elapsed()
        self.row['tool_calls'] += 1
        failed = True
        try:
            result = invoke(*args)
            failed = bool(result['exit'])
            return result
        finally:
            self.row['tool_errors'] += int(failed)
            self.row['tool_ms'] += self.elapsed() - start

    def event(self, event):
        kind = event['type']
        if kind == 'auto_retry_start':
            self.row['retries'] += 1
        elif kind == 'compaction_start':
            self.row['compactions'] += 1
        elif kind == 'message_start' and event['message']['role'] == 'assistant':
            self.pending = True
        elif kind == 'message_update':
            update = event.get('assistantMessageEvent', {})
            if self.row['first_output_ms'] is None and update.get('type') in ('text_delta', 'toolcall_start'):
                self.row['first_output_ms'] = self.elapsed()
        elif kind == 'message_end' and event['message']['role'] == 'assistant':
            message = event['message']
            key = message.get('responseId') or message.get('timestamp')
            if key is not None and key in self.completed and not self.pending:
                return
            if key is not None:
                self.completed.add(key)
            self.pending = False
            self.row['attempts'].append(attempt(message, self.elapsed()))

    def finish(self, answered, writes):
        # Print mode and broken streams may have no token data at all.
        if self.pending:
            self.row['attempts'].append(attempt({}, self.elapsed()))
            self.pending = False
        self.row['writes'] = writes
        self.row['elapsed_ms'] = self.elapsed()
        if answered:
            self.row['delivery'] = self.row['delivery'] or 'answer'
            # The blind host buffers both plain answers and direct views until settlement.
            self.row['visible_ms'] = self.row['elapsed_ms']


def summary(runs):
    """Aggregate all repeats, including incomplete cases. Never average per-case ratios."""
    messages = [row for run in runs for row in run['messages']]
    attempts = [a for row in messages for a in row['attempts']]
    costs = [a['estimated_usd'] for a in attempts if a['estimated_usd'] is not None]
    gaps = sum(row['compactions'] + max(0, row['retries'] + 1 - len(row['attempts'])) for row in messages)
    gaps += sum(not a['tokens'] for a in attempts)
    known = fsum(costs) if costs else None
    complete = bool(costs) and len(costs) == len(attempts) and not gaps
    accepted = [row for row in messages if row['accepted']]
    planned = sum(run['planned_turns'] for run in runs)
    latencies = sorted(row['visible_ms'] for row in messages if row['visible_ms'] is not None)

    def percentile(fraction):
        return latencies[ceil(fraction * len(latencies)) - 1] if latencies else None

    tokens = {}
    coverage = {}
    for key in TOKENS:
        values = [a['tokens'][key] for a in attempts if key in a['tokens']]
        tokens[key] = sum(values) if values else None
        coverage[key] = len(values)
    single = sum(len(row['attempts']) == 1 and not row['retries'] and not row['compactions'] for row in accepted)
    passed = sum(run['passed'] for run in runs)
    return dict(cases=len(runs), passed=passed,
                planned_turns=planned, effective_turns=len(accepted), single_inference_turns=single,
                single_inference_rate=single / planned if planned else None,
                host_calls=sum(run['host_calls'] for run in runs),
                tool_calls=sum(row['tool_calls'] for row in messages),
                tool_errors=sum(row['tool_errors'] for row in messages),
                tool_ms=sum(row['tool_ms'] for row in messages),
                elapsed_ms=sum(row['elapsed_ms'] for row in messages),
                writes=sum(row['writes'] for row in messages),
                retries=sum(row['retries'] for row in messages), observed_attempts=len(attempts),
                tokens=tokens, token_samples=coverage, priced_attempts=len(costs), usage_gaps=gaps,
                cost_source='pi_catalog' if costs else None, cost_status='estimated' if complete else 'unknown',
                known_usd=known, usd_per_effective_turn=known / len(accepted) if complete and accepted else None,
                usd_per_passed_case=known / passed if complete and passed else None,
                delivered_messages=len(latencies), visible_p50_ms=percentile(.5), visible_p95_ms=percentile(.95))
