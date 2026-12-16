"""Exercise a real obligation after the confirming speech has left the live set."""

from contextlib import closing
from time import perf_counter

from native_db import temporary
import state
from test_local_matters import DAY, evidence, promise
from test_recall_pages import turn
from test_spatial_actions import GIVE
import timeline

from .bench_publish import draft


def benchmark():
    with closing(temporary()) as db:
        timeline.start(db, state.initial(seed=19), local_matters=True)

        def linked(action, op, **terms):
            links = [evidence(who, op, **terms) for who in ('anna', 'tursom')]
            return db.play(turn(action, minutes=0), branch='main', expected=db.info()['branches']['main'],
                           request_id=op, matter_evidence=links)['result']['node']

        linked(promise(), 'confirm', due=90 * DAY)
        start = perf_counter()
        for offset in range(0, 10000, 32):
            timeline.play(db, draft(offset, min(32, 10000 - offset)))
        print(f'10000 additional lines in {perf_counter() - start:.3f}s')
        node = timeline.play(db, turn(minutes=800 * DAY))
        view = timeline.local_reader(db, node)
        for who, direction in [('anna', 'give'), ('tursom', 'receive')]:
            result = view.cognition(who)
            assert not result['memories'] and not result['relevant_memories']
            reminder, = result['matters']['rows']
            assert reminder['due'] and reminder['direction'] == direction and reminder['item'] == '北极熊玩偶'
            assert '8731' not in str(result)
        done = timeline.local_reader(db, linked(GIVE, 'fulfill'))
        for who in ('anna', 'tursom'):
            assert not done.cognition(who)['matters']['rows']
            assert view.cognition(who)['matters']['rows']
        print('Both reminders survived; only the new node records fulfillment.')


if __name__ == '__main__':
    benchmark()
