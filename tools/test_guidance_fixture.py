"""Exercise actual mw submissions, v2 CAS, isolated observations and continuation scope."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
import sys

import pytest

from tools.guidance_blind import ORIGINAL, setup_case
from tools.guidance_host import invoke
from meanwhile.server.testing_cli import Restricted
from meanwhile.server.testing_story import (ARGS, BOOK, MAIN, PREPARE, deliveries, draft_commands, query,
                                            query_args, rendered, reply, reply_args, snapshot, story_fixture, unpack)


def preview(service, *args, branch='main', **kwargs):
    for command in draft_commands(*args, **kwargs):
        result = service.mw('--branch', branch, *command)
    return result


def test_concurrent_hosts_and_one_shot_faults():
    environment, paths = dict(os.environ), list(sys.path)
    with story_fixture(fault='conflict') as left, story_fixture(fault='lost') as right:
        assert left.url != right.url and left.root != right.root
        assert dict(os.environ) == environment and sys.path == paths
        left.call('/api/v2/me', token=right.tokens['game'], expected=401)
        args = ('same-id', '我等了一分钟。', '雨还在下。')

        def submit(server, book, status):
            server.create_story('herbalist', 19, book=book)
            rev = server.mw(*query_args())['revision']
            assert preview(server, *args)['revision'] == rev
            assert status in server.mw('commit', fail=True)
            return server.take_calls()[-1]['body']

        with ThreadPoolExecutor(2) as pool:
            stale = pool.submit(submit, left, True, '409')
            lost = pool.submit(submit, right, False, '502')
            retry, replay = stale.result(), lost.result()

        assert left.drain() == dict(attempts=['same-id'], writes=[], modes=['full'], pending=0)
        assert left.mw('draft')['status'] == 'Stale'
        assert left.mw(*query_args())['revision'] > retry['expected_rev']
        preview(left, *args)
        assert left.mw('commit')['revision'] == 4
        assert right.mw('recover')['status'] == 'Unknown'
        assert '锁定' in right.mw('commit', fail=True)
        recovered = right.mw(*query_args('Receipt', request='same-id'))
        assert recovered['revision'] == 3 and rendered(recovered) == '雨还在下。'
        # Only the protocol test replays the captured wire body; mw correctly refuses to resubmit.
        result = right.call(MAIN + '/apply', replay)
        assert result['replayed'] and result['revision'] == 3 and rendered(result) == rendered(recovered)
        for server, attempts, rev, minutes, book in [(left, 1, 4, 4, True), (right, 2, 3, 1, False)]:
            events = server.drain()
            assert events['attempts'] == ['same-id'] * attempts and events['pending'] == 0
            write, = events['writes']
            assert write['target_ok'] and write['receipt']['revision'] == rev
            state = snapshot(server)
            assert state['minutes'] == minutes and state['revision'] == rev
            assert (BOOK in state['items']) == book
            assert server.drain() == dict(attempts=[], writes=[], modes=[], pending=0)
    assert dict(os.environ) == environment and sys.path == paths


def test_setup_excluded_and_regeneration_identified():
    with story_fixture() as service:
        setup_case(service, 'rewrite', 'herbalist')
        assert service.drain() == dict(attempts=[], writes=[], modes=[], pending=0)
        saved = service.mw(*query_args('Last'))
        assert unpack(saved['data'])[0]['player'] == ORIGINAL
        service.mw('branches', '雨夜', '--expected-rev', str(saved['revision']), '--at', '2', token='manage')
        rev = service.mw('--branch', '雨夜', *query_args())['revision']
        assert preview(service, 'rewrite', ORIGINAL, '雨越下越密。', branch='雨夜')['revision'] == rev
        service.mw('--branch', '雨夜', 'commit')
        events = service.drain()
        assert events['attempts'] == ['rewrite']
        write, = events['writes']
        assert not write['target_ok'] and write['receipt']['branch'] == '雨夜'
        assert service.mw(*query_args('Last')) == saved
        other = snapshot(service, '雨夜')
        assert other['step'] == 1 and other['last']['rendered'] == '雨越下越密。'


def test_preview_resume_scope_and_read_only_receipt():
    with story_fixture() as service:
        rev = service.create_story('kitchen', 19)
        before = snapshot(service)
        receipt = query_args('Receipt', request='brew')
        assert not unpack(service.mw(*receipt)['data'])
        pending = preview(service, 'brew', '煮咖啡。', '咖啡落入杯中。', action=PREPARE)
        barrier, = pending['barriers']
        assert barrier['reason'] == 'source_match'
        assert unpack(barrier['input_slice'])['item'] == 'machine'
        ack = reply(pending)
        service.call(MAIN + '/resume', ack, 'collab', 409)
        tested = service.mw(*reply_args(pending))
        assert tested['revision'] == rev and deliveries(tested, 'building.process')[0]['product'] == 'drink'
        service.call(MAIN + '/resume', ack, expected=409)
        assert snapshot(service) == before and not service.drain()['writes']
        submitted = service.mw('commit')
        body = service.take_calls()[-1]['body']
        result = service.mw(*reply_args(submitted))
        assert rendered(result) == rendered(service.mw(*receipt)) == '咖啡落入杯中。'
        assert not unpack(service.mw(*query_args('Receipt', request='wrong'))['data'])
        assert service.call(MAIN + '/apply', body)['replayed']
        body['batch']['commands'][-1]['args']['player']['v'] = '篡改'
        service.call(MAIN + '/apply', body, expected=409)
        assert len(service.drain()['writes']) == 1
        assert snapshot(service)['items'] == ['drink', 'grounds', 'machine']
        preview(service, 'next', '等一分钟', '雨还在下。')
        service.mw('commit')
        historical = service.call(MAIN + '/query', dict(query('Receipt', request='brew'), at=result['revision']))
        assert rendered(historical) == rendered(result)
        assert not service.take_calls()[-1]['current']
        assert service.heads() == {'main': rev + 2}


def test_native_input_guard_and_private_draft_provenance(tmp_path):
    with story_fixture() as service:
        service.create_story('herbalist', 19)
        env = dict(HOME=str(tmp_path), MW_URL=service.url, MW_TOKEN=service.tokens['game'],
                   MW_INPUT_SHA256=sha256(ORIGINAL.encode()).hexdigest())
        policy = Restricted()

        def run(args, **kwargs):
            return invoke(dict(args=[*ARGS, *args], **kwargs), tmp_path, env, service=service, policy=policy)

        path = tmp_path / 'private.json'
        path.write_text('{}')
        new, add, check = draft_commands('draft', '@' + path.name, '雨还在下。')
        assert not run(new)['exit']
        with pytest.raises(ValueError, match='unknown draft'):
            run(add)
        with pytest.raises(ValueError, match='occupied'):
            run(add, files={path.name: {'t': 'str', 'v': ORIGINAL}})
        assert path.read_text() == '{}'
        path.unlink()
        assert not run(add, files={path.name: {'t': 'str', 'v': '改写'}})['exit']
        with pytest.raises(ValueError, match='player mismatch'):
            run(check)
        assert not service.take_calls()
        assert not run(new)['exit']
        assert not run(add, files={path.name: {'t': 'str', 'v': ORIGINAL}})['exit']
        assert not run(check)['event']
        assert not path.exists() and snapshot(service)['step'] == 0
        with pytest.raises(ValueError, match='invalid target'):
            run(['--branch', '雨夜', 'commit'])
        with pytest.raises(ValueError, match='matching final Turn'):
            invoke(dict(args=[*ARGS, '--branch', '雨夜', 'commit']), tmp_path, env,
                   service=service, case='rewrite', policy=policy)
        with pytest.raises(ValueError, match='player mismatch'):
            invoke(dict(args=[*ARGS, 'commit']), tmp_path, dict(env, MW_INPUT_SHA256='changed'),
                   service=service, policy=policy)
        saved = run(['commit'])
        assert saved['event'] == dict(op='commit', rendered='雨还在下。')
        assert not path.exists() and snapshot(service)['step'] == 1
