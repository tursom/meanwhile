from concurrent.futures import ThreadPoolExecutor

import pytest

from registry.backend import community
from registry.backend.db import Blob, Release
from registry.tests.test_registry import ADMIN, DECIDE, client, draft, post, site, token

BASE = '/v1/community'
PACKAGES = BASE + '/packages'
DEMO = BASE + '/releases/alice/demo/1.0.0'
AUTHOR = BASE + '/authors/alice'
MOD = BASE + '/moderation'


def get(c, url, headers=None, **params):
    reply = c.get(url, headers=headers, params=params)
    assert reply.status_code == 200, reply.text
    return reply.json()


def send(c, url, headers, **body):
    reply = c.post(url, headers=headers, json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


@pytest.fixture
def owner(client):
    return token(client, 'bob', 'owner')[0]


def version(c, ver):
    return post(c, draft(raw=f'id: demo\nversion: {ver}\nresources: []'))['release']


def test_private_profile_and_delegation(client, owner):
    c = client
    post(c, draft())
    profile = {'display_name': '小林', 'bio': '组合包 <img src=x>'}
    send(c, BASE + '/me', owner, **profile)
    public = get(c, BASE + '/authors/bob')
    assert public == dict(profile, namespace='bob', mine=False, following=False, followers=0)
    assert c.post(BASE + '/me', headers=owner, json=dict(profile, user=1)).status_code == 422
    assert c.post(BASE + '/me', headers=owner, json=dict(profile, bio='\0')).status_code == 422
    assert c.post(AUTHOR + '/follow', json={'enabled': True}).status_code == 401
    assert c.post(BASE + '/authors/bob/follow', headers=owner, json={'enabled': True}).status_code == 422
    send(c, DEMO + '/mark', owner, kind='favorite', enabled=True)
    assert get(c, DEMO, owner)['favorite'] and not get(c, DEMO)['favorite']
    c.app.state.private = True
    for url in (PACKAGES, DEMO, DEMO + '/posts', AUTHOR, BASE + '/feed', BASE + '/me', BASE + '/following'):
        assert c.get(url).status_code == 401
    for scope in ('read', 'publish'):
        delegated, tid = token(c, 'bob', scope, owner)
        assert not get(c, DEMO, delegated)['favorite']
        for url in ('/me', '/feed', '/following', '/packages?view=favorites', '/packages?view=subscriptions'):
            assert c.get(BASE + url, headers=delegated).status_code == 403
        for url, body in [(BASE + '/me', profile), (AUTHOR + '/follow', {'enabled': True}),
                          (DEMO + '/mark', {'kind': 'favorite', 'enabled': False}),
                          (DEMO + '/posts', {'stars': 4}), (DEMO + '/posts', {'text': '评论'}),
                          (BASE + '/feed/seen', {'through': 1})]:
            assert c.post(url, headers=delegated, json=body).status_code == 403
        assert c.delete(f'/v1/tokens/{tid}', headers=owner).is_success
        assert c.get(PACKAGES, headers=delegated).status_code == 401


def test_feed_watermarks_and_recommendations(client, owner):
    c = client
    post(c, draft())
    send(c, AUTHOR + '/follow', owner, enabled=True)
    send(c, DEMO + '/mark', owner, kind='subscription', enabled=True)
    assert not get(c, BASE + '/feed', owner)['items']
    new = version(c, '2.0.0')
    send(c, AUTHOR + '/follow', owner, enabled=True)
    send(c, DEMO + '/mark', owner, kind='subscription', enabled=True)
    assert get(c, BASE + '/me', owner)['unread'] == 1
    assert get(c, BASE + '/following', owner)['items'][0]['namespace'] == 'alice'
    assert get(c, AUTHOR, owner)['followers'] == 1
    first = get(c, BASE + '/feed', owner)['items'][0]
    assert first['unread'] and first['release'] == new
    other = post(c, draft('kit', deps=[new], kind='bundle'))['release']
    post(c, draft('third', namespace='charlie'))
    assert get(c, PACKAGES, owner, view='recommended')['items'][0]['release'] == other
    assert get(c, PACKAGES, owner, view='subscriptions')['items'][0]['release'] == new
    assert not get(c, PACKAGES, owner, view='favorites')['items']
    send(c, BASE + '/feed/seen', owner, through=first['id'])
    assert get(c, BASE + '/me', owner)['unread'] == 1
    page = get(c, BASE + '/feed', owner, limit=1)
    assert page['items'][0]['release'] == other
    assert not get(c, BASE + '/feed', owner, before=page['next_before'])['items'][0]['unread']
    send(c, AUTHOR + '/follow', owner, enabled=False)
    assert get(c, BASE + '/me', owner)['unread'] == 0
    assert len(get(c, BASE + '/feed', owner)['items']) == 1
    send(c, DEMO + '/mark', owner, kind='subscription', enabled=False)
    assert not get(c, BASE + '/feed', owner)['items']


def test_reviews_and_moderation(client, owner):
    c = client
    post(c, draft())
    version(c, '2.0.0')
    for bad in [{'stars': 0}, {'stars': 6}, {'stars': True}, {'text': ' '}, {'text': 'x' * 2001}]:
        assert c.post(DEMO + '/posts', headers=owner, json=bad).status_code == 422
    c.app.state.review = True
    review = send(c, DEMO + '/posts', owner, stars=2, text='旧稿')
    assert review['status'] == 'pending'
    assert get(c, DEMO)['score'] is None
    assert not get(c, DEMO + '/posts', kind='reviews')['items']
    assert c.get(MOD, headers=owner).status_code == 403
    old = get(c, MOD, ADMIN)['items'][0]
    revised = send(c, DEMO.replace('1.0.0', '2.0.0') + '/posts', owner, stars=4, text='改稿')
    assert review == revised
    url = MOD + '/' + str(review['id'])
    verdict = {'status': 'visible', 'updated': old['updated']}
    assert c.post(url, headers=owner, json=verdict).status_code == 403
    assert c.post(url, headers=ADMIN, json=verdict).status_code == 409
    send(c, url, ADMIN, status='visible', updated=get(c, MOD, ADMIN)['items'][0]['updated'])
    c.app.state.review = False
    send(c, DEMO + '/posts', ADMIN, stars=5)
    assert get(c, DEMO)['score'] == 4.5
    assert get(c, PACKAGES, view='top')['items'][0]['reviews'] == 2
    item = get(c, DEMO + '/posts', owner, kind='reviews')['items'][1]
    assert item['version'] == '2.0.0' and item['mine']
    send(c, url, ADMIN, updated=item['updated'], status='hidden', reason='重复')
    assert get(c, DEMO)['score'] == 5
    assert 'text' not in get(c, DEMO, owner)['review']
    assert c.post(DEMO + '/posts', headers=owner, json={'stars': 1}).status_code == 403
    assert get(c, '/v1/moderation/audit', ADMIN)['items'][0]['action'] == 'community_hidden'


def test_replies_scoped_to_visible_root(client, owner):
    c = client
    post(c, draft())
    version(c, '2.0.0')
    url = DEMO + '/posts'
    parent = send(c, url, owner, text='初评')['id']
    reply = send(c, url, ADMIN, text='回复', parent=parent)['id']
    assert get(c, url, limit=1)['items'][0]['parent']['text'] == '初评'
    assert get(c, url, before=reply)['items'][0]['id'] == parent
    for target, number in [(url, reply), (url.replace('1.0.0', '2.0.0'), parent),
                           (url, send(c, url, owner, stars=3)['id'])]:
        assert c.post(target, headers=owner, json={'text': 'x', 'parent': number}).status_code == 404
    initial = get(c, url)['items'][1]
    send(c, f'{MOD}/{parent}', ADMIN, status='hidden', updated=initial['updated'], reason='广告')
    assert not get(c, url, owner)['items']
    assert c.post(url, headers=ADMIN, json={'text': 'x', 'parent': parent}).status_code == 404
    hidden = get(c, MOD, ADMIN, status='hidden')['items'][0]
    send(c, f'{MOD}/{parent}', ADMIN, status='visible', updated=hidden['updated'])
    assert len(get(c, url)['items']) == 2


def test_downloads_rank_and_takedown(client, owner):
    c = client
    receipt = post(c, draft())
    send(c, AUTHOR + '/follow', owner, enabled=True)
    send(c, DEMO + '/mark', owner, kind='favorite', enabled=True)
    send(c, DEMO + '/posts', owner, stars=4)
    send(c, DEMO + '/posts', owner, text='评论')
    later = version(c, '2.0.0')
    post(c, draft('kit', deps=[receipt['release']], kind='bundle'))
    url = receipt['url'] + '/manifest'
    with ThreadPoolExecutor(4) as pool:
        assert all(r.is_success for r in pool.map(c.get, [url] * 6))
    assert c.get(url.replace('1.0.0', '2.0.0')).is_success
    with pytest.raises(RuntimeError), c.app.state.db.session(write=True) as s:
        community.record_download(s, s.get(Release, 1))
        raise RuntimeError('rollback')
    with c.app.state.db.session(write=True) as s:
        s.get(Blob, receipt['release']['sha256']).raw = b'bad'
    assert c.get(url).status_code == 503
    assert get(c, DEMO)['version_downloads'] == 6
    page = get(c, PACKAGES, view='popular', limit=1)
    assert page['items'] == [dict(release=later, downloads=7, favorites=1, score=4, reviews=1)]
    assert get(c, PACKAGES, view='popular', offset=page['next_offset'])['items'][0]['release']['id'] == 'kit'
    send(c, DECIDE, ADMIN, action='withdraw', namespace='alice', id='demo', version='1.0.0', reason='撤回')
    assert c.get(url).status_code == 410
    for path in (DEMO, DEMO.replace('demo', 'kit')):
        assert c.get(path).status_code == c.get(path + '/posts').status_code == 410
        assert c.post(path + '/posts', headers=ADMIN, json={'text': 'x'}).status_code == 410
        assert c.post(path + '/mark', headers=owner, json={'kind': 'favorite', 'enabled': True}).status_code == 410
    assert get(c, PACKAGES, owner, view='favorites')['items'] == [
        dict(release=later, downloads=1, favorites=1, score=None, reviews=0)]
    assert [i['release'] for i in get(c, BASE + '/feed', owner)['items']] == [later]
    assert get(c, DEMO.replace('1.0.0', '2.0.0'), owner)['review'] is None
    assert not get(c, MOD, ADMIN, status='visible')['items']
