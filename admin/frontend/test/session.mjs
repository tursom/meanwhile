import assert from 'node:assert/strict';
import { signIn, signOut } from '../src/api.ts';

export async function login(t, token = 'test-session', closed = () => {}) {
  const expires_at = Math.floor(Date.now() / 1000) + 300;
  const stub = t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (url === '/api/v1/auth/local') {
      assert.equal(options.headers.has('Authorization'), false);
      assert.equal(options.body, '{}');
      return Response.json({ token, expires_at });
    }
    assert.equal(url, '/api/v1/me');
    assert.equal(options.headers.get('Authorization'), `Bearer ${token}`);
    return Response.json({ credential_kind: 'session', login_method: 'local', expires_at });
  });
  await signIn('local', {}, new AbortController().signal, closed);
  stub.mock.restore();
  t.after(() => signOut(true));
}
