import test, { after } from 'node:test'
import assert from 'node:assert/strict'
import { setImmediate } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

// Use the project's TSX loader, without starting an HTTP server or a browser.
const vite = await createServer({
  root: fileURLToPath(new URL('..', import.meta.url)), configFile: false, envFile: false,
  server: { middlewareMode: true, hmr: false, ws: false, watch: null }, esbuild: { jsx: 'automatic' },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { ActionSession } = await vite.ssrLoadModule('/src/studio/ActionRunner.tsx')
const { StudioError } = await vite.ssrLoadModule('/src/studio/client.ts')
const { Workbench, Receipts, ResumePanel } = await vite.ssrLoadModule('/src/studio/Workbench.tsx')

const committed = { status: 'committed', revision: 4, deliveries: [], view_version: [], view_data: { t: 'null' }, replayed: false }
const preview = { preview: { ...committed, revision: 3 }, approval: 'synthetic-approval' }
const suspended = continuation => ({ status: 'suspended', continuation, search_requests: [], overlay_requests: [],
  barriers: [{ task_id: 'task', reason: 'check', target_scope: 'west', input_slice: { t: 'null' } }] })
const reply = continuation => ({ continuation, payload: { kind: 'barrier_replies', replies: { task: { t: 'bool', v: true } } } })
const failure = retryable => new StudioError({ code: 'INVALID_CONTINUATION', detail: 'bad reply', written: false, context: { retryable } })
function setup(t, methods) {
  const events = []
  const config = { labels: { ops: { Create: '创建' }, params: { node: '指定节点' } } }
  const session = new ActionSession({
    client: { id: 'test', capabilities: { author: true }, ...methods },
    schema: { ops: { actions: {
      Create: { params: { node: 'ref(node)' }, required_perm: 'author' },
      Run: { params: {}, required_perm: 'read' },
      ...Object.fromEntries(['approve', 'system_sync', 'export', 'other'].map(required_perm => [required_perm, { required_perm, params: {} }])),
    }, queries: { Search: {} } }, views: { Overlay: {} } },
    config, branch: 'side', revision: 3, scope: 'west', lock: 'L',
    committed: () => events.push('commit'), reveal: id => events.push(id),
  })
  const detach = session.attach(() => {})
  t.after(detach)
  const editor = () => renderToStaticMarkup(createElement(Workbench, { session, config }))
  const tasks = () => renderToStaticMarkup(createElement(ResumePanel, { session }))
  return { session, events, editor, tasks, detach }
}

test('按摘要和宿主能力禁用受限动作，不回退 apply', async t => {
  let calls = 0
  const { session, editor } = setup(t, { capabilities: { author: false }, apply: () => ++calls, authorPreview: () => ++calls })
  for (const op of ['Create', 'approve', 'export', 'system_sync', 'other']) {
    session.select(op)
    assert.match(editor(), /<button class="primary" disabled/)
    await session.execute()
  }
  session.openAction('Search', {})
  assert.match(editor(), /不是可用动作/)
  assert.equal(calls, 0)
})

test('看板和原始台共享同一只读任务，关闭看板后仍可从续算窗完成并核对回执', async t => {
  let requests = 0
  const { session, tasks } = setup(t, {
    capabilities: { author: false },
    query: async () => {
      requests++
      return { status: 'needs_search', continuation: 'pending', requests: [{ search_index: 'name' }] }
    },
    resume: async () => ({ status: 'done', revision: 3, complete: true, data: { t: 'int', v: 42 } }),
  })
  const read = session.reads.resource({ scope: 'west', mode: 'query', lock: 'L',
    body: { branch: 'side', at: 3, expected_lock_id: 'L', query: 'Search', params: {} } })
  const off = read.entry.subscribe(() => {})
  await setImmediate()
  off()
  assert.match(tasks(), /只读 · Search/)
  session.select('Search')
  await session.execute()
  assert.equal(session.reads.snapshot().length, 1)
  await session.resumeRead(session.reads.snapshot()[0], { continuation: 'pending', payload: { kind: 'search', results: [] } })
  await setImmediate()
  assert.equal(requests, 1)
  assert.equal(session.receipts.length, 1)
  assert.equal(session.receipts[0].result.data.v, 42)
})

test('工作台透传账号的现有事件流，隔离其他工作区、转发重连且可取消订阅', async () => {
  const { httpStudioClient } = await vite.ssrLoadModule('/src/studio/httpClient.ts')
  const { QueryCache } = await vite.ssrLoadModule('/src/cache.ts')
  const cache = new QueryCache()
  const client = httpStudioClient('a', {}, cache)
  const events = []
  const off = client.subscribe(e => events.push(e))
  const change = { topic: 'workspace.studio', workspace_id: 'a', branch: 'side' }
  cache.invalidate({ ...change, workspace_id: 'b' })
  cache.invalidate(change)
  cache.reconnect()
  off()
  cache.invalidate(change)
  assert.deepEqual(events, [change, null])
})

test('复制跨域引用；旧预演迟到不可确认，勾选与原稿在重挂后仍一致', async t => {
  const delayed = Promise.withResolvers()
  const requests = []
  const { session, editor, events } = setup(t, {
    authorPreview: body => { requests.push(body); return requests.length === 1 ? delayed.promise : preview },
    authorApply: body => { requests.push(body); return committed },
  })
  const defaults = { node: { t: 'ref', v: { origin: 'persistent', id: { kind: 'node', id: 'A' }, scope: 'east' } } }
  session.openAction('Create', defaults, 'source-tab')
  defaults.node.v.id.id = 'B'
  const first = session.execute()
  assert.equal(requests[0].batch.commands[0].args.node.v.id.id, 'A')
  assert.match(editor(), /east/)
  assert.match(editor(), /source-tab/)
  assert.match(editor(), /指定节点/)
  session.edit({ fields: { node: 'new' } })
  await session.execute()
  session.check(true)
  delayed.resolve({ ...preview, approval: 'old' })
  await first
  assert.notEqual(requests[0].batch.request_id, requests[1].batch.request_id)
  assert.match(editor(), /我已核对预演结果/)
  assert.match(editor(), /checked=""/)
  assert.doesNotMatch(editor(), /synthetic-approval/)
  await session.execute(true)
  assert.deepEqual(requests[2], { ...requests[1], confirm: true, approval: preview.approval })
  assert.deepEqual(events, ['builtin.action_runner', 'builtin.receipts', 'commit'])
})

test('不完整创世预演和版本变化均不能提交；未提交的高级 JSON 不随编辑器销毁', async t => {
  let applies = 0, result = { ...preview, preview: { ...preview.preview, complete: false } }
  const { session, editor } = setup(t, { authorPreview: () => result, authorApply: () => ++applies })
  session.edit({ fields: {}, json: '{"node":"new"}' })
  await session.execute()
  assert.match(editor(), /不完整/)
  assert.doesNotMatch(editor(), /确认应用/)
  result = preview
  await session.execute()
  session.check(true)
  session.update({ ...session.opts, revision: 4 })
  await session.execute(true)
  assert.equal(applies, 0)
  assert.match(editor(), /重新起草/)
  assert.match(editor(), /参数 JSON/)
  assert.doesNotMatch(editor(), /确认应用/)
})

test('缺参不发送；覆盖脏草稿须确认，改稿抛弃审批与请求 ID', async t => {
  const sent = []
  const { session } = setup(t, { authorPreview: body => { sent.push(body); return preview } })
  session.openAction('Create', {})
  await session.execute()
  assert.equal(sent.length, 0)
  session.edit({ fields: { node: 'A' } })
  await session.execute()
  session.check(true)
  globalThis.window = { confirm: () => false }
  t.after(() => { delete globalThis.window })
  session.openAction('Run', {})
  assert.equal(session.draft.checked, true)
  session.edit({ fields: { node: 'B' } })
  assert.equal(session.draft.review, undefined)
  assert.ok(!session.draft.checked)
  await session.execute()
  assert.notEqual(sent[0].batch.request_id, sent[1].batch.request_id)
})

test('未知写入阻止第二笔，显式重试仅重放原请求；旧客户端返回不触发新会话回调', async t => {
  const pending = Promise.withResolvers(), sent = []
  const { session, events, tasks, detach } = setup(t, { apply: body => {
    sent.push(body)
    if (sent.length === 1) throw new Error('timeout')
    return pending.promise
  } })
  session.select('Run')
  await session.execute()
  assert.match(tasks(), /写入结果未知/)
  await session.execute()
  assert.equal(sent.length, 1)
  const second = session.retry()
  await session.retry()
  assert.deepEqual(sent, [sent[0], sent[0]])
  assert.equal(sent[0].expected_lock_id, 'L')
  assert.equal(sent[0].expected_rev, 3)
  detach()
  pending.resolve(committed)
  await second
  assert.deepEqual(events, ['builtin.resume'])
})

test('挂起写入和两个只读任务独立；去重、逐轮换句柄、历史查询与降级警示', async t => {
  const queried = [], replies = []
  const { session, events, tasks } = setup(t, {
    apply: () => suspended('one'),
    query: body => {
      queried.push(body)
      return body.query === 'Search' ? { status: 'needs_search', continuation: 'q1', requests: [{ search_index: 'name' }] }
        : { status: 'needs_overlay', continuation: 'q2', requests: [{ evidence_ref: 'ref' }] }
    },
    resume: body => {
      replies.push(body)
      if (replies.length === 1) throw failure(true)
      if (body.continuation === 'one') return suspended('two')
      if (body.continuation === 'two') return committed
      return { status: 'done', revision: 3, complete: false, degraded: 'index lag', data: { t: 'list', v: [] } }
    },
  })
  session.select('Run')
  await session.execute()
  for (const name of ['Search', 'Overlay', 'Search']) {
    session.select(name)
    await session.execute()
  }
  await setImmediate()
  assert.equal(queried.length, 2)
  assert.deepEqual(queried[0], { branch: 'side', at: 3, expected_lock_id: 'L', query: 'Search', params: {} })
  assert.match(tasks(), /检索结果/)
  assert.match(tasks(), /覆盖层数据/)
  assert.match(tasks(), /确认完成屏障任务/)
  await session.resume(reply('one'))
  assert.match(tasks(), /可更正/)
  await session.resume(reply('one'))
  await session.resume(reply('one'))
  assert.equal(replies.length, 2)
  assert.ok(!events.includes('commit'))
  await session.resume(reply('two'))
  assert.equal(session.write, undefined)
  session.update({ ...session.opts, revision: 4 })
  const [search] = session.reads.snapshot()
  const body = { continuation: 'q1', payload: { kind: 'search', chunks: [{ kind: 'unavailable', reason: 'missing', search_index: 'name' }] } }
  await Promise.all([session.reads.resume(search, body), session.reads.resume(search, body)])
  await setImmediate()
  assert.deepEqual(replies, [reply('one'), reply('one'), reply('two'), body])
  assert.equal(session.reads.snapshot().length, 1)
  const receipts = renderToStaticMarkup(createElement(Receipts, { items: session.receipts, revision: 4 }))
  assert.match(receipts, /已提交 · 版本 4/)
  assert.match(receipts, /历史查询结果/)
  assert.match(receipts, /结果不完整 · 降级：index lag/)
})

test('确认未写入可按原 ID 更正后重试，written 未知时必须先核对', async t => {
  const sent = []
  const { session, editor, tasks } = setup(t, { apply: body => {
    sent.push(body)
    throw new StudioError({ code: 'BUDGET_EXCEEDED', detail: 'budget', written: sent.length === 1 ? false : null })
  } })
  session.select('Run')
  await session.execute()
  assert.match(editor(), /BUDGET_EXCEEDED/)
  assert.equal(session.write, undefined)
  await session.execute()
  assert.deepEqual(sent[1], sent[0])
  assert.match(tasks(), /写入结果未知/)
  assert.ok(session.canRetry)
  session.update({ ...session.opts, revision: 4 })
  await session.retry()
  assert.equal(sent.length, 2)
})

test('创世应用即使返回屏障也不保留普通续算入口', async t => {
  const { session, tasks, editor, events } = setup(t, { authorPreview: () => preview, authorApply: () => suspended('no-resume') })
  session.openAction('Create', { node: 'A' })
  await session.execute()
  session.check(true)
  await session.execute(true)
  assert.match(editor(), /不可续算/)
  assert.doesNotMatch(editor(), /确认应用/)
  assert.doesNotMatch(tasks(), /提交回复并续算/)
  assert.ok(!events.includes('commit'))
})

test('不可重试的续算及版本变更均停用写入句柄，保留核对入口', async t => {
  let calls = 0
  const sent = []
  const { session, tasks } = setup(t, {
    apply: body => { sent.push(body); return suspended(`handle${sent.length}`) },
    resume: () => { ++calls; throw failure(false) },
  })
  session.select('Run')
  await session.execute()
  await session.resume(reply('handle1'))
  await session.resume(reply('handle1'))
  assert.match(tasks(), /原句柄已停用/)
  assert.doesNotMatch(tasks(), /提交回复并续算/)
  await session.retry()
  assert.deepEqual(sent[1], sent[0])
  await session.resume(reply('handle1'))
  session.update({ ...session.opts, revision: 5 })
  await session.resume(reply('handle2'))
  assert.equal(calls, 1)
  assert.match(tasks(), /挂起写入已失效/)
})
