import os
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient

from meanwhile.contracts.packaging import fingerprint, parse_manifest, provides, release_digest
from registry.backend.db import Namespace, Release, Submission, Token
from registry.backend.main import app

ADMIN = {'Authorization': 'Bearer test-root'}
SUB = '/v1/submissions'
PKG = '/v1/packages'
MOD = '/v1/moderation'
DECIDE = MOD + '/decisions'


@pytest.fixture
def site(tmp_path, monkeypatch):
    db = f'sqlite:///{tmp_path}/test.sqlite'
    # Optional PostgreSQL run: each test gets a fresh random schema, never public.
    postgres = os.getenv('REGISTRY_TEST_POSTGRES_URL')
    if postgres:
        import psycopg
        schema = 'test_' + uuid4().hex
        with psycopg.connect(postgres) as conn:
            conn.execute(f'CREATE SCHEMA {schema}')
        db = postgres + ('&' if '?' in postgres else '?') + 'options=-csearch_path%3D' + schema
    monkeypatch.setenv('REGISTRY_DATABASE_URL', db)
    monkeypatch.setenv('REGISTRY_ADMIN_TOKEN', 'test-root')
    monkeypatch.setenv('REGISTRY_PRIVATE', '0')
    monkeypatch.setenv('REGISTRY_REQUIRE_REVIEW', '0')
    try:
        yield app
    finally:
        if postgres:
            with psycopg.connect(postgres) as conn:
                conn.execute(f'DROP SCHEMA {schema} CASCADE')


@pytest.fixture
def client(site):
    with TestClient(site) as c:
        yield c


def pin(release):
    return {key: release[key] for key in ('namespace', 'version', 'sha256')}


def draft(name='demo', namespace='alice', deps=(), version='1.0.0', **kwargs):
    requires = {d['id']: pin(d) for d in deps}
    raw = (f'# 原文\r\nformat: meanwhile.package/2\r\npackage_id: {uuid5(NAMESPACE_URL, name)}\r\n'
           f'id: {name}\r\nversion: {version}\r\nresources: []\r\n')
    if requires:
        raw += 'requires:\n' + ''.join(f'  {k}: {v["version"]}\n' for k, v in requires.items())
        raw += 'dependency_ids:\n' + ''.join(f'  {d["id"]}: {d["package_id"]}\n' for d in deps)
    return {'namespace': namespace, 'request_id': str(uuid4()), 'raw': raw, 'license': 'MIT',
            'description': '药铺', 'rating': 'general', 'requires': requires, **kwargs}


