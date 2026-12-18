"""HTTP authorization, immutable plans and recovery against disposable native workspaces."""
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import pytest

from meanwhile.apps.core import blueprint_auth
from meanwhile.apps.core.native import unpack_value
from meanwhile.apps.core.workspace import digest
from meanwhile.server.testing import ephemeral_server


ROOT = '/api/v2/workspaces'
W = ROOT + '/world'
B = W + '/blueprints'
LIB = '/api/v2/library/packs'


def _document(key='sample', version=1, **fields):
    return {'format': 'meanwhile.blueprint/2', 'pack': {'id': key, 'version': version}, **fields}


def _edit(s, doc):
    rev = s.call(LIB, token='manage')['revision']
    s.call(LIB + '/' + doc['pack']['id'], dict(document=doc, expected_revision=rev), 'manage', method='PUT')


def _draft(s, doc, request='add-1', op='add', **fields):
    source = s.call(B, token='manage')
    change = {**doc['pack'], 'candidate_digest': digest(doc), 'op': op} if doc else {'op': 'undo_blueprint'}
    return dict(branch='main', expected_rev=source['revision'], source_lock_id=source['lock_id'],
                request_id=request, changes=[change], **fields)


def _review(s, draft, *, manage='manage', author='author'):
    selection = s.call(B + '/resolve', {'draft': draft}, manage)
    assert selection['status'] == 'resolved', selection['blockers']
    selected = dict(draft=draft, selection=selection['selection'])
    report = s.call(B + '/preview', selected, author)
    assert report['status'] == 'ready' and not report['blockers']
    assert report['target_lock_id'] == selection['target_lock_id']
    assert report['revision'] == draft['expected_rev']
    public = {k: v for k, v in report.items() if k not in ('approval', 'expires_at', 'report_digest')}
    assert report['report_digest'] == blueprint_auth.fingerprint('report', public)
    return dict(**selected, approval=report['approval'], confirm=True), report


def _owner(s):
    uid = s.call('/api/v2/me', token='session')['principal']
    return s.app.state.deployment.tenant(uid)


@pytest.mark.parametrize('backend', ['sqlite', 'blobdb'])
def test_install_race_replay_undo_and_history(backend, monkeypatch):
    with ephemeral_server(store_backend=backend) as s:
        s.call(ROOT, dict(id='world', packs=['std.inventory'], initial_nodes={'world': ['player']}), 'manage')
        current = s.call(B, token='manage')
        assert current['supported'] and not current['undo_available']
        updates = s.call(B + '/updates', token='manage')
        candidate = next(c for c in updates['candidates'] if c['id'] == 'std.clothing')
        doc = _owner(s).host.library().packs[candidate['id']]
        assert candidate['digest'] == digest(doc)
        events = []
        monkeypatch.setattr(_owner(s).events, 'publish', lambda **event: events.append(event))
        draft = _draft(s, doc)
        req, report = _review(s, draft)
        assert not report['effects']['scan_required'] and not events
        assert report['packages']['reused'] == ['std.inventory']
        assert report['packages']['added'] == ['std.clothing']
        assert s.call(B, token='manage') == current
        # Independent branch activity cannot consume this approval.
        s.call(W + '/fork', dict(name='other', expected_rev=current['revision']), 'manage')
        events.clear()
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lambda _: s.call(B + '/apply', req, 'author'), range(2)))
        assert sorted(r['replayed'] for r in results) == [False, True]
        assert results[0]['revision'] == results[1]['revision'] > current['revision'] + 1
        assert len(events) == 1 and events[0]['topic'] == 'workspace.commit'
        assert all(proof not in str(events) for proof in (req['selection'], req['approval']))
        installed = s.call(B, token='manage')
        assert installed['undo_available'] and installed['lock_id'] == results[0]['target_lock_id']
        assert s.call(B + '?branch=other', token='manage')['lock_id'] == current['lock_id']
        failure = s.call(W + '/undo', dict(expected_rev=installed['revision']), 'manage', 422)['error']
        assert failure['context']['reason'] == 'blueprint_approval_required'
        undo, _ = _review(s, _draft(s, None, 'undo-1'), manage='session', author='session')
        restored = s.call(B + '/apply', undo, 'session')
        assert restored['target_lock_id'] == current['lock_id']
        page = s.call(B + '/history?limit=1', token='manage')
        assert page['entries'][0]['op'] == 'undo_blueprint'
        previous = s.call(B + '/history?' + urlencode({'cursor': page['next_cursor']}), token='manage')
        assert [entry['revision'] for entry in previous['entries']] == [installed['revision']]
        assert s.call(B + '?at=' + str(installed['revision']), token='manage')['lock_id'] == installed['lock_id']
        assert len(events) == 2
        monkeypatch.setattr(blueprint_auth, 'time', lambda: 10**12)
        monkeypatch.setattr(_owner(s).host, 'library', lambda: pytest.fail('receipt touched the catalog'))
        s.app.state.deployment.quota = 0
        assert s.call(B + '/apply', req, 'author') == {**results[0], 'replayed': True}
        changed = dict(req, draft=dict(draft, branch='other'))
        error = s.call(B + '/apply', changed, 'author', 409)['error']
        assert error['code'] == 'IDEMPOTENCY_CONFLICT' and not error['written'] and len(events) == 2


