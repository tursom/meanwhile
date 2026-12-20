"""Exercise the real client and both native execution paths without a live deployment."""
import json
from uuid import uuid4

from evaluation.runner import Runner
from meanwhile.server.testing import ephemeral_server
from meanwhile.server.testing_story import ARGS, client


def test_v2_client_and_disposable_host(tmp_path):
    with ephemeral_server() as s:
        path = '/api/v2/workspaces'
        s.call(path, dict(id='v2', packs=['std.speech', 'km.api'], initial_nodes={'s': ['player']}), 'manage')
        runner = Runner(uuid4().hex, client(), tmp_path, {'HOME': str(tmp_path), 'MW_URL': s.url,
                                                        'MW_TOKEN': s.tokens['game']})

        def invoke(*args, stdin=''):
            result = runner.invoke(0, [*ARGS, *args], stdin=stdin)
            assert result.returncode == 0, result.stderr
            runner.delivered(0, len(result.stdout))
            return json.loads(result.stdout)

        preview = invoke('--request-id', 'first', 'act', 'std.speech.Say', 'source=player',
                         'text=@-', stdin='A synthetic utterance')
        assert preview['revision'] == 1
        receipt = invoke('commit')
        assert receipt['revision'] == 2 and not receipt['replayed']
        assert invoke('recover')['receipt'] == receipt
        pending = invoke('query', 'km.api.Grounded', 'text=test', 'created=0')
        assert pending['status'] == 'needs_search'
        index = pending['requests'][0]['search_index']
        reply = {'kind': 'unavailable', 'search_index': index, 'reason': 'offline'}
        done = invoke('reply', index, '@-', stdin=json.dumps(reply))
        assert done['status'] == 'done' and not done['complete']
        assert s.call(path + '/v2', token='manage')['branches'] == {'main': 2}
        assert runner.complete(0)
        assert [e['event'] for e in runner.events if e['source'] == 'cli' and e['event'] != 'cli.finished'] == [
            'draft.created', 'preview.completed', 'submit.started', 'submit.confirmed', 'recover.completed']
        for private in (s.tokens['game'], 'A synthetic utterance', pending['continuation']):
            assert private not in json.dumps(runner.events)
