"""Read synthetic D24 candidates on stdin, never a save or an external reader."""

import json
import sys

import blocks
from runtime import game
import state


def query(view, indexed):
    recent = set()
    latest = game.memories(view, 'listener', 5, selected=recent, indexed=indexed)
    related = game.relevant(view, 'listener', {'topic/1': ['房租']}, recent, indexed=indexed)
    return latest, related


def check(samples):
    assert len(samples) == 7
    for sample in samples:
        rows = sample['rows']
        assert rows[game.MANIFEST] == 'trial.relative/5'
        # Supply the known /5 query semantics only to this isolated fixture.
        rows[game.MANIFEST] = 'meanwhile.scopes/5'
        facts = state.initial(seed=19)
        for key in ('characters', 'tracking', 'generations', 'world'):
            facts[key] = sample['state'][key]
        for day in (0, 248, 568):
            view = blocks.View(facts, rows)
            view.now = day * 1440
            latest, related = query(view, True)
            assert (latest, related) == query(view, False)
            assert related['relevant_complete']
            assert len(latest) == (0 if day == 568 else 5)
            assert len(related['relevant_memories']) == (0 if day == 568 else 3)

    # Drop only the last page's cue in the final disposable sample. The
    # directory is structurally valid but can no longer justify skipping it.
    pages = rows['@scope/actors/listener/1/recall/1']['observations/rows']
    pages['2']['cues'] = []
    view = blocks.View(facts, rows)
    indexed = query(view, True)[1]
    scanned = query(view, False)[1]
    assert indexed['relevant_complete'] and scanned['relevant_complete']
    assert [item['event'] for item in indexed['relevant_memories']] == ['spoken_127', 'spoken_126', 'spoken_125']
    assert [item['event'] for item in scanned['relevant_memories']] == ['spoken_155', 'spoken_154', 'spoken_153']


if __name__ == '__main__':
    check(json.load(sys.stdin))
