import test from 'node:test'
import assert from 'node:assert/strict'
import { activate, closeTab, emptyCanvas, instance, restoreCanvas, serializeCanvas, tabTitle, togglePin } from '../src/studio/tabs.ts'
import { canvasKey, layoutKey, clearStudioSession } from '../src/studio/storage.ts'

const pages = {
  home: { title: '看板' },
  actor: { title: '角色', title_template: '角色 · $actor', params: { actor: { type: 'ref(node)' } } },
  term: { title: '条款', params: { term: { type: 'str' } } },
}
const config = { workspace: { pages, default_tabs: [{ page: 'home', pinned: true }, { page: 'home' }] } }
const home = instance(pages, 'main', 'home', {}, true)
const a = instance(pages, 'main', 'actor', { actor: '张三' })
const b = instance(pages, 'main', 'actor', { actor: '李四' })

test('工作区删除清理所有分支和布局，退出只清当前账号的页面会话', t => {
  function storage() {
    return { removeItem(key) { delete this[key] } }
  }
  const local = storage(), tab = storage()
  for (const [key, value] of Object.entries({ localStorage: local, sessionStorage: tab })) {
    const original = Object.getOwnPropertyDescriptor(globalThis, key)
    Object.defineProperty(globalThis, key, { configurable: true, value })
    t.after(() => { if (original) Object.defineProperty(globalThis, key, original); else delete globalThis[key] })
  }
  for (const user of ['a', 'aa']) for (const id of ['w', 'w2']) {
    local[layoutKey(user, id)] = 'layout'
    for (const branch of ['side', 'main']) tab[canvasKey(user, id, '1', branch, 'main')] = 'tabs'
  }
  clearStudioSession('a', 'w')
  assert.equal(local[layoutKey('a', 'w')], undefined)
  assert.equal(tab[canvasKey('a', 'w', '1', 'side', 'main')], undefined)
  assert.equal(tab[canvasKey('a', 'w2', '1', 'side', 'main')], 'tabs')
  clearStudioSession('a')
  assert.equal(local[layoutKey('a', 'w2')], 'layout')
  assert.equal(tab[canvasKey('a', 'w2', '1', 'main', 'main')], undefined)
  assert.equal(tab[canvasKey('aa', 'w', '1', 'main', 'main')], 'tabs')
})

test('同类型身份去重，不以显示字符串或全局变量代替页面身份', () => {
  let s = restoreCanvas(config, 'main', null)
  assert.deepEqual(s.open_tabs, [home])
  s = activate(activate(s, a), b)
  const same = instance(pages, 'main', 'actor', a.params)
  assert.equal(same.id, a.id)
  assert.equal(tabTitle(a, pages.actor), '角色 · 张三')
  assert.equal(activate(s, same).open_tabs.length, 3)
  assert.notEqual(instance(pages, 'other', 'actor', { actor: '张三' }).id, a.id)
  assert.throws(() => instance(pages, 'main', 'actor', {}), /缺少参数/)
  assert.throws(() => instance(pages, 'main', 'home', { actor: 'a' }), /未知参数/)
  assert.throws(() => instance(pages, 'main', 'gone'), /移除/)
})

test('固定区稳定，关闭当前激活右邻；关闭最后一页后刷新不重新打开默认页', () => {
  let s = [home, a, b].reduce(activate, emptyCanvas())
  s = togglePin(s, b)
  assert.deepEqual(s.open_tabs.map(t => t.id), [home.id, b.id, a.id])
  assert.equal(closeTab(s, b.id), s)
  s = togglePin(s, s.open_tabs[1])
  s = closeTab(s, b.id)
  assert.equal(s.active_tab_id, a.id)
  s = closeTab(s, a.id)
  assert.equal(s.active_tab_id, home.id)
  s = closeTab(togglePin(s, home), home.id)
  assert.deepEqual(restoreCanvas(config, 'main', serializeCanvas(s, pages, 'main', new Set())), emptyCanvas())
  assert.deepEqual(restoreCanvas(config, 'main', '{'), restoreCanvas(config, 'main', null))
})

test('会话默认不保存实体；仅对可核验实例恢复获准的同作用域 ID，拒绝任意文本、临时引用和签名变更', () => {
  const foreign = instance(pages, 'other', 'actor', { actor: '远端' })
  const transient = instance(pages, 'main', 'actor', { actor: { t: 'ref', v: { origin: 'ephemeral', overlay: 8, id: { id: '临时', kind: 'node' } } } })
  const term = instance(pages, 'main', 'term', { term: '条款正文' })
  const s = [home, a, b, foreign, transient, term].reduce(activate, emptyCanvas())
  const serialized = serializeCanvas(s, pages, 'main', new Set([a.id, foreign.id, transient.id, term.id]))
  assert.doesNotMatch(serialized, /李四|远端|临时|条款正文|角色 ·|persistent/)
  assert.deepEqual(restoreCanvas(config, 'main', serialized).open_tabs, [home])
  const remembered = new Set()
  const restored = restoreCanvas(config, 'main', serialized, remembered)
  assert.deepEqual(restored.open_tabs, [home, a])
  assert.deepEqual(remembered, new Set([a.id]))
  assert.equal(restored.unbound.length, 4)
  const changed = { workspace: { pages: { home: pages.home, actor: pages.term }, default_tabs: [] } }
  assert.deepEqual(restoreCanvas(changed, 'main', serialized, remembered).open_tabs, [home])
})
