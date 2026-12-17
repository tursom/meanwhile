"""Exercise the real client and both native execution paths without a live deployment."""
import json
import subprocess
from uuid import uuid4

from evaluation.runner import Runner
from meanwhile.server.testing import ephemeral_server


def test_v2_client_and_disposable_host(tmp_path):
    binary = tmp_path / 'story'
    subprocess.run(['go', '-C', 'client', 'build', '-o', str(binary), '.'], check=True)
    with ephemeral_server() as s:
        path = '/api/v2/workspaces'
        s.call(path, dict(id='fixture', packs=['std.speech', 'km.api'], initial_nodes={'s': ['player']}), 'manage')
        runner = Runner(uuid4().hex, binary, tmp_path, {'HOME': str(tmp_path), 'STORY_URL': s.url,
                                                      'STORY_TOKEN': s.tokens['game']})

        def invoke(op, **body):
            result = runner.invoke(0, ['--workspace', 'fixture', '--json', op, '-'], stdin=json.dumps(body))
            assert result.returncode == 0, result.stderr
            runner.delivered(0, len(result.stdout))
            return json.loads(result.stdout)

        actor = {'t': 'ref', 'v': {'origin': 'persistent', 'scope': 's', 'id': {'kind': 'node', 'id': 'player'}}}
        batch = {'request_id': 'first', 'commands': [{'action': 'std.speech.Say', 'scope': 's', 'args': {
            'source': actor, 'text': {'t': 'str', 'v': 'A synthetic utterance'}}}]}
        assert invoke('apply', expected_rev=1, batch=batch)['revision'] == 2
        assert invoke('apply', expected_rev=1, batch=batch)['replayed']
        pending = invoke('query', query='km.api.Grounded', params={'text': {'t': 'str', 'v': 'test'},
                                                                  'created': {'t': 'int', 'v': 0}})
        assert pending['status'] == 'needs_search'
        reply = {'kind': 'unavailable', 'search_index': pending['requests'][0]['search_index'], 'reason': 'offline'}
        done = invoke('resume', continuation=pending['continuation'], payload=dict(kind='search', chunks=[reply]))
        assert done['status'] == 'done' and not done['complete']
        assert s.call(path + '/fixture', token='manage')['branches'] == {'main': 2}
        assert runner.complete(0)
        assert s.tokens['game'] not in json.dumps(runner.events)
