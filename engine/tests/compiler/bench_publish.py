"""Stage timings for actual commits, using an isolated temporary world only."""

import argparse
from contextlib import closing
import json
from statistics import median
from time import perf_counter_ns as clock
from unittest.mock import patch

import meanwhile_native
from native_db import temporary
import state
import timeline


def draft(start, count):
    return dict(input='听', narration='街边。', minutes=1, actions=[
        dict(id=f'line{i}', type='speech.Say', roles=dict(actor='character:anna', room='scene:street'),
             params=dict(words='天气很好。')) for i in range(start, start + count)])


def measure(db, turn):
    begin, finish, settle = db._begin, db._finish, db._settle
    stamps = {}

    def start(*args, **kwargs):
        stamps['start'] = clock()
        pair = begin(*args, **kwargs)
        stamps['input'] = clock()
        return pair

    def output(*args, **kwargs):
        stamps['rules'] = clock()
        return finish(*args, **kwargs)

    def end(candidate, outcome, preview):
        stamps['output'] = clock()
        result = settle(candidate, outcome, preview)
        stamps['settle'] = clock()
        stamps['outcome'] = outcome
        return result

    with patch.object(db, '_begin', start), patch.object(db, '_finish', output), patch.object(db, '_settle', end):
        meanwhile_native.take_stages()
        initial = clock()
        node = timeline.play(db, turn)
        total = clock() - initial
        phases = meanwhile_native.take_stages()
    baseline = phases.pop('public_base') + phases.pop('private_base')
    phases['bridge_in'] = stamps['input'] - stamps['start'] - baseline
    phases['bridge_out'] = stamps['output'] - stamps['rules']
    phases['host'] = stamps['rules'] - stamps['input']
    phases['settle_other'] = stamps['settle'] - stamps['output'] - sum(
        phases[key] for key in ('validate', 'journal', 'diff', 'publish'))
    phases['base'] = baseline
    phases['other'] = total - sum(phases.values())
    phases['total'] = total
    return node, {**{k: v / 1e6 for k, v in phases.items()}, 'outcome_bytes': len(stamps['outcome'].encode())}


def benchmark(counts, repeats):
    with closing(temporary()) as db:
        timeline.start(db, state.initial(seed=19), indexed_recall=True)
        length = 0
        for count in counts:
            while length < count:
                size = min(count - length, 32)
                timeline.play(db, draft(length, size))
                length += size
            base = timeline.active(db)[1]
            samples = {'full': [], 'local': []}
            for i in range(repeats):
                for mode in (samples if i % 2 == 0 else reversed(samples)):
                    select = db._local_play if mode == 'local' else lambda *_: False
                    with patch.object(db, '_local_play', select):
                        node, sample = measure(db, draft(length, 32))
                    assert timeline.local_reader(db, node).memories('tursom', 1)[0]['event'] == f'spoken_{count + 31}'
                    samples[mode].append(sample)
                    timeline.move(db, base)
            for mode, values in samples.items():
                print(json.dumps(dict(history=count, mode=mode, **{
                    k: round(median(row[k] for row in values), 3) for k in values[0]})), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('counts', nargs='*', type=int, default=[0, 512, 4096, 10000])
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1 or min(args.counts) < 0 or sorted(set(args.counts)) != args.counts:
        parser.error('expected increasing nonnegative counts and positive repeats')
    benchmark(args.counts, args.repeats)
