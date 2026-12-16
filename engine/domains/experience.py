"""One native event account per subject. Only encode() sees a world event.

The event label is for display, not a resolvable reference. The caller owns
scope authorization, generations and publication of the returned JSON values.
"""

import json
from pathlib import Path

from compiler import expressions, schema
from .cognition import RULES, require, text


def _native_policy():
    package = schema.load_package((Path(__file__).resolve().parent / 'scopes/human.yaml').read_bytes())
    metric, = (m for m in package['metrics'] if m['id'] == 'memory_retention')
    ast = expressions.parse(metric['expr'], slots={k: k for k in metric['fields']},
                            metrics={metric['axis']: 'elapsed_minutes'}, params={})
    gist, = (lo for lo, _, name in metric['states'] if name == 'gist')
    ceiling, = (s['max'] for s in package['slots'] if s['id'] == 'stability')
    vivid, = (lo for lo, _, name in metric['states'] if name == 'vivid')
    return ast, gist, ceiling, vivid


_RETENTION, _GIST, _MAX_STABILITY, _VIVID = _native_policy()
# Native policy: one stability unit is a game day, not an inferred sleep.
_MINUTES_PER_UNIT = 24 * 60
_POLICY = dict(ast=_RETENTION, gist=_GIST, ceiling=_MAX_STABILITY,
               minutes_per_unit=_MINUTES_PER_UNIT, reinforcement=RULES['reinforcement'])


def _native(op, **data):
    from meanwhile_native import cognition
    return json.loads(cognition(json.dumps(dict(op=op, **data), ensure_ascii=False,
                                           allow_nan=False, separators=(',', ':'))))


def _clock(turn, minute):
    require(type(turn) is int and turn >= 0 and type(minute) is int and minute >= 0)


def encode(who: str, event_id: str, event: dict, seq: int, *, imported: bool, turn: int, minute: int) -> dict:
    """Capture only the registered subject's authorized account at delivery."""
    _clock(turn, minute)
    require(type(seq) is int and seq >= 0 and type(imported) is bool)
    text(who)
    text(event_id)
    participants, witnesses = event.get('participants', []), event.get('witnesses', [])
    require(type(participants) is list and type(witnesses) is list)
    require(participants.count(who) + witnesses.count(who) == 1)
    views = event.get('perspectives', {})
    require(isinstance(views, dict))
    summary = text(views[who] if who in views else event['summary'])

    # The subject owns the account, not necessarily the action it describes.
    # Neither role proves that a proposition in free text was directly sensed.
    return _native('encode', subject=who, event=event_id, seq=seq, participated=who in participants,
                   summary=summary, imported=imported, turn=turn, minute=minute, channel=RULES['channels']['core'])


def encode_speech(who, observation, seq, turn):
    """Record a perception, not a claim that the contents of the quote are true."""
    minute, words = observation['minute'], observation['words']
    _clock(turn, minute)
    precision = observation['precision']
    require(words is None or type(words) is str)
    return _native('speech', subject=who, seq=seq, turn=turn, minute=minute, precision=precision,
                   words=words, channel=RULES['channels']['core'])


def _memory(op, record, turn, minute):
    _clock(turn, minute)
    return _native(op, record=record, turn=turn, minute=minute, policy=_POLICY)


def _retention(record, turn, minute):
    return _memory('retention', record, turn, minute)


def project(record: dict, *, turn: int, minute: int) -> dict | None:
    """Read a detached public value. An impression no longer has a summary."""
    return _memory('project', record, turn, minute)


def strengthen(record: dict, *, turn: int, minute: int) -> dict | None:
    """Explicit rehearsal, at most once per turn. Never revive a lost gist."""
    return _memory('strengthen', record, turn, minute)
