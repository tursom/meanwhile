import test from 'node:test';
import assert from 'node:assert/strict';
import { api, confirmSubmission, request, signOut, submissionPayload, subscribeEvents } from '../src/api.ts';
import { login } from './session.mjs';

test('logout aborts outstanding reads; late responses cannot affect the next account', async t => {
  await login(t, 'first');
  const delayed = Promise.withResolvers();
  const signals = [];
  const stub = t.mock.method(globalThis, 'fetch', (url, { signal, headers }) => {
    assert.equal(headers.get('Authorization'), 'Bearer first');
    if (url.endsWith('/logout')) return Promise.resolve(Response.json({}));
    signals.push(signal);
    return delayed.promise;
  });
  const old = api.listResources();
  await signOut();
  assert.ok(signals[0].aborted);
  stub.mock.restore();
  await login(t, 'second');
  delayed.resolve(new Response('', { status: 401 }));
  await assert.rejects(old, { name: 'AbortError' });
  t.mock.method(globalThis, 'fetch', async (_, { headers }) => Response.json(headers.get('Authorization')));
  assert.equal(await request('/me'), 'Bearer second');
});

test('session 401 closes the stream and never retries a business request anonymously', async t => {
  let closed = 0;
  await login(t, 'first', () => closed++);
  let stream;
  const stub = t.mock.method(globalThis, 'fetch', async (path, { signal, headers }) => {
    assert.equal(headers.get('Authorization'), 'Bearer first');
    if (path.endsWith('/events')) {
      stream = signal;
      return new Promise(resolve => signal.addEventListener('abort', () => resolve(new Response())));
    }
    return new Response('', { status: 401 });
  });
  const stop = subscribeEvents(() => assert.fail());
  await assert.rejects(api.listResources());
  assert.equal(closed, 1);
  assert.ok(stream.aborted);
  await assert.rejects(api.listResources(), { status: 401 });
  assert.equal(stub.mock.callCount(), 2);
  stop();
});

test('private package delete uses one strong ETag and the authenticated request', async t => {
  await login(t);
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/v1/resources/a%2Fb');
    assert.equal(options.method, 'DELETE');
    assert.equal(options.headers.get('If-Match'), '"abc123"');
    assert.equal(options.headers.get('Authorization'), 'Bearer test-session');
    return new Response(null, { status: 204 });
  });
  await api.deletePackage('a/b', 'abc123');
});

test('natural expiry cancels SSE backoff and clears the session', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 100000 });
  let closed = 0;
  await login(t, 'expiring', () => closed++);
  const stub = t.mock.method(globalThis, 'fetch', async () => { throw Error('offline'); });
  const stop = subscribeEvents(() => assert.fail());
  await new Promise(resolve => setImmediate(resolve));
  t.mock.timers.tick(1000);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(stub.mock.callCount(), 2);
  t.mock.timers.tick(300000);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(closed, 1);
  const count = stub.mock.callCount();
  t.mock.timers.tick(60000);
  assert.equal(stub.mock.callCount(), count);
  await assert.rejects(api.listSaves(), { status: 401 });
  stop();
});

test('author credentials never enter apply or replay payloads', async t => {
  await login(t);
  const payload = submissionPayload('v1', { draft: { intent: 'change' }, approval: 'digest' });
  const original = JSON.parse(payload);
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/v1/author/confirm');
    assert.deepEqual(JSON.parse(options.body), { ...original, confirm: true, password: 'test' });
    return Response.json({ confirmation: 'one-time' });
  });
  assert.deepEqual(JSON.parse(await confirmSubmission('/author/confirm', payload, 'test')),
    { ...original, confirmation: 'one-time' });
  assert.deepEqual(Object.keys(original).sort(), ['approval', 'draft', 'request_id', 'version']);
});
