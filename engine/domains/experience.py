"""One native event account per subject. Only encode() sees a world event.

The event label is for display, not a resolvable reference. The caller owns
scope authorization, generations and publication of the returned JSON values.
"""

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
    return ast, gist, ceiling


_RETENTION, _GIST, _MAX_STABILITY = _native_policy()
# Native policy: one stability unit is a game day, not an inferred sleep.
_MINUTES_PER_UNIT = 24 * 60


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
    role = 'core.Participated' if who in participants else 'core.Witnessed'
    views = event.get('perspectives', {})
    require(isinstance(views, dict))
    summary = text(views[who] if who in views else event['summary'])

    # The subject owns the account, not necessarily the action it describes.
    # Neither role proves that a proposition in free text was directly sensed.
    base, stability = RULES['channels']['core']
    return dict(subject=who, event=event_id, seq=seq, role=role, summary=summary,
                imported=imported, epistemic_source='imported' if imported else 'reported',
                turn=turn, minute=minute, base=base, stability=stability, last_strengthened=minute)


def _retention(record, turn, minute):
    _clock(turn, minute)
    if turn < record.get('strengthened_turn', record['turn']) or minute < record['last_strengthened']:
        return 0
    return expressions.evaluate(_RETENTION, dict(elapsed_minutes=minute, last_strengthened=record['last_strengthened'],
                                                 base=record['base'], stability=record['stability'] * _MINUTES_PER_UNIT))


def project(record: dict, *, turn: int, minute: int) -> dict | None:
    """Read a detached public value. An impression no longer has a summary."""
    if _retention(record, turn, minute) < _GIST:
        return None
    return {key: record[key] for key in ('event', 'role', 'summary')}


def strengthen(record: dict, *, turn: int, minute: int) -> dict | None:
    """Explicit rehearsal, at most once per turn. Never revive a lost gist."""
    value = _retention(record, turn, minute)
    if value < _GIST:
        return None
    if record.get('strengthened_turn') == turn:
        return record.copy()
    policy = RULES['reinforcement']
    return dict(record, base=min(100, value + policy['bonus']),
                stability=min(_MAX_STABILITY, record['stability'] + policy['stability_gain']),
                last_strengthened=minute, strengthened_turn=turn)
