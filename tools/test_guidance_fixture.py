"""Exercise actual Go submissions, v2 CAS, isolated observations and continuation scope."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
import sys

import pytest

from tools.guidance_blind import ORIGINAL, setup_case
from tools.guidance_host import invoke
from meanwhile.server.testing_story import (ARGS, BOOK, MAIN, PREPARE, deliveries, query, rendered, reply, snapshot,
                                            story_fixture, turn, unpack)


def test_concurrent_hosts_and_one_shot_faults():
    environment, paths = dict(os.environ), list(sys.path)
    with story_fixture(fault='conflict') as left, story_fixture(fault='lost') as right:
        assert left.url != right.url and left.root != right.root
        assert dict(os.environ) == environment and sys.path == paths
        left.call('/api/v2/me', token=right.tokens['game'], expected=401)

        def submit(server, book, status):
            server.create_story('herbalist', 19, book=book)
            rev = server.invoke('query', query())['revision']
            body = turn(rev, 'same-id', '我等了一分钟。', '雨还在下。')
            assert status in server.invoke('apply', body, fail=True)
            return body

        with ThreadPoolExecutor(2) as pool:
            stale = pool.submit(submit, left, True, '409')
            lost = pool.submit(submit, right, False, '502')
            retry, replay = stale.result(), lost.result()

        assert left.drain() == dict(attempts=['same-id'], writes=[], modes=['full'], pending=0)
        retry['expected_rev'] = left.invoke('query', query())['revision']
        assert left.invoke('apply', retry)['revision'] == 4
        recovered = right.invoke('query', query('Receipt', request='same-id'))
        assert recovered['revision'] == 3 and rendered(recovered) == '雨还在下。'
        result = right.invoke('apply', replay)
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
        saved = service.invoke('query', query('Last'))
        assert unpack(saved['data'])[0]['player'] == ORIGINAL
        service.invoke('branches', dict(name='雨夜', expected_rev=saved['revision'], at=2), token='manage')
        rev = service.invoke('query', dict(query(), branch='雨夜'))['revision']
        service.invoke('apply', turn(rev, 'rewrite', ORIGINAL, '雨越下越密。', branch='雨夜'))
        events = service.drain()
        assert events['attempts'] == ['rewrite']
        write, = events['writes']
        assert not write['target_ok'] and write['receipt']['branch'] == '雨夜'
        assert service.invoke('query', query('Last')) == saved
        other = snapshot(service, '雨夜')
        assert other['step'] == 1 and other['last']['rendered'] == '雨越下越密。'


def test_preview_resume_scope_and_read_only_receipt():
    with story_fixture() as service:
        rev = service.create_story('kitchen', 19)
        before = snapshot(service)
        receipt = query('Receipt', request='brew')
        assert not unpack(service.invoke('query', receipt)['data'])
        body = turn(rev, 'brew', '煮咖啡。', '咖啡落入杯中。', action=PREPARE, preview=True)
        pending = service.invoke('apply', body)
        barrier, = pending['barriers']
        assert barrier['reason'] == 'source_match'
        assert unpack(barrier['input_slice'])['item'] == 'machine'
        ack = reply(pending)
        service.call(MAIN + '/resume', ack, 'collab', 409)
        preview = service.invoke('resume', ack)
        assert preview['revision'] == rev and deliveries(preview, 'building.process')[0]['product'] == 'drink'
        assert '409' in service.invoke('resume', ack, fail=True)
        assert snapshot(service) == before and not service.drain()['writes']
        body['batch']['preview'] = False
        submitted = service.invoke('apply', body)
        result = service.invoke('resume', reply(submitted))
        assert rendered(result) == rendered(service.invoke('query', receipt)) == '咖啡落入杯中。'
        assert not unpack(service.invoke('query', query('Receipt', request='wrong'))['data'])
        assert service.invoke('apply', body)['replayed']
        assert '409' in service.invoke('apply', turn(rev, 'brew', '篡改', '错误'), fail=True)
        assert len(service.drain()['writes']) == 1
        assert snapshot(service)['items'] == ['drink', 'grounds', 'machine']
        service.invoke('apply', turn(result['revision'], 'next', '等一分钟', '雨还在下。'))
        assert rendered(service.invoke('query', dict(receipt, at=result['revision']))) == rendered(result)
        assert service.heads() == {'main': rev + 2}


def test_native_input_guard_and_private_draft_provenance(tmp_path):
    with story_fixture() as service:
        rev = service.create_story('herbalist', 19)
        env = dict(HOME=str(tmp_path), STORY_URL=service.url, STORY_TOKEN=service.tokens['game'],
                   STORY_INPUT_SHA256=sha256(ORIGINAL.encode()).hexdigest())
        drafts = {}
        path = tmp_path / 'private.json'
        path.write_text('{}')
        args = [*ARGS, 'apply', path.name]
        with pytest.raises(ValueError, match='unknown draft'):
            invoke(dict(args=args), tmp_path, env, service=service, drafts=drafts)
        body = turn(rev, 'draft', ORIGINAL, '雨还在下。', preview=True)
        with pytest.raises(ValueError, match='occupied'):
            invoke(dict(args=args, files={path.name: body}), tmp_path, env, service=service, drafts=drafts)
        assert path.read_text() == '{}'
        path.unlink()
        with pytest.raises(ValueError, match='player mismatch'):
            invoke(dict(args=[*ARGS, 'apply', '-'], stdin=turn(rev, 'bad', '改写', '雨还在下。')), tmp_path, env)
        assert not service.take_calls()
        assert not invoke(dict(args=args), tmp_path, env, service=service, drafts=drafts)['event']
        assert not path.exists() and snapshot(service)['step'] == 0
        body['batch']['preview'] = False
        saved = invoke(dict(args=args, files={path.name: body}), tmp_path, env, service=service, drafts=drafts)
        assert saved['event'] == dict(op='commit', rendered='雨还在下。')
        assert not path.exists() and snapshot(service)['step'] == 1
