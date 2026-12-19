import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

// Use the project's TSX/CSS loader in memory; no HTTP server or browser required.
const vite = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)), configFile: false, envFile: false,
  esbuild: { jsx: 'automatic' }, optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, watch: null, hmr: false },
})
const { dockLayout, placeWindow, dockSizes } = await vite.ssrLoadModule('/src/studio/IdeShell.tsx').finally(() => vite.close())

const tools = [
  ['atlas_dir', 'left'], ['inspector', 'right'], ['timeline', 'bottom'], ['variables', 'left'],
  ['action_runner', 'right'], ['receipts', 'bottom'], ['resume', 'bottom'], ['raw_workbench', 'hidden'],
].map(([id, default_dock]) => ({ id: `builtin.${id}`, builtin: `builtin.${id}`, default_dock }))
const initial = dockLayout(tools)

test('按位置优先激活内置窗；尊重默认位置和明确折叠，不将未知版本视为偏好', () => {
  assert.deepEqual(initial.active_window, { left: 'builtin.variables', right: 'builtin.action_runner', bottom: null })
  assert.deepEqual(initial.sizes, { left: 248, right: 368, bottom: 220 })
  const custom = tools.map(tool => tool.id === 'builtin.variables' ? { ...tool, default_dock: 'bottom' } : tool)
  assert.equal(dockLayout(custom).active_window.left, 'builtin.atlas_dir')
  const collapsed = { version: 1, active_window: { left: null, right: null, bottom: null } }
  assert.deepEqual(dockLayout(tools, collapsed).active_window, collapsed.active_window)
  assert.deepEqual(dockLayout(tools, { ...collapsed, version: 2 }), initial)
  assert.deepEqual(dockLayout([], initial).active_window, collapsed.active_window)
})

test('换位激活目标并补选原区，序列化后可恢复；移回默认位清除覆盖', () => {
  const timeline = placeWindow(tools, initial, 'builtin.timeline')
  const moved = placeWindow(tools, timeline, 'builtin.timeline', 'right')
  assert.equal(moved.active_window.bottom, 'builtin.receipts')
  assert.equal(moved.active_window.right, 'builtin.timeline')
  assert.deepEqual(moved.dock_overrides, { 'builtin.timeline': 'right' })
  assert.deepEqual(dockLayout(tools, JSON.parse(JSON.stringify(moved))), moved)
  assert.deepEqual(placeWindow(tools, moved, 'builtin.timeline', 'bottom'), timeline)
  assert.deepEqual(placeWindow(tools, moved, 'unknown'), moved)
})

test('隐藏与唤回：用户隐藏回默认位，配置隐藏也有可用入口，最后一窗离开后收起', () => {
  const hidden = placeWindow(tools, initial, 'builtin.resume', 'hidden')
  assert.equal(hidden.dock_overrides['builtin.resume'], 'hidden')
  const revealed = placeWindow(tools, hidden, 'builtin.resume')
  assert.equal(revealed.active_window.bottom, 'builtin.resume')
  assert.deepEqual(revealed.dock_overrides, {})
  const raw = tools.slice(-1)
  const opened = placeWindow(raw, dockLayout(raw), 'builtin.raw_workbench')
  assert.equal(opened.active_window.right, 'builtin.raw_workbench')
  assert.deepEqual(placeWindow(raw, opened, 'builtin.raw_workbench', 'hidden'), dockLayout(raw))
})

test('仅保留已注册 ID、有效位置和尺寸，过期或错区的活跃窗回退，不带入额外字段', () => {
  const restored = dockLayout(tools, {
    version: 1, dock_overrides: { removed: 'left', 'builtin.inspector': 'elsewhere', 'builtin.timeline': 'left' },
    active_window: { left: 'removed', right: 'builtin.variables', bottom: 'builtin.timeline' },
    sizes: { left: -1, right: 999, bottom: '999' }, draft: 'not layout data',
  })
  assert.deepEqual(restored, { ...initial, active_window: { ...initial.active_window, bottom: 'builtin.receipts' },
    dock_overrides: { 'builtin.timeline': 'left' }, sizes: { left: 220, right: 480, bottom: 220 } })
})

test('两侧同时扩展仍保留中心宽度；底部受容器和半屏双重限制，不改写首选尺寸', () => {
  const prefs = { ...initial, sizes: { left: 480, right: 480, bottom: 600 } }
  const measure = (width, height, active = prefs.active_window) => dockSizes({ area: { width, height, vh: 900 }, prefs, active, compact: false })
  for (const width of [960, 961, 1024, 1280, 1440]) {
    const { left, right, bottom } = measure(width, 500)
    assert.ok(left.value >= 220 && right.value >= 220)
    assert.ok(width - 80 - left.value - right.value >= 400)
    assert.equal(bottom.value, 320)
  }
  assert.equal(measure(960, 500, { ...prefs.active_window, right: null }).left.value, 480)
  assert.equal(measure(1440, 840).bottom.value, 450)
  assert.equal(measure(1440, 840).left.value, 480)
  assert.equal(prefs.sizes.bottom, 600)
})
