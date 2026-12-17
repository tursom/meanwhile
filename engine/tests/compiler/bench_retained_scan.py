"""D26-D29: compare local cognition on generated /5 and /6 nodes only."""

import argparse
from contextlib import closing, contextmanager, ExitStack
from functools import partial
import json
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from domains import recognition, retained
from native_db import temporary
from runtime import game, recall
import state
import timeline

from .bench_publish import draft
from .deferred_projection import deferred
from . import active_pages, strength_probe


WHO = 'tursom'
ROOT = '@scope/actors/tursom/1/'
DIRECTORY = ROOT + 'recall/1'
MODES = ('index', 'scan', 'split')
DEFERRED_MODES = ('index', 'late_index', 'scan', 'late_scan')


def reference(view, day):
    view.now = day * 1440
    recent = set()
    latest = game.memories(view, WHO, 5, selected=recent, indexed=False)
    facts = view.full()
    people, features = recognition.visible(facts, WHO, recognition.policy(facts).surroundings)
    features['visual/1'] = people.values()
    related = game.relevant(view, WHO, features, recent, indexed=False)
    assert related['relevant_complete']
    return dict(memories=latest, **related)


def open_view(db, node, day, mode):
    view = timeline.local_reader(db, node)
    view.now = day * 1440
    if mode == 'split':
        # Simulate a separate, known-empty manual directory. Never do this on
        # arbitrary saves: hiding a real episode directory loses manual history.
        view._private.missing.add(DIRECTORY)
    return view


@contextmanager
def strategy(mode):
    with ExitStack() as stack:
        if mode.endswith('scan'):
            stack.enter_context(patch.object(recall, '_frontier', lambda *_: None))
        if mode.startswith('late_'):
            # Only freshly generated, known-good fixtures use the verified path.
            frontier = partial(active_pages.frontier, verified=True) if '_active_' in mode else None
            stack.enter_context(deferred(frontier))
        if '_memo_' in mode or '_batch_' in mode:
            stack.enter_context(strength_probe.reuse('_batch_' in mode))
        yield


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())


def trace(db, node, day, mode):
    call = db._call
    project = retained.project
    keys = []
    payload = 0
    directory_bytes = 0
    projections = 0

    def counted(*args, **kwargs):
        nonlocal projections
        projections += 1
        return project(*args, **kwargs)

    def traced(op, **kwargs):
        nonlocal payload, directory_bytes
        if kwargs.get('section') == 'private':
            assert kwargs.get('path') == [game.MANIFEST]
        value = call(op, **kwargs)
        if op == 'private_batch':
            keys.extend(kwargs['keys'])
            payload += size(value)
            if DIRECTORY in value:
                directory_bytes += size(value[DIRECTORY])
        return value

    with strategy(mode), patch.object(db, '_call', traced):
        view = open_view(db, node, day, mode)
        with (patch.object(retained, 'project', counted), strength_probe.trace_calls() as calls,
              patch.object(recall, '_strength', wraps=recall._strength) as bounds):
            result = view.cognition(WHO, 5)
        cold = len(keys), payload
        assert view.cognition(WHO, 5) == result
        assert cold == (len(keys), payload)
    assert not view._private.complete and len(set(keys)) == len(keys)
    assert all(k.startswith(ROOT) for k in keys if k.startswith('@scope/actors/'))
    assert (DIRECTORY in keys) == (mode != 'split')
    rows = sum(k.startswith(ROOT + 'observations/rows/') for k in keys)
    return result, dict(keys=len(keys), rows=rows, bytes=payload, projections=projections,
                        directory_bytes=directory_bytes, bounds=bounds.call_count, **calls)


def measure(db, node, day, expected, repeats, modes):
    stats = {}
    times = {mode: ([], []) for mode in modes}
    baseline = None
    for mode in modes:
        result, stats[mode] = trace(db, node, day, mode)
        assert all(result[k] == v for k, v in expected.items())
        if baseline is None:
            baseline = result
        assert result == baseline
    for i in range(repeats):
        offset = i % len(modes)
        for mode in modes[offset:] + modes[:offset]:
            with strategy(mode):
                start = perf_counter_ns()
                view = open_view(db, node, day, mode)
                first = view.cognition(WHO, 5)
                middle = perf_counter_ns()
                second = view.cognition(WHO, 5)
                end = perf_counter_ns()
            assert first == second == baseline
            times[mode][0].append(middle - start)
            times[mode][1].append(end - middle)
    for mode, (cold, warm) in times.items():
        stats[mode].update(fresh_ms=round(median(cold) / 1e6, 3), warm_ms=round(median(warm) / 1e6, 3))
    return stats


