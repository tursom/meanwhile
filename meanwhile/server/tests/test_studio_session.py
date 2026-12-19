"""Studio cookie transport is opt-in and still uses the normal session registry."""
import json
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from meanwhile.server.testing import ephemeral_server


def test_studio_session_requires_its_own_selector_and_same_origin():
    with ephemeral_server(mode='multi') as server:
        def call(path, headers, data=None, status=200):
            req = Request(server.url + '/api/v2/' + path, json.dumps(data).encode() if data is not None else None,
                          headers={'Content-Type': 'application/json', **headers})
            try:
                result = build_opener(ProxyHandler({})).open(req, timeout=5)
            except HTTPError as exc:
                result = exc
            with result:
                assert result.status == status
                return json.load(result), result.headers.get('set-cookie', '')

        login = {'login': 'tester', 'password': 'test-only-password'}
        header = 'X-Meanwhile-Studio'
        call('auth/login', {header: 'login', 'Origin': 'https://other.invalid'}, login, 401)
        bearer, cookie = call('auth/login', {}, login)
        assert bearer['token'] and not cookie
        session, cookie = call('auth/login', {header: 'login-secure', 'Origin': server.url}, login)
        assert 'token' not in session
        assert all(attr in cookie for attr in ('HttpOnly', 'SameSite=strict', 'Secure', 'Path=/api/v2/'))
        assert 'Max-Age' not in cookie and 'expires=' not in cookie.lower()
        credentials = {header: session['id'], 'Cookie': cookie.split(';')[0]}
        assert call('me', credentials)[0]['scope'] == 'session'
        call('me', {'Cookie': credentials['Cookie']}, status=401)
        call('me', {header: session['id']}, status=401)
        call('me', {**credentials, 'Authorization': 'Bearer ' + bearer['token']}, status=401)
        call('me', {**credentials, 'Sec-Fetch-Site': 'same-site'}, status=401)
        call('me', {**credentials, 'Cookie': 'mw_session_' + session['id'] + '=' + bearer['token']}, status=401)
        call('auth/logout', {**credentials, 'Origin': 'null'}, {}, 401)
        _, deletion = call('auth/logout', credentials, {})
        assert 'Max-Age=0' in deletion
        call('me', credentials, status=401)
        assert call('me', {'Authorization': 'Bearer ' + bearer['token']})[0]['scope'] == 'session'