def test_two_credentials_strict_drafts_revocation_and_instance_binding(monkeypatch):
    with ephemeral_server(store_backend='sqlite') as s:
        doc = _document()
        _edit(s, doc)
        for key in ('world', 'other'):
            s.call(ROOT, dict(id=key, packs=[]), 'manage')
        draft = _draft(s, doc)
        for update in (dict(request_id=' '), dict(expected_rev=True), dict(changes=draft['changes'] * 2),
                       dict(changes=[*draft['changes'], {'op': 'undo_blueprint'}]), dict(accepted_losses=['all']),
                       dict(token={}), dict(source_lock_id='bad'), dict(installation=[{'id': 'x', 'mode': 'selected'}])):
            assert s.call(B + '/resolve', {'draft': dict(draft, **update)}, 'manage', 422)['error']['written'] is False
        for token in ('collab', 'game', 'author'):
            s.call(B, token=token, expected=403)
            s.call(B + '/resolve', {'draft': draft}, token, 403)
        req, _ = _review(s, draft)
        preview = dict(draft=draft, selection=req['selection'])
        for token in ('manage', 'game', 'collab'):
            s.call(B + '/preview', preview, token, 403)
            s.call(B + '/apply', req, token, 403)
        s.call(B + '/apply', req, 'session', 401)
        s.call(ROOT + '/other/blueprints/apply', req, 'author', 401)
        for update in (dict(confirm=False), dict(approval=req['selection']), dict(selection='forged'),
                       dict(approval=req['approval'] + 'a'), dict(draft=dict(draft, request_id='other'))):
            error = s.call(B + '/apply', dict(req, **update), 'author', 401)['error']
            assert not error['written'] and req['approval'] not in str(error)
        with monkeypatch.context() as patch:
            patch.setattr(blueprint_auth, 'time', lambda: 10**12)
            assert s.call(B + '/apply', req, 'author', 401)['error']['code'] == 'AUTH_EPOCH_EXPIRED'
        with monkeypatch.context() as patch:
            host = _owner(s).host
            authority = host.authority

            def restricted(*args, **kwargs):
                token = authority(*args, **kwargs)
                token.scope_grants['main'].redacted_fields[128] = ['private']
                return token

            patch.setattr(host, 'authority', restricted)
            s.call(B + '/preview', preview, 'author', 401)
            s.call(B + '/apply', req, 'author', 401)
        tokens = s.call('/api/v2/me/tokens', token='session')
        manager = next(t for t in tokens['tokens'] if t['kind'] == 'manage')
        s.call('/api/v2/me/tokens', dict(id=manager['id'], expected_rev=tokens['revision']), 'session', method='DELETE')
        s.call(B + '/preview', preview, 'author', 401)
        s.call(B + '/apply', req, 'author', 401)
        assert s.call(B, token='session')['revision'] == draft['expected_rev']


def test_candidate_changes_and_event_failure(monkeypatch):
    with ephemeral_server(store_backend='sqlite') as s:
        s.call(ROOT, dict(id='world', packs=[]), 'manage')
        doc = _document()
        _edit(s, doc)
        req, _ = _review(s, _draft(s, doc))
        doc = _document(components={'Item': {'target': 'node'}})
        _edit(s, doc)
        assert s.call(B + '/apply', req, 'author', 409)['error']['code'] == 'VERSION_CONFLICT'
        fresh, _ = _review(s, _draft(s, doc))
        _edit(s, _document('unrelated'))
        with monkeypatch.context() as patch:
            patch.setattr(s.app.state.deployment, 'quota', 0)
            assert s.call(B + '/apply', fresh, 'author', 429)['error']['written'] is False

        def fail(**event):
            raise RuntimeError('event sink unavailable')

        monkeypatch.setattr(_owner(s).events, 'publish', fail)
        assert s.call(B + '/apply', fresh, 'author', 500)['error']['written'] is True
        assert s.call(B + '/apply', fresh, 'author')['replayed']
        assert s.call(B + '/resolve', dict(draft=_draft(s, doc, 'repeat')), 'manage')['status'] == 'no_change'


def test_recomputation_rejects_changed_report_and_stale_branch(monkeypatch):
    with ephemeral_server(store_backend='sqlite') as s:
        s.call(ROOT, dict(id='world', packs=[]), 'manage')
        doc = _document()
        _edit(s, doc)
        first, _ = _review(s, _draft(s, doc))
        stale, _ = _review(s, _draft(s, doc, 'competing'))
        host = _owner(s).host
        native = host.engine.blueprint

        def changed(key, cmd):
            assert cmd['cmd'] != 'blueprint_apply'
            result = native(key, cmd)
            if cmd['cmd'] == 'blueprint_preview':
                result['effects']['nodes_scanned'] += 1
            return result

        with monkeypatch.context() as patch:
            patch.setattr(host.engine, 'blueprint', changed)
            assert s.call(B + '/apply', first, 'author', 409)['error']['code'] == 'VERSION_CONFLICT'
        assert s.call(B + '/apply', first, 'author')['replayed'] is False
        assert s.call(B + '/apply', stale, 'author', 409)['error']['code'] == 'VERSION_CONFLICT'
        assert len(s.call(B + '/history', token='manage')['entries']) == 1


