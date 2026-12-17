"""Strict aci.event/1 validation and recovery of one untrusted CLI shard."""

from dataclasses import dataclass, field
import json
import re
from typing import BinaryIO


SCHEMA = 'aci.event/1'
MAX_LINE = 64 * 1024
MAX_TRACE = 4 * 1024 * 1024
MAX_INVALID = 128
_RUN = re.compile(r'[A-Za-z0-9_-]{1,64}')
_REF = re.compile(r'[0-9a-f]{64}')
_CODE = re.compile(r'[A-Za-z][A-Za-z0-9_.:-]{0,95}')


def check_run_id(value):
    if type(value) is not str or not _RUN.fullmatch(value):
        raise ValueError('invalid run_id')


def _nat(value):
    return type(value) is int and value >= 0


def _positive(value):
    return _nat(value) and value > 0


def _bool(value):
    return type(value) is bool


def _text(value):
    return (type(value) is str and value.isprintable() and bool(value.strip()))


def _code(value):
    return type(value) is str and _CODE.fullmatch(value)


def _request(value):
    return type(value) is str and _REF.fullmatch(value)


def _one(*choices):
    return lambda v: type(v) is str and v in choices


def _list(check):
    return lambda v: type(v) is list and all(check(x) for x in v)


def _nullable(check):
    return lambda v: v is None or check(v)


def _commit(value):
    return (type(value) is dict and value.keys() == {'request_ref', 'commit_ref'}
            and _request(value['request_ref']) and _text(value['commit_ref']))


_ACTION = dict(action_id=_text, operation=_code, action_count=_nat)
_CLI = {
    'draft.created': dict(action_count=_nat),
    'draft.edited': dict(action_count=_nat, field=_one('input', 'text', 'time', 'reply', 'patch')),
    'draft.discarded': dict(action_count=_nat, action_ids=_list(_text)),
    'action.added': _ACTION,
    'action.updated': _ACTION,
    'action.removed': _ACTION,
    'preview.completed': dict(status=_one('reviewed', 'awaiting_reply', 'blocked'),
                              action_ids=_list(_text)),
    'submit.started': dict(request_ref=_request),
    'submit.confirmed': dict(request_ref=_request, replayed=_bool),
    'submit.unknown': dict(request_ref=_request),
    'submit.rejected': dict(request_ref=_request),
    'recover.completed': dict(request_ref=_request, status=_one('verified', 'cached', 'unresolved')),
    'cli.finished': dict(outcome=_one('ok', 'error')),
}
_WARNINGS = {
    'telemetry.missing': _one('missing_file', 'empty_stream', 'unavailable'),
    'telemetry.truncated': _one('missing_lf', 'incomplete_line', 'missing_finished', 'trace_limit',
                                'read_error'),
    'telemetry.invalid': _one('invalid_json', 'invalid_event', 'identity', 'sequence_gap',
                              'sequence_conflict', 'line_too_long', 'after_finished',
                              'exit_mismatch', 'unsupported_path'),
}
_RUNNER = {
    'run.started': dict(planned_turns=_nat),
    'run.finished': dict(finished_turns=_nat),
    'turn.started': dict(session_index=_nat),
    'session.reset': dict(session_index=_nat, phase=_one('between_turns', 'after_preview')),
    'cli.invoked': dict(argv=_list(_text), stdin_chars=_nat),
    'cli.returned': dict(exit=_nullable(_nat), error_code=_nullable(_code), elapsed_ms=_nat,
                         stdout_chars=_nat, stderr_chars=_nat),
    'tool.denied': dict(error_code=_code),
    'tool.delivered': dict(chars=_nat),
    'turn.finished': dict(status=_one('answered', 'limit', 'aborted', 'infra_error'),
                          commits=_nullable(_nat), evidence_ref=_nullable(_text), trace_complete=_bool),
    **{name: dict(reason=check) for name, check in _WARNINGS.items()},
}
_OBSERVER = {
    'state.observed': dict(phase=_one('before', 'after'), observation_ref=_text,
                           complete=_bool, commits=_nullable(_list(_commit))),
    'workspace.batch': dict(request_ref=_request, operations=_list(_one('give', 'prepare', 'other')),
                            op=_one('apply', 'resume'), preview=_bool,
                            status=_one('confirmed', 'replayed', 'unknown', 'suspended', 'rejected')),
    'workspace.receipt': dict(request_ref=_request),
}
_SOURCES = {'runner': _RUNNER, 'observer': _OBSERVER, 'cli': _CLI}
_CALL = {'cli.invoked', 'cli.returned', 'tool.delivered', 'workspace.batch', 'workspace.receipt', *_WARNINGS}
_BASE = {'schema', 'run_id', 'turn_index', 'call_index', 'source', 'sequence', 'event', 'data'}


