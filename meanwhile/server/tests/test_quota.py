from meanwhile.apps.core.local import Create, usage
from meanwhile.apps.core.workspace import canonical
from meanwhile.server.testing import ephemeral_server

from meanwhile.server.tests.test_http import CREATE, ROOT, W


def test_actual_size_before_publish_and_reclaim_over_quota(monkeypatch):
    with ephemeral_server() as s:
        deployment = s.app.state.deployment
        host = deployment.tenant(s.call('/api/v2/me')['principal']).host
        body = Create.model_validate(dict(CREATE, initial_nodes={'s': [f'n{i}' for i in range(2000)]}))
        estimate = 65536 + len(canonical(body.model_dump())) + len(canonical(host.library().resolve(body.packs)))
        before = usage(host.root)
        deployment.quota = before + estimate
        assert s.call(ROOT, body.model_dump(), 'manage', 429)['error']['written'] is False
        assert s.call(ROOT, token='manage')['workspaces'] == []
        assert usage(host.root) == before

        deployment.quota = 1 << 30
        created = s.call(ROOT, body.model_dump(), 'manage')
        assert usage(host.root) - before > estimate
        s.call(W + '/archive', dict(name='backup', expected_rev=1), 'manage')
        before = usage(host.root)
        # Simulate a small estimate for both a clone and a compressed archive.
        # Real quota accounting still sees every staged file.
        monkeypatch.setattr('meanwhile.server.host.usage', lambda path: 0)
        deployment.quota = before + 66000
        for op, extra in [('copy', {}), ('restore', {'archive': 'backup'})]:
            s.call(W + '/' + op, dict(name='new', expected_rev=1, **extra), 'manage', 429)
            assert s.call(ROOT, token='manage')['workspaces'] == ['demo']
            assert usage(host.root) == before

        deployment.quota = 0
        delete = dict(expected_rev=1, confirm=True, delete_token=created['delete_token'])
        s.call(W, delete, 'game', 403, method='DELETE')
        s.call(W, dict(delete, confirm=False), 'manage', 401, method='DELETE')
        s.call(W, dict(delete, delete_token='stale'), 'manage', 409, method='DELETE')
        assert s.call(W, token='manage')['branches'] == {'main': 1}
        s.call(W, delete, 'manage', method='DELETE')
        assert s.call(ROOT, token='manage')['workspaces'] == []
        assert usage(host.root) < before
