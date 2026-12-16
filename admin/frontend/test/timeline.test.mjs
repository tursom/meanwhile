import assert from 'node:assert/strict';
import test from 'node:test';
import { api, ApiError } from '../src/api.ts';
import { login } from './session.mjs';

test('save detail cursor continues without extra parameters, including on empty pages', async t => {
  await login(t);
  const page = { nodes: [], node_count: 300, next_cursor: 'older+/=' };
  t.mock.method(globalThis, 'fetch', async (path, { headers }) => {
    assert.equal(headers.get('Authorization'), 'Bearer test-session');
    assert.equal(path, '/api/v1/saves/a%2Fb/timeline?cursor=older%2B%2F%3D');
    return Response.json({ ...page, next_cursor: 'more' });
  });
  assert.deepEqual(await api.getSaveTimeline('a/b', { cursor: page.next_cursor, q: '', ancestor: undefined }),
    { ...page, next_cursor: 'more' });
});

test('timeline binds cursor to ancestor zero and search, and surfaces cursor rejection without retry', async t => {
  await login(t);
  const query = { limit: 15, ancestor: 0, q: '雨 & 风', cursor: 'a+b/=' };
  const stub = t.mock.method(globalThis, 'fetch', async path => {
    const url = new URL(path, 'http://localhost');
    assert.deepEqual(Object.fromEntries(url.searchParams), { ...query, ancestor: '0', limit: '15' });
    return Response.json({ detail: '游标已过期' }, { status: 400 });
  });
  await assert.rejects(api.getSaveTimeline('demo', query), error =>
    error instanceof ApiError && error.status === 400 && error.message === '游标已过期');
  assert.equal(stub.mock.callCount(), 1);
});
