import { test, expect, type Page } from '@playwright/test'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

async function login(page: Page) {
  await page.goto('/')
  await page.getByLabel('账号').fill('tester')
  await page.getByLabel('密码').fill('test-only-password')
  await button(page, '登录').click()
  await expect(page.getByText('已连接', { exact: true })).toBeAttached()
}

test('从内置剧本只读打开并另存为用户资源包，原标准包保持不变', async ({ page }) => {
  await login(page)
  await button(page, '资源库').click()
  await expect(page.getByText(/内置剧本模板（只读）/)).toBeVisible()

  await page.getByLabel('搜索已安装包').fill('劳驾')
  const nightbusCard = page.locator('.lib-pack-card').filter({ hasText: 'story.nightbus' })
  await expect(nightbusCard).toBeVisible()
  await expect(nightbusCard.getByRole('button', { name: /删除/ })).toHaveCount(0)
  await nightbusCard.getByRole('button', { name: '查看 / 基于此创作' }).click()

  await expect(page.getByText(/这是内置只读资源包/)).toBeVisible()
  await page.getByLabel('故事 / 资源包中文标题').fill('我的夜车改编')
  await button(page, '另存为我的资源包').click()

  const dialog = page.getByRole('dialog', { name: '另存为我的资源包' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByLabel(/新资源包编号/)).toHaveValue('my.nightbus')
  await dialog.getByRole('button', { name: '编译并另存' }).click()

  await expect(page.getByText('已另存为你的资源包 my.nightbus')).toBeVisible()
  await expect(page.locator('.lib-editor-bar').getByText('我的资源包')).toBeVisible()

  await button(page, '返回目录').click()
  await page.getByLabel('搜索已安装包').fill('nightbus')
  const myCard = page.locator('.lib-pack-card').filter({ hasText: 'my.nightbus' })
  await expect(myCard).toBeVisible()
  await expect(myCard.getByText('我的夜车改编')).toBeVisible()
  await expect(nightbusCard.getByText('劳驾，开一下门')).toBeVisible()
  await expect(nightbusCard.getByText('只读', { exact: true })).toBeVisible()

  // 验证编辑后的用户包可直接再次打开、修改设定卡片并原地保存。
  await myCard.getByRole('button', { name: '编辑' }).click()
  await page.getByRole('tab', { name: /设定卡片/ }).click()
  await button(page, '新增卡片').click()

  // 阶段 3：开局布置画布新增地点并连接路线。
  await page.getByRole('tab', { name: '开局布置' }).click()
  await expect(page.getByRole('img', { name: '开局地点与路线画布' })).toBeVisible()
  await button(page, '新增地点').click()
  await page.getByLabel('地点名称').fill('山茶歇室')

  // 阶段 3：操作与事件联动图 + 积木式新建操作。
  await page.getByRole('tab', { name: /操作与事件/ }).click()
  await expect(page.getByRole('img', { name: '操作与事件联动图' })).toBeVisible()
  await button(page, '积木式新建操作').click()
  await page.getByLabel('中文按钮名').fill('倒茶')
  await page.getByLabel('英文操作标识').fill('PourTea')
  await button(page, '添加条件').click()
  await page.locator('.lib-builder-panel').getByRole('combobox').nth(1).selectOption('has')
  await page.locator('.lib-builder-panel').getByRole('combobox').nth(2).selectOption('PassengerCard')
  const effRow = page.locator('.lib-builder-panel .lib-block-row').last()
  await effRow.getByRole('combobox').nth(1).selectOption('PassengerCard')
  await effRow.getByPlaceholder('属性名').fill('gesture')
  await effRow.getByPlaceholder('新值').fill('端起热茶')
  await button(page, '加入操作列表').click()

  // Batch 1 实际逻辑可视化：在新建的 PourTea 操作里直接用竖向步骤流加「掷骰随机」。
  const pourCard = page.locator('.lib-block-card').filter({ hasText: 'PourTea' })
  await expect(pourCard).toBeVisible()
  await pourCard.getByRole('button', { name: '掷骰随机' }).click()
  await expect(pourCard.getByText(/从 1 到 100 随机取一个整数/)).toBeVisible()

  await button(page, '保存').click()
  await expect(page.getByText('my.nightbus 已通过编译并保存')).toBeVisible()

  // 阶段 4：看板预览（确认另存副本时自动同步了 studio.yaml 引用）。
  await page.getByRole('tab', { name: '看板预览' }).click()
  await expect(page.getByText(/看板引用校验通过/)).toBeVisible()
  await expect(page.getByText('山脊驿站 · 主持人')).toBeVisible()

  // 确认保留的高级源码和可视化改动都已完整落盘。
  await button(page, '查看源码').click()
  await expect(page.getByLabel('源码预览')).toContainText('pack my.nightbus @1')
  await expect(page.getByLabel('源码预览')).toContainText('component NewCard on node')
  await expect(page.getByLabel('源码预览')).toContainText('山茶歇室')
  await expect(page.getByLabel('源码预览')).toContainText('action PourTea')
  await expect(page.getByLabel('源码预览')).toContainText('let roll = random(1, 100)')

  // 阶段 4：一键试运行临时沙盒并跳转世界工作台。
  await button(page, '试运行').click()
  const playtest = page.getByRole('dialog', { name: '启动试运行沙盒' })
  await expect(playtest).toBeVisible()
  await expect(playtest.getByLabel(/初始节点/)).toHaveValue(/passenger/)
  await playtest.getByRole('button', { name: '立即启动试运行' }).click()
  await expect(page.locator('.active-save')).toContainText('试玩-nightbus-')
  await expect(page.getByRole('button', { name: '世界工作台' })).toHaveAttribute('aria-current', 'page')
})

test('无 .mw 源码的 YAML 用户包也可以直接用可视化编辑器打开并保存', async ({ page }) => {
  await login(page)
  await button(page, '资源库').click()
  await page.getByLabel('蓝图 YAML / JSON').fill(`format: meanwhile.blueprint/2
pack: {id: my.yaml_story, version: 1}
requires: [{id: std.spatial, version: 1}]
components:
  Character:
    target: node
    fields:
      role: {type: str}
actions:
  Start:
    required_perm: write
    body:
      - op: create_node
        bind: n0
        id: '"scene_gate"'
        components:
          std.spatial.Scene: {name: '"山门"'}
      - op: create_node
        bind: n1
        id: '"scene_hall"'
        components:
          std.spatial.Scene: {name: '"大殿"'}
      - op: create_edge
        bind: e0
        id: '"route_gate_hall"'
        from: n0
        to: n1
        components:
          std.spatial.Passage: {open: 'true'}
          std.spatial.Route: {a: n0, b: n1, bidirectional: 'true'}
`)
  await button(page, '编译并保存').click()
  await expect(page.getByText('my.yaml_story 已通过编译并保存')).toBeVisible()

  const card = page.locator('.lib-pack-card').filter({ hasText: 'my.yaml_story' })
  await card.getByRole('button', { name: '编辑', exact: true }).click()
  await expect(page.getByRole('img', { name: '开局地点与路线画布' })).toBeVisible()
  await button(page, '新增地点').click()
  await page.getByRole('tab', { name: /简介与主持手册/ }).click()
  await page.getByLabel('故事中文标题').fill('山门旧事')
  await button(page, '保存').click()
  await expect(page.getByText('my.yaml_story 已通过编译并保存')).toBeVisible()
})
