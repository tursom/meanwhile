import { test, expect, type Page } from '@playwright/test'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

async function login(page: Page) {
  await page.goto('/')
  await page.getByLabel('账号').fill('tester')
  await page.getByLabel('密码').fill('test-only-password')
  await button(page, '登录').click()
  await expect(page.getByText('已连接', { exact: true })).toBeAttached()
}

test('世界图支持新建任意节点和边、无引号编辑字段及级联删除', async ({ page }) => {
  await login(page)
  await button(page, '新建工作区').click()
  await page.getByLabel('工作区名称').fill('图编辑验证')
  await page.getByLabel('初始节点').fill('ward,passenger')
  await page.getByRole('checkbox', { name: /^story.nightbus / }).check()
  await button(page, '创建工作区').click()
  await button(page, '进入工作台').click()

  // Open the full World Graph page.
  await page.getByRole('button', { name: '打开 世界图' }).click()
  await expect(page.getByText(/2 节点 · 0 边/)).toBeVisible()

  // Create a new node with std.spatial.Scene (quote-free string input).
  await page.getByRole('button', { name: '节点', exact: true }).click()
  const nodeDialog = page.getByRole('dialog', { name: '新建节点' })
  await expect(nodeDialog).toBeVisible()
  await nodeDialog.getByLabel('节点 ID').fill('tea_room')
  await nodeDialog.getByLabel('添加组件').selectOption('std.spatial.Scene')
  await button(nodeDialog as unknown as Page, '添加组件').click()
  await nodeDialog.getByLabel('name', { exact: true }).fill('山茶歇室')
  await nodeDialog.getByRole('button', { name: '创建节点' }).click()
  await expect(nodeDialog).toBeHidden()
  await expect(page.getByText(/3 节点 · 0 边/)).toBeVisible()

  // Create an edge from tea_room -> ward using the inspector quick button.
  const inspector = page.locator('.sc-entity-inspector')
  await expect(inspector).toBeVisible()
  await expect(inspector.getByLabel('name', { exact: true })).toHaveValue('山茶歇室')
  await inspector.getByRole('button', { name: '以此为起点新建边' }).click()

  const edgeDialog = page.getByRole('dialog', { name: '新建边' })
  await expect(edgeDialog).toBeVisible()
  await edgeDialog.getByLabel('边 ID').fill('route_tea_ward')
  await expect(edgeDialog.getByLabel('起点节点')).toHaveValue('tea_room')
  await edgeDialog.getByLabel('终点节点').fill('ward')
  // Selecting std.spatial.Route auto-includes required std.spatial.Passage.
  await edgeDialog.getByLabel('添加组件').selectOption('std.spatial.Route')
  await edgeDialog.getByRole('button', { name: '添加组件' }).click()
  await edgeDialog.getByLabel('a', { exact: true }).fill('tea_room')
  await edgeDialog.getByLabel('b', { exact: true }).fill('ward')
  await edgeDialog.getByRole('button', { name: '创建边' }).click()
  await expect(edgeDialog).toBeHidden()
  await expect(page.getByText(/3 节点 · 1 边/)).toBeVisible()

  // Jump from edge inspector to endpoint node tea_room, edit its name without quotes, and save.
  await inspector.getByRole('button', { name: /tea_room/ }).click()
  await expect(inspector.getByLabel('name', { exact: true })).toHaveValue('山茶歇室')
  await inspector.getByLabel('name', { exact: true }).fill('夜班茶室')
  await inspector.getByRole('button', { name: '保存修改' }).click()
  await expect(inspector.getByText(/已保存 · 修订/)).toBeVisible()

  // Refresh the graph and confirm clicking the node & edge directly on the SVG opens the editor.
  await page.getByRole('button', { name: '刷新世界图' }).click()
  await expect(page.locator('.wg-node', { hasText: '夜班茶室' })).toBeVisible()
  await page.locator('.wg-edge text').first().click()
  await expect(inspector.locator('h3')).toContainText('route_tea_ward')
  await page.locator('.wg-node', { hasText: '夜班茶室' }).click()
  await expect(inspector.getByLabel('name', { exact: true })).toHaveValue('夜班茶室')

  // Cascade delete tea_room along with its incident edge.
  await inspector.getByRole('button', { name: '删除此节点' }).click()
  await inspector.getByLabel('同时删除所有关联的边').check()
  await inspector.getByRole('button', { name: '确认删除' }).click()
  await expect(page.getByText(/2 节点 · 0 边/)).toBeVisible()
})
