"""D25: trusted test harness only, using Native audit decisions on transfer fixtures."""

import json
import sys
from unittest.mock import patch

import blocks
from runtime import recall
import state

from .precision_tail_query import query


def check(samples):
    assert [s['fault'] for s in samples] == ['clean', 'cues', 'base', 'count']
    for sample in samples:
        facts = state.initial(seed=19)
        for key in ('characters', 'tracking', 'generations', 'world'):
            facts[key] = sample['state'][key]
        view = blocks.View(facts, sample['rows'])
        oracle = query(view, False)
        assert [r['event'] for r in oracle[1]['relevant_memories']] == ['spoken_155', 'spoken_154', 'spoken_153']
        if sample['checked']:
            assert query(view, True) == oracle
            continue
        unguarded = query(view, True)[1]
        if sample['fault'] in ('cues', 'base'):
            assert unguarded['relevant_complete']
            assert [r['event'] for r in unguarded['relevant_memories']] == ['spoken_127', 'spoken_126', 'spoken_125']
        else:
            assert unguarded == oracle[1]  # Count mismatch already triggers fallback.
        # Hide only unverified observation bounds, preserving manual entries.
        rows = sample['rows'].copy()
        key = '@scope/actors/listener/1/recall/1'
        rows[key] = rows[key].copy()
        rows[key].pop(recall.ROWS)
        guarded = blocks.View(facts, rows)
        assert query(guarded, True) == oracle
        with patch.object(recall, 'ROW_BUDGET', 1):
            latest, result = query(guarded, True)
            assert latest == oracle[0]
            assert result == dict(relevant_memories=[], relevant_complete=False)


if __name__ == '__main__':
    check(json.load(sys.stdin))