def _food(version, field, old=None):
    doc = _document('food', version, components={
        'Food': {'target': 'node', 'fields': {field: {'type': 'int'}}}},
        views={'Mass': {'params': {'item': 'ref(node)'}, 'body': [
            {'op': 'project', 'fields': {'mass': f'get(item, Food.{field})'}}]}})
    if old is None:
        doc['installation'] = {'steps': [dict(op='attach_component', component='Food', target='node',
                                              select='not has(self, Food)', fields={field: '2'})]}
    else:
        doc['migrations'] = [{'id': f'step{version}', 'from': version - 1, 'to': version,
                              'params': {'factor': {'type': 'int', 'min': 1}},
                              'steps': [dict(op='transform_component', component='Food',
                                             fields={field: f'old.{old} * params.factor'})],
                              'assertions': [dict(component='Food', expr=f'new.{field} > 0')]}]
    return doc


def test_real_selected_installation_multihop_migration_and_historical_view():
    with ephemeral_server(store_backend='sqlite') as s:
        s.call(ROOT, dict(id='world', packs=[], initial_nodes={'kitchen': ['rice', 'plate'], 'room': ['cup']}), 'manage')
        v1, v2, v3 = _food(1, 'kg'), _food(2, 'grams', 'kg'), _food(3, 'mg', 'grams')
        v3['migrations'][0]['from_doc_id'] = digest(v2)
        v3['components']['Storage'] = {'target': 'node', 'fields': {'temperature': {'type': 'int'}}}
        v3['installation'] = {'steps': [dict(op='attach_component', component='Storage', target='node',
                                              select='has(self, Food)', fields={'temperature': '4'})]}
        _edit(s, v1)
        selected = dict(scope='kitchen', kind='node', id='rice', generation=1)
        install = [dict(id='food', mode='selected', entities=[selected])]
        req, report = _review(s, _draft(s, v1, installation=install))
        assert report['effects']['instances_changed'] == 1 and report['effects']['nodes_scanned'] == 3
        created = s.call(B + '/apply', req, 'author')
        _edit(s, v2)
        _edit(s, v3)
        upgrades = s.call(B + '/updates', token='manage')['candidates']
        assert [c['version'] for c in upgrades if c['id'] == 'food'] == [2, 3]
        params = {'food': {'step2': {'factor': 1000}, 'step3': {'factor': 1000}}}
        draft = _draft(s, v3, 'upgrade', 'upgrade', paths={'food': ['step2', 'step3']}, migration_params=params,
                       installation=[dict(id='food', mode='matching')])
        req, report = _review(s, draft)
        assert report['effects']['instances_changed'] == 2 and report['effects']['nodes_scanned'] == 6
        assert report['effects']['installation_steps']['food.Storage'] == {
            'matched': 1, 'attached': 1, 'already_present': 0, 'not_matched': 2}
        assert report['diff']['stages'][0][0]['digest'] == digest(v2)
        assert s.call(B, token='manage')['revision'] == created['revision']
        changed = s.call(B + '/apply', req, 'author')
        assert changed['revision'] == created['revision'] + 1
        ref = dict(origin='persistent', scope='kitchen', id=dict(kind='node', id='rice'))
        for rev, expected in [(created['revision'], 2), (changed['revision'], 2000000)]:
            query = dict(at=rev, query='food.Mass', params={'item': {'t': 'ref', 'v': ref}})
            result = s.call(W + '/query', query)
            assert unpack_value(result['data']) == [{'mass': expected}]


def test_joint_upgrade_preserves_versions_and_diagnoses_reverse_dependencies():
    with ephemeral_server(store_backend='sqlite') as s:
        base, app = _document('base'), _document('app', requires=[dict(id='base', version=1)])
        _edit(s, base)
        _edit(s, app)
        s.call(ROOT, dict(id='world', packs=['app']), 'manage')
        assert s.call(B, token='manage')['roots'] == ['app']
        updated = _document('base', 2)
        _edit(s, updated)
        # The old dependent can still be installed while linked upgrades are being published.
        s.call(ROOT, dict(id='other', packs=['app']), 'manage')
        new_app = _document('app', 2, requires=[updated['pack']])
        _edit(s, new_app)
        draft = _draft(s, updated, op='upgrade')
        blocked = s.call(B + '/resolve', dict(draft=draft), 'manage')
        assert blocked['status'] == 'blocked' and 'selection' not in blocked
        assert any('app -> base@1' in reason for reason in blocked['blockers'])
        draft['changes'].append(dict(**new_app['pack'], op='upgrade', candidate_digest=digest(new_app)))
        req, report = _review(s, draft)
        assert report['packages']['changed'] == ['app', 'base']
        s.call(B + '/apply', req, 'author')
        after = s.call(B, token='manage')
        assert after['roots'] == ['app'] and all(pack['version'] == 2 for pack in after['packages'])
