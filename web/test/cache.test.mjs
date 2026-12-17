import test from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate as tick } from 'node:timers/promises'
import { consumeEvents, QueryCache } from '../src/cache.ts'

const change = { topic: 'workspace.commit', workspace_id: '钟楼', branch: 'main', revision: 3, view_version: 'sha256:123' }
const key = { resource: 'timeline', topics: [change.topic], workspace: '钟楼', branch: 'main' }

test('topic, workspace, branch and cursor scopes isolate cached responses', async () => {
  const cache = new QueryCache()
  const entries = [{}, { cursor: 'page2' }, { topics: ['library.packs'] }, { workspace: 'other' }, { branch: 'alt' }].map(parts => {
    let loads = 0
    const entry = cache.entry({ ...key, ...parts }, async () => ++loads)
    entry.subscribe(() => {})
    return entry
  })
  await tick()
  assert.equal(cache.entry(key, () => assert.fail()), entries[0])
  cache.invalidate(change)
  await tick()
  assert.deepEqual(entries.map(e => e.snapshot().data), [2, 2, 1, 1, 1])
  cache.reconnect()
  await tick()
  assert.deepEqual(entries.map(e => e.snapshot().data), [3, 3, 2, 2, 2])
  cache.invalidate({ ...change, topic: 'workspace.deleted' })
  await tick()
  assert.deepEqual(entries.map(e => e.snapshot().data), [4, 4, 3, 2, 3])
})

test('out-of-order completion cannot replace a newer result, inactive entries reload lazily', async () => {
  const cache = new QueryCache()
  const loads = []
  const entry = cache.entry(key, signal => new Promise(resolve => loads.push({ signal, resolve })))
  const unsubscribe = entry.subscribe(() => {})
  const second = entry.subscribe(() => {})
  assert.equal(loads.length, 1)
  cache.invalidate(change)
  assert.equal(loads[0].signal.aborted, true)
  loads[1].resolve('fresh')
  loads[0].resolve('stale')
  await tick()
  assert.equal(entry.snapshot().data, 'fresh')
  unsubscribe(); second()
  cache.invalidate(change)
  assert.equal(loads.length, 2)
  assert.equal(entry.snapshot().data, undefined)
  entry.subscribe(() => {})
  assert.equal(loads.length, 3)
  cache.clear()
  assert.equal(loads[2].signal.aborted, true)
})

test('SSE supports split UTF-8, CRLF, keepalive and multiple frames; rejects malformed scope', async () => {
  const stream = s => new ReadableStream({ start(controller) {
    for (const b of new TextEncoder().encode(s)) controller.enqueue(Uint8Array.of(b))
    controller.close()
  } })
  const frame = JSON.stringify(change)
  const events = []
  await consumeEvents(stream(`: ready\n\ndata: ${frame}\r\n\r\n: heartbeat\n\ndata:${frame}\n\n`), e => events.push(e))
  assert.deepEqual(events, [change, change])
  await assert.rejects(consumeEvents(stream('data: {"topic":"workspace.commit"}\n\n'), () => assert.fail()), /事件格式/)
})