def benchmark(version, counts, repeats, modes=MODES, sparse=False):
    with closing(temporary()) as db:
        timeline.start(db, state.initial(seed=19), layered_recall=version == 5, local_matters=version == 6)
        offset = 0
        for count in counts:
            while offset < count:
                draft_turn = draft(offset, min(32, count - offset))
                draft_turn['minutes'] = 0
                for seq, action in enumerate(draft_turn['actions'], start=offset):
                    action['params']['words'] = '天气很好。' if sparse and seq % 128 else '房租是8731元。'
                node = timeline.play(db, draft_turn)
                offset += len(draft_turn['actions'])
            full = timeline.reader(db, node)
            assert full.get(game.MANIFEST) == f'meanwhile.scopes/{version}'
            assert full.get(ROOT + 'observations/next') == count
            assert not full.get(DIRECTORY).get('episodes') and not any(full.items(ROOT + 'episodes/'))
            for day in (0, 248, 568):
                expected = reference(full, day)
                active = retained.local(full, ROOT)['active']
                details = sum(slot['detail'] for slot in active.values())
                stats = measure(db, node, day, expected, repeats, modes)
                scan = next(m for m in modes if m.endswith('scan'))
                assert stats[scan]['rows'] == details
                if 'split' in modes:
                    assert stats['split']['rows'] == details
                for mode in ('index', 'scan'):
                    group = [m for m in modes if m.endswith(mode)]
                    first = stats[group[0]]
                    assert first['rows'] <= details
                    for other in group:
                        assert all(stats[other][k] == first[k] for k in ('keys', 'rows', 'bytes', 'directory_bytes'))
                        if other.startswith('late_'):
                            assert stats[other]['projections'] == len(expected['memories']) + len(expected['relevant_memories'])
                    if modes == strength_probe.MODES:
                        baseline, memo, batch = (stats[m] for m in group)
                        assert baseline['project'] == memo['project'] == batch['project']
                        assert baseline['scalar'] >= memo['scalar'] == batch['scalar'] + batch['batched_rows']
                if modes == active_pages.MODES:
                    old, new, direct = (stats[m] for m in modes)
                    assert old['bounds'] == (count + recall.WIDTH - 1) // recall.WIDTH
                    assert new['bounds'] == len({int(i) // recall.WIDTH for i in active})
                    assert direct['bounds'] == 0
                    assert old['scalar'] - new['scalar'] == old['bounds'] - new['bounds']
                if not sparse or day:
                    assert ('8731' in str(expected)) == (day == 0)
                print(json.dumps(dict(version=version, history=count, sparse=sparse, day=day, details=details,
                                      gists=len(active) - details, **stats)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', type=int, choices=(5, 6), required=True)
    parser.add_argument('--counts', type=int, nargs='+', default=[64, 512, 4096, 10000])
    parser.add_argument('--repeats', type=int, default=9)
    experiment = parser.add_mutually_exclusive_group()
    experiment.add_argument('--deferred', action='store_true', help='compare eager and deferred projections (D27)')
    experiment.add_argument('--strength', action='store_true', help='compare scalar, reuse and batch (D28)')
    experiment.add_argument('--active-pages', action='store_true', help='compare page filtering (D29)')
    parser.add_argument('--sparse', action='store_true', help='only every 128th speech has a retained topic')
    args = parser.parse_args()
    if not __debug__ or args.counts != sorted(set(args.counts)) or min(args.counts) < 1 or args.repeats < 1:
        parser.error('enable assertions and provide increasing positive counts and positive repeats')
    modes = (active_pages.MODES if args.active_pages else strength_probe.MODES if args.strength
             else DEFERRED_MODES if args.deferred else MODES)
    benchmark(args.version, args.counts, args.repeats, modes, args.sparse)
