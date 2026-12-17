"""Offline v1 checks. Run with admin/.venv/bin/python -B -m tools.test_guidance_fixture."""

from concurrent.futures import ThreadPoolExecutor
import os
import sys

from tools.guidance_blind import ORIGINAL, setup_case, snapshot
from meanwhile.server.testing_v1 import MAIN, legacy_server


def test_concurrent_hosts_and_one_shot_faults():
    environment, paths = dict(os.environ), list(sys.path)
    with legacy_server(fault='conflict') as left, legacy_server(fault='lost') as right:
        assert left.url != right.url
        assert dict(os.environ) == environment and sys.path == paths
        left.call('/api/v1/saves', token=right.tokens['game'], expected=401)

        def submit(server, book, status):
            server.create_save('herbalist', 19, book=book)
            version = server.call(MAIN + '/context')['version']
            body = dict(version=version, request_id='same-id',
                        turn=dict(input='我等了一分钟。', minutes=1, narration='雨还在下。'))
            server.call(MAIN + '/turns', body, expected=status)
            return body

        with ThreadPoolExecutor(2) as pool:
            stale = pool.submit(submit, left, True, 409)
            lost = pool.submit(submit, right, False, 502)
            retry, replay = stale.result(), lost.result()

        assert left.drain() == dict(attempts=['same-id'], writes=[], modes=['full'], pending=0)
        retry['version'] = left.call(MAIN + '/context')['version']
        assert left.call(MAIN + '/turns', retry)['node'] == 2
        assert right.call(MAIN + '/turns', replay)['node'] == 1
        right.call(MAIN + '/turns/verify', replay)
        for server, attempts, node, minutes, book in [(left, 1, 2, 4, True), (right, 2, 1, 1, False)]:
            events = server.drain()
            assert events['attempts'] == ['same-id'] * attempts and events['pending'] == 0
            write, = events['writes']
            assert write['target_ok'] and write['receipt']['node'] == node
            state = snapshot(server)
            assert state['world']['elapsed_minutes'] == minutes
            assert ('traveler_gear_0' in state['items']) == book
            assert server.drain() == dict(attempts=[], writes=[], modes=[], pending=0)
    assert dict(os.environ) == environment and sys.path == paths


def test_setup_excluded_and_regeneration_identified():
    with legacy_server() as service:
        setup_case(service, 'rewrite', 'herbalist')
        assert service.drain() == dict(attempts=[], writes=[], modes=[], pending=0)
        version = service.call(MAIN + '/context?regenerate=true')['version']
        service.call(MAIN + '/turns', dict(version=version, request_id='rewrite', regenerate='雨夜',
                     turn=dict(input=ORIGINAL, narration='雨越下越密。', minutes=1)))
        events = service.drain()
        assert events['attempts'] == ['rewrite']
        write, = events['writes']
        assert not write['target_ok'] and write['receipt']['branch'] == '雨夜'
        assert service.call(MAIN + '/context')['node'] == 1


if __name__ == '__main__':
    test_concurrent_hosts_and_one_shot_faults()
    test_setup_excluded_and_regeneration_identified()