def post(c, body, headers=ADMIN):
    response = c.post(SUB, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def token(c, namespace='alice', scope='publish', headers=ADMIN):
    response = c.post('/v1/tokens', headers=headers, json={'namespace': namespace, 'scope': scope})
    assert response.status_code == 200, response.text
    data = response.json()
    return {'Authorization': 'Bearer ' + data['token']}, data['id']


def test_site_and_replay(site):
    body = draft()
    with TestClient(site) as c:
        site_id = UUID(c.get('/v1/info').json()['site_id'])
        receipt = post(c, body)
    with TestClient(site) as c:
        assert UUID(c.get('/v1/info').json()['site_id']) == site_id
        assert post(c, body) == receipt
        for change in [{'description': '换内容'}, {'request_id': str(uuid4())}]:
            assert c.post(SUB, json={**body, **change}, headers=ADMIN).status_code == 409
        assert c.get(receipt['url'] + '/manifest').content == body['raw'].encode()
        assert c.get(receipt['url']).json() == receipt['release']


@pytest.fixture
def fantasy_packages():
    # Original package.yaml bytes from c4b73f9. Pin both the canonical manifests
    # and the complete provision lists independently of the worker under test.
    root = Path(__file__).parent / 'fixtures' / 'fantasy'
    expected = {
        'human': ('8134b204313bd7235e8e23e719aadd3c907d559a6faf94c933b75a92fb57df70',
                  'ef32f7e91bc7d794050aaeba58295c9cb0fca9bbc7813b8f3ce770bee2d9a5e4'),
        'life': ('777e436dcf651d9aba4ab080db450688ad94013f504b893e942f25c934a30807',
                 'b9716997a07de1d1d672de52c30a15caaf129a391f049d4c4f7f8c0ac409a164'),
        'narrative': ('ea9066ab5279da60d26291b2a87111e3d07f9cc5cf62f473bbccd65c3466e568',
                      '78d75b1ca986f11d366a7f4ebe4a6312e9868813c36c75592f9c3598a6a363b5'),
        'shared': ('1d822ad381a305269ac5501f6dc2789ea94c3fa7a66ea5aa958ba39e102bcabb',
                   '607b4f89b88c4807132da06c798659a909c925ef5fe1113412e0518c6515070f'),
        'fantasy': ('dc2b5cb2e775231f9480e0c57842d28e2a2b48c9e0a7da1daaea4ae49340516d',
                    '9b875d906f39858bd2370939380be57a900ea94bed0aae06e3c456ed4ccc0c5b'),
    }
    packages = {}
    for name, digests in expected.items():
        data = (root / f'{name}.yaml').read_bytes()
        meta = parse_manifest(data.decode())
        assert meta['id'] == name
        assert (fingerprint(meta), fingerprint(provides(meta))) == digests
        packages[name] = data, meta
    return packages


def test_fantasy_real_five_packages(client, fantasy_packages):
    locked = {}
    for name, (data, meta) in fantasy_packages.items():
        requires = meta.get('requires', {})
        deps = [locked[key] for key in requires]
        body = draft(name, 'official', deps, raw=data.decode(), description='')
        result = post(client, body)
        doc = locked[name] = result['release']
        assert doc['format'] == 'meanwhile.release/2' and doc['package_id'] == meta['package_id']
        assert doc['id'] == name and doc['version'] == meta['version']
        assert doc['provides'] == provides(meta)
        assert doc['digest'] == fingerprint(meta)
        assert doc['requires'] == body['requires']
        assert {k: v['version'] for k, v in doc['requires'].items()} == requires
        assert doc['dependency_ids'] == meta.get('dependency_ids', {}) == {d['id']: d['package_id'] for d in deps}
        assert doc['release_digest'] == release_digest(doc, {d['id']: d['release_digest'] for d in deps})
        assert doc['validator'].startswith('meanwhile_v2:')
        assert doc['size'] == len(data) and doc['sha256'] == sha256(data).hexdigest()
        assert client.get(result['url'] + '/manifest').content == data
    page = client.get(PKG, params={'q': '林间药铺', 'cursor': ''}).json()
    assert page == {'items': [locked['fantasy']], 'next_cursor': None}
    cursor, items = '', []
    while cursor is not None:
        page = client.get(PKG, params={'cursor': cursor, 'limit': 2}).json()
        items.extend(page['items'])
        cursor = page['next_cursor']
    assert items == list(reversed(locked.values()))
    assert client.get(PKG + '?cursor=-1').status_code == 400


def test_search(client):
    raw = '''format: meanwhile.package/2
package_id: 63097510-40e6-42ee-8ed8-22fe94e19e17
id: hello
name: 林间
version: 1.0.0
resources:
- id: hello.Action
  resource_id: 273f3295-688a-4669-a438-6897215b441a
  resource_version: 1.2.0
  coexistence: parallel
  type: core.Action
  metadata: {name: 林荫路, tags: [药草, RPG]}
  data: {}
'''
    doc = post(client, draft(raw=raw))['release']
    assert doc['title'] == '林间' and doc['provides'][0]['coexistence'] == 'parallel'
    for params in [{'tag': 'rpg'}, {'q': '林荫'}, {'q': 'ALICE'}, {'rating': 'general', 'tag': '药草'},
                   {'q': doc['package_id']}, {'q': doc['provides'][0]['resource_id']}]:
        assert client.get(PKG, params=params).json()['items'] == [doc]
    for params in [{'q': '%'}, {'tag': '药'}, {'rating': 'mature'}]:
        assert not client.get(PKG, params=params).json()['items']


def test_upgrade_from_untyped_release(client):
    body = draft()
    original = post(client, body)
    del original['release']['kind']
    with app.state.db.session(write=True) as session:
        row = session.get(Release, 1)
        row.document = {k: v for k, v in row.document.items() if k != 'kind'}
        session.get(Submission, 1).receipt = original
    assert post(client, body) == original
    assert client.get(PKG + '?kind=package').json()['items'] == [original['release']]
    assert client.get(original['url'] + '/manifest').content == body['raw'].encode()


def test_version_search_and_bundle(client):
    entries = {}
    for ver in ('1.10.0', '1.9.0', '1.2.0', '2.0.0'):
        entries[ver] = post(client, draft('base', version=ver))['release']
    client.post(DECIDE, headers=ADMIN, json={'action': 'withdraw', 'namespace': 'alice', 'id': 'base',
                                            'version': '2.0.0', 'reason': '撤回'})
    params = {'namespace': 'alice', 'id': 'base', 'sort': 'version', 'limit': 2}
    page = client.get(PKG, params=params).json()
    assert [row['version'] for row in page['items']] == ['1.10.0', '1.9.0']
    page = client.get(PKG, params=dict(params, cursor=page['next_cursor'])).json()
    assert page == {'items': [entries['1.2.0']], 'next_cursor': None}
    assert client.get(PKG, params={'sort': 'version'}).status_code == 400
    assert client.post(SUB, headers=ADMIN, json=draft(kind='bundle')).status_code == 422
    candidate = draft('kit', namespace='curator', deps=[entries['1.10.0']], kind='bundle')
    unexpected = candidate['raw'].replace('[]', f'[{{id: kit.Foo, resource_id: {uuid4()}, resource_version: 1.0.0, type: core.System, data: {{}}}}]')
    assert client.post(SUB, headers=ADMIN, json=dict(candidate, raw=unexpected, request_id=str(uuid4()))).status_code == 422
    doc = post(client, candidate)['release']
    assert doc['kind'] == 'bundle'
    assert client.get(PKG + '?kind=bundle').json()['items'] == [doc]
    assert doc not in client.get(PKG + '?kind=package').json()['items']


def test_auth(client):
    owner, _ = token(client, scope='owner')
    author, number = token(client, headers=owner)
    read, _ = token(client, scope='read', headers=owner)
    assert client.post(SUB, json=draft()).status_code == 401
    assert client.post(SUB, json=draft(), headers=read).status_code == 403
    assert client.post(SUB, json=draft(namespace='other'), headers=author).status_code == 403
    assert client.get(MOD + '/queue', headers=author).status_code == 403
    assert client.get('/v1/tokens', headers=author).status_code == 403
    assert client.post('/v1/tokens', headers=ADMIN, json={'namespace': 'official', 'scope': 'owner'}).status_code == 403
    body = draft()
    assert post(client, body, author) == post(client, body, owner)
    assert post(client, {**body, 'namespace': 'other'})['status'] == 'published'
    assert client.delete('/v1/tokens/' + str(number), headers=owner).status_code == 200
    assert client.post(SUB, json=body, headers=author).status_code == 401
    app.state.private = True
    assert client.get(PKG).status_code == 401
    assert client.get(PKG, headers=read).status_code == 200


def inspect(c, body, headers):
    return c.post(SUB + '/inspect', json={k: body[k] for k in ('namespace', 'raw')}, headers=headers)


def test_repost_and_space_ownership(client):
    alice, _ = token(client)
    bob, _ = token(client, 'bob')
    # UUID and its unpadded lowercase Base32 runtime name, fixed independently of the parser.
    uid = '0194a72e-7c80-7b25-8c6e-5f1a3d927846'
    name = 'pagkkolt4qb5slddol4nd3etyiy'
    raw = f'format: meanwhile.package/2\npackage_id: {uid}\nid: {name}\nversion: 1.0.0\nresources: []'
    assert client.get('/v1/info').json()['protocol'] == 'workshop.release/1'
    assert client.post('/v1/author-id', headers=alice, json={}).status_code in (404, 405)
    body = draft(raw=raw)
    assert inspect(client, body, bob).status_code == 403
    inspected = inspect(client, body, alice).json()
    assert (inspected['package_id'], inspected['id']) == (uid, name)
    mismatched = draft(raw=raw.replace(uid, str(uuid4())))
    assert inspect(client, mismatched, alice).status_code == 422
    assert client.post(SUB, headers=alice, json=mismatched).status_code == 422
    first = post(client, body, alice)['release']
    changed = draft(namespace='bob', raw=raw + '\n# new bytes')
    assert client.post(SUB, headers=bob, json=changed).status_code == 409
    app.state.review = True
    copy = post(client, draft(namespace='bob', raw=raw), bob)
    assert copy['status'] == 'pending' and copy['release']['release_digest'] == first['release_digest']
    verdict = {'action': 'approve', 'submission_id': copy['submission_id']}
    with app.state.db.session(write=True) as s:
        original = s.get(Namespace, 'bob').owner
        s.get(Namespace, 'bob').owner = s.get(Namespace, 'alice').owner
    assert client.post(DECIDE, headers=ADMIN, json=verdict).status_code == 403
    with app.state.db.session(write=True) as s:
        s.get(Namespace, 'bob').owner = original
    assert client.post(DECIDE, headers=ADMIN, json=verdict).json()['status'] == 'published'


def test_manifest_v2_required(client):
    raw = draft()['raw']
    uid = str(uuid5(NAMESPACE_URL, 'demo'))
    rid = str(uuid4())
    resource = raw.replace('[]', f'\n- id: demo.Action\n  type: core.Action\n  data: {{}}\n'
                           f'  resource_id: {rid}\n  resource_version: 2.0.0\n  coexistence: singleton')
    for invalid in ['id: demo\nversion: 1.0.0\nresources: []', raw.replace('package/2', 'package/1'),
                    raw.replace('format: meanwhile.package/2', ''), raw.replace(f'package_id: {uid}', ''),
                    raw.replace(uid, uid.upper()), raw.replace(uid, uid.replace('-', '')),
                    resource.replace(f'resource_id: {rid}', ''), resource.replace(rid, 'not-a-uuid'),
                    resource.replace('resource_version: 2.0.0', ''), resource.replace('2.0.0', '2.x'),
                    resource.replace('singleton', 'global')]:
        body = draft(raw=invalid)
        assert inspect(client, body, ADMIN).status_code == 422
        assert client.post(SUB, headers=ADMIN, json=body).status_code == 422
    result = post(client, draft(raw=resource))['release']
    assert result['package_id'] == uid and result['provides'][0]['resource_id'] == rid
    assert result['provides'][0]['resource_version'] == '2.0.0'


def test_invalid_does_not_occupy_version(client):
    body = draft()
    for change in [{'namespace': 'a' * 65}, {'rating': 'other'}, {'license': '  '}, {'raw': 'id: a\nid: b'},
                   {'raw': body['raw'] + 'requires: {life: 1.0.0}'}, {'raw': body['raw'] + 'extra: nope'},
                   {'raw': body['raw'].replace('demo', 'x' * 65)}, {'raw': body['raw'] + 'a: &a [*a]'}]:
        r = client.post(SUB, headers=ADMIN, json={**body, 'request_id': str(uuid4()), **change})
        assert r.status_code == 422, r.text
    huge = '树' * 700000
    assert client.post(SUB, headers=ADMIN, json=draft(raw=huge)).status_code == 413
    assert not client.get(PKG).json()['items']
    assert post(client, body)['status'] == 'published'


def test_dependencies(client):
    a = post(client, draft('base'))['release']
    b = post(client, draft('base', 'bob'))['release']
    missing = draft('child', deps=[a])
    missing['raw'] = missing['raw'].partition('dependency_ids:')[0]
    assert inspect(client, missing, ADMIN).status_code == 422
    for changed in [{'sha256': '0' * 64}, {'namespace': 'unknown'}, {'version': '1.0.1'}, {'package_id': str(uuid4())}]:
        body = draft('child', deps=[{**a, **changed}])
        assert client.post(SUB, headers=ADMIN, json=body).status_code == 422
    child = post(client, draft('child', deps=[a]))['release']
    for deps in ([child, b], [a]):
        body = draft('root' if len(deps) > 1 else 'base', 'new', deps)
        assert client.post(SUB, headers=ADMIN, json=body).status_code == 422


def test_byte_boundary_and_invalid_replay(client):
    prefix = draft()['raw'] + '# \\u0000 原文\n#'
    raw = prefix + 'x' * ((2 << 20) - len(prefix.encode()))
    body = draft(raw=raw + 'x')
    error = client.post(SUB, headers=ADMIN, json=body)
    assert error.status_code == 413
    assert client.post(SUB, headers=ADMIN, json=body).json() == error.json()
    body['raw'] = raw
    assert client.post(SUB, headers=ADMIN, json=body).status_code == 409
    result = post(client, draft(raw=raw))
    assert client.get(result['url'] + '/manifest').content == raw.encode()


def test_expiry_and_bad_input(client):
    headers, number = token(client)
    with app.state.db.session(write=True) as session:
        session.get(Token, number).expires = 1
    assert client.get('/v1/me', headers=headers).status_code == 401
    assert client.post(SUB, headers=ADMIN, json=draft(description='\x00')).status_code == 422
    assert client.post(SUB, headers=ADMIN, json=draft(raw='[' * 2000)).status_code == 422
    assert client.post(SUB, headers=ADMIN, json=draft(request_id='abc')).status_code == 422
    assert client.post(SUB, headers=ADMIN, json=draft(namespace='Upper')).status_code == 422
    assert client.post(SUB, headers=ADMIN, json=draft(raw='id: a\nversion: 1.0.0\nresources: []\nrequires: {life: 1.0.0}',
        requires={'life': {'namespace': 'official', 'version': '1.0.0', 'sha256': '0' * 64}})).status_code == 422


def test_review_and_withdraw(client):
    app.state.review = True
    author, _ = token(client)
    body = draft()
    first = post(client, body, author)
    assert first['status'] == 'pending'
    assert client.get(first['url']).status_code == client.get(first['url'] + '/manifest').status_code == 404
    assert not client.get(PKG).json()['items']
    assert client.get(MOD + '/submissions/1', headers=ADMIN).json()['raw'] == body['raw']
    verdict = {'action': 'reject', 'submission_id': first['submission_id'], 'reason': '许可错误'}
    assert client.post(DECIDE, headers=author, json=verdict).status_code == 403
    assert client.post(DECIDE, headers=ADMIN, json=verdict).json()['status'] == 'rejected'
    assert post(client, body, author) == first
    assert client.get(SUB + '/' + body['request_id'], headers=author).json()['reason'] == '许可错误'
    second = post(client, draft(), author)
    verdict = {'action': 'approve', 'submission_id': second['submission_id']}
    approved = client.post(DECIDE, headers=ADMIN, json=verdict).json()['release']
    assert client.post(DECIDE, headers=ADMIN, json=verdict).status_code == 409
    app.state.review = False
    child = post(client, draft('child', deps=[approved]))
    other = post(client, draft('another', deps=[child['release'], approved]))
    app.state.review = True
    pending = post(client, draft('pending', deps=[other['release']]))
    complaint = {'namespace': 'alice', 'id': 'demo', 'version': '1.0.0', 'reason': '版权'}
    rid = client.post('/v1/reports', headers=author, json=complaint).json()['report_id']
    assert client.get(MOD + '/queue', headers=ADMIN).json()['reports'][0]['report_id'] == rid
    assert client.post(DECIDE, headers=ADMIN, json={**complaint, 'action': 'withdraw'}).status_code == 200
    for receipt, status in ((second, 'withdrawn'), (child, 'blocked'), (other, 'blocked')):
        assert client.get(receipt['url']).json()['status'] == status
        assert client.get(receipt['url'] + '/manifest').status_code == 410
    verdict['submission_id'] = pending['submission_id']
    assert client.post(DECIDE, headers=ADMIN, json=verdict).status_code == 422
    assert client.post(SUB, headers=author, json=draft()).status_code == 409
    decision = {'action': 'resolve', 'report_id': rid, 'reason': '已下架'}
    assert client.post(DECIDE, headers=ADMIN, json=decision).status_code == 200
    assert client.get(MOD + '/audit', headers=ADMIN).json()['items'][0]['action'] == 'resolve'


def test_races(client):
    def send(body):
        return client.post(SUB, headers=ADMIN, json=body)
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(send, [draft(), draft()])
        assert sorted([a.status_code, b.status_code]) == [200, 409]
        a, b = pool.map(send, [draft('retry')] * 2)
        assert a.status_code == b.status_code == 200 and a.json() == b.json()