def validate_event(row: dict, *, merged: bool = False) -> None:
    """Validate one event, including scope. Only merged events carry an offset."""
    if type(row) is not dict or not _BASE <= row.keys() or row['schema'] != SCHEMA:
        raise ValueError('invalid event envelope')
    check_run_id(row['run_id'])
    name, source, data = row['event'], row['source'], row['data']
    if (type(source) is not str or type(name) is not str or type(data) is not dict
            or name not in _SOURCES.get(source, {})):
        raise ValueError('unregistered event')
    turn, call = row['turn_index'], row['call_index']
    if (not _nat(row['sequence'])
            or (turn is not None if name.startswith('run.') else not _nat(turn))
            or (not _nat(call) if source == 'cli' or name in _CALL else call is not None)):
        raise ValueError('invalid event scope or index')

    keys = _BASE.copy()
    if merged:
        keys.add('offset')
        if not _nat(row.get('offset')):
            raise ValueError('invalid offset')
    fields = _SOURCES[source][name].copy()
    if source == 'cli' and name != 'cli.finished':
        if data.get('path') == 'raw':
            if not name.startswith(('preview.', 'submit.', 'recover.')):
                raise ValueError('invalid raw path')
            fields.update(path=_one('raw'), operations=_list(_code))
        else:
            keys.update(('draft_id', 'revision'))
            if not _text(row.get('draft_id')) or not _positive(row.get('revision')):
                raise ValueError('invalid draft')
            if 'path' in data:
                fields['path'] = _one('draft')
    elif name == 'cli.finished' and data.get('outcome') == 'error':
        fields['error_code'] = _code
    elif name in _WARNINGS and 'line' in data:
        fields['line'] = _positive

    if (row.keys() != keys or data.keys() != fields.keys()
            or not all(check(data[key]) for key, check in fields.items())):
        raise ValueError('invalid event fields')
    if name == 'state.observed' and data['complete'] != (data['commits'] is not None):
        raise ValueError('inconsistent observation')
    if name == 'cli.returned' and data['exit'] is None and data['error_code'] is None:
        raise ValueError('missing exit error')
    if name == 'turn.finished' and data['status'] == 'answered' and data['evidence_ref'] is None:
        raise ValueError('inconsistent answer reference')


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key')
    return obj


def _not_integer(_):
    # No event in v1 admits a floating-point number, including exponent overflow.
    raise ValueError('invalid number')


@dataclass
class Shard:
    events: list[dict] = field(default_factory=list)
    warnings: list[tuple[str, dict]] = field(default_factory=list)
    finished: dict | None = None

    def warn(self, kind, reason, line=None):
        # A shard of tiny malformed lines must not expand into millions of events.
        if kind == 'invalid' and len(self.warnings) >= MAX_INVALID:
            return
        data = {'reason': reason}
        if line is not None:
            data['line'] = line
        self.warnings.append(('telemetry.' + kind, data))


def collect(stream: BinaryIO | None, run_id: str, turn_index: int, call_index: int,
            returncode: int, *, interrupted: str | None = None) -> Shard:
    """Read a bounded binary shard. Preserve the original CLI sequence even across gaps."""
    result = Shard()
    if stream is None:
        result.warn('missing', interrupted or 'missing_file')
        return result

    seen = {}
    expected = line = 0
    remaining = MAX_TRACE
    tail = None
    try:
        while chunk := stream.readline(min(MAX_LINE, remaining) + 1):
            line += 1
            remaining -= len(chunk)
            if remaining < 0:
                interrupted = 'trace_limit'
                break
            if len(chunk) > MAX_LINE:
                result.warn('invalid', 'line_too_long', line)
                while not chunk.endswith(b'\n') and remaining >= 0:
                    chunk = stream.readline(min(MAX_LINE, remaining) + 1)
                    remaining -= len(chunk)
                    if not chunk:
                        tail = 'incomplete_line'
                        break
                if remaining < 0:
                    interrupted = 'trace_limit'
                    break
                continue
            if not chunk.endswith(b'\n'):
                tail = 'missing_lf'
            if b'\r' in chunk:
                result.warn('invalid', 'invalid_json', line)
                continue
            try:
                row = json.loads(chunk.decode('utf-8'), object_pairs_hook=_unique,
                                 parse_float=_not_integer, parse_constant=_not_integer)
            except (ValueError, RecursionError):
                if result.finished:
                    result.warn('invalid', 'after_finished', line)
                    tail = None
                elif tail:
                    tail = 'incomplete_line'
                else:
                    result.warn('invalid', 'invalid_json', line)
                continue
            try:
                validate_event(row)
            except ValueError:
                result.warn('invalid', 'invalid_event', line)
                continue
            if (row['source'], row['run_id'], row['turn_index'], row['call_index']) != (
                    'cli', run_id, turn_index, call_index):
                result.warn('invalid', 'identity', line)
                continue
            seq = row['sequence']
            if seq in seen:
                if row != seen[seq]:
                    result.warn('invalid', 'sequence_conflict', line)
                continue
            if result.finished:
                result.warn('invalid', 'after_finished', line)
                continue
            if seq != expected:
                result.warn('invalid', 'sequence_gap', line)
            expected = seq + 1
            seen[seq] = row
            result.events.append(row)
            if row['event'] == 'cli.finished':
                result.finished = row['data']
                if (result.finished['outcome'] == 'ok') != (returncode == 0) or returncode < 0:
                    result.warn('invalid', 'exit_mismatch', line)
    except OSError:
        interrupted = 'read_error'

    if interrupted or tail:
        result.warn('truncated', interrupted or tail, line or None)
    elif not line:
        result.warn('missing', 'empty_stream')
    elif not result.finished:
        result.warn('truncated', 'missing_finished')
    return result
