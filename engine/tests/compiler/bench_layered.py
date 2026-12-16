"""Ten thousand zero-minute deliveries, with no user save or dialogue history input."""

from contextlib import closing
from time import perf_counter

from domains import retained
from native_db import temporary
from runtime import game
import state
import timeline

from .bench_publish import draft


def benchmark():
    with closing(temporary()) as db:
        timeline.start(db, state.initial(seed=19), layered_recall=True)
        start = perf_counter()
        for offset in range(0, 10000, 32):
            turn = draft(offset, min(32, 10000 - offset))
            turn['minutes'] = 0
            for action in turn['actions']:
                action['params']['words'] = '房租是8731元。'
            node = timeline.play(db, turn)
        print(f'{node} turns in {perf_counter() - start:.3f}s')
        view = timeline.local_reader(db, node)
        root = game._root(view.hot, 'tursom')
        assert view.get(root + 'observations/next') == 10000
        for day, count, details, level in [(0, 384, 128, 'verbatim'), (248, 256, 0, 'gist'), (568, 0, 0, None)]:
            view.now = day * 1440
            data = retained.local(view, root)
            assert len(data['active']) == count
            assert sum(r['detail'] for r in data['active'].values()) == details
            assert data['days'] == {'0': {'0': 10000}}
            result = view.cognition('tursom', 5)
            assert not result['impressions']['rows'] and result['relevant_complete']
            assert [r['event'] for r in result['memories']] == [f'spoken_{i}' for i in range(9995, 10000) if count]
            assert [r['event'] for r in result['relevant_memories']] == [f'spoken_{i}' for i in (9994, 9993, 9992) if count]
            assert all(r['fidelity'] == level for r in result['memories'] + result['relevant_memories'])
            assert ('8731' in str(result)) == (day == 0)
            print(f'day={day} details={details} gists={count - details} impressions=0')
        before = db.info()
        try:
            timeline.play(db, dict(input='回想', narration='街边。', minutes=0, graph=dict(recall={'tursom': 'spoken_0'})))
        except ValueError as exc:
            assert '没有唯一可回忆的经历' in str(exc) and db.info() == before
        else:
            raise AssertionError('evicted quote was recoverable')


if __name__ == '__main__':
    benchmark()
