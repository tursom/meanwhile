import { test, expect, type Page } from '@playwright/test'
import { routes } from '../src/gen/client'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const branch = (page: Page) => page.getByRole('combobox', { name: '分支', exact: true })
const candidate = (page: Page, name: string) => page.getByRole('checkbox', { name, exact: true })
async function login(page: Page) {
  await page.goto('/')
  await page.getByLabel('账号').fill('tester')
  await page.getByLabel('密码').fill('test-only-password')
  await button(page, '登录').click()
  await expect(page.getByText('已连接', { exact: true })).toBeAttached()
}
async function create(page: Page, name: string, pack?: string) {
  await button(page, '新建工作区').click()
  await page.getByLabel('工作区名称').fill(name)
  await page.getByLabel('初始节点').fill('person,bag')
  if (pack) await page.getByRole('checkbox', { name: new RegExp(`^${pack} `) }).check()
  await button(page, '创建工作区').click()
  await expect(page.getByRole('heading', { name, exact: true })).toBeVisible()
  await button(page, '蓝图管理').click()
}
async function preview(page: Page, undo = false) {
  await button(page, undo ? '预演撤销' : '预演变更').click()
  await expect(page.getByText('预演完成 · 尚未写入')).toBeVisible()
  await expect(button(page, undo ? '确认撤销蓝图变更' : '确认应用蓝图变更')).toBeDisabled()
  await page.getByLabel('我已核对变更和影响').check()
}
async function confirm(page: Page, undo = false) {
  await button(page, undo ? '确认撤销蓝图变更' : '确认应用蓝图变更').click()
  await expect(page.getByText(/蓝图变更已提交 · 修订/)).toBeVisible()
  await button(page, '关闭提示').click()
}

test('添加服装、取消与改稿、历史图谱分叉、跨锁撤销和分支隔离', async ({ page }) => {
  await login(page)
  await create(page, '蓝图分叉', 'std.inventory')
  await button(page, '添加蓝图').click()
  await candidate(page, '添加 std.clothing v1').check()
  await preview(page)
  const review = page.getByRole('region', { name: '蓝图预演结果' })
  await expect(review).toContainText('std.inventory')
  await expect(review).toContainText('std.clothing')
  await page.getByText('高级参数', { exact: true }).click()
  await page.getByLabel(/迁移参数/).fill('{}')
  await expect(button(page, '确认应用蓝图变更')).toHaveCount(0)
  await preview(page)
  await button(page, '取消草稿').click()
  await expect(page.getByText('修订 1', { exact: true })).toBeVisible()
  await button(page, '添加蓝图').click()
  await candidate(page, '添加 std.clothing v1').check()
  await preview(page)
  await confirm(page)
  await button(page, '进入工作台').click()
  const operation = page.getByRole('combobox', { name: '操作', exact: true })
  await operation.selectOption('std.clothing.Outfit')
  await button(page, '蓝图管理').click()
  await button(page, '修订 1').click()
  await expect(button(page, '添加蓝图')).toHaveCount(0)
  await page.getByLabel('搜索蓝图定义').fill('std.clothing.Outfit')
  await expect(page.getByText('没有匹配的定义')).toBeVisible()
  await page.getByLabel('新分支名称').fill('旧城')
  await button(page, '从这里创建分支').click()
  await expect(branch(page)).toHaveValue('旧城')
  await expect(page.getByRole('heading', { name: '已安装 · 1' })).toBeVisible()
  await button(page, '进入工作台').click()
  await expect(operation).toBeVisible()
  await expect(operation.locator('option[value="std.clothing.Outfit"]')).toHaveCount(0)
  await branch(page).selectOption('main')
  await operation.selectOption('std.clothing.Outfit')
  await button(page, '返回管理').click()
  await operation.selectOption('undo')
  await button(page, '前往蓝图管理预演撤销').click()
  await preview(page, true)
  await confirm(page, true)
  await expect(page.getByRole('heading', { name: '已安装 · 1' })).toBeVisible()
  await expect(page.getByText('修订 4', { exact: true }).first()).toBeVisible()
  await button(page, '进入工作台').click()
  await expect(operation).toBeVisible()
  await expect(operation.locator('option[value="std.clothing.Outfit"]')).toHaveCount(0)
})

async function save(page: Page, version: number, field: string, name = 'demo.studio') {
  await button(page, '资源库').click()
  await page.getByLabel('蓝图 YAML / JSON').fill(`format: meanwhile.blueprint/2
pack: {id: ${name}, version: ${version}}
components:
  Recipe:
    target: node
    fields:
      amount: {type: int}${field}`)
  if (version > 1) page.once('dialog', dialog => dialog.accept())
  await button(page, '编译并保存').click()
  await expect(page.getByText(`${name} 已通过编译并保存`)).toBeVisible()
  await button(page, '存档').click()
}

test('工作台从锁定的枚举中选择扩展成员并查询', async ({ page }) => {
  await login(page)
  for (const [name, body] of [
    ['demo.task', `enums: {Status: {open: true, values: [pending, done]}}
views:
  Echo:
    params: {status: Status}
    body: [{op: project, fields: {status: status}}]`],
    ['demo.pause', `requires: [{id: demo.task, version: 1}]
extend_enums: {demo.task.Status: {values: [paused]}}`],
  ]) {
    await button(page, '资源库').click()
    await page.getByLabel('蓝图 YAML / JSON').fill(`format: meanwhile.blueprint/2
pack: {id: ${name}, version: 1}
${body}`)
    await button(page, '编译并保存').click()
    await expect(page.getByText(`${name} 已通过编译并保存`)).toBeVisible()
    await button(page, '存档').click()
  }
  await create(page, '枚举扩展', 'demo.pause')
  await button(page, '进入工作台').click()
  await page.getByLabel('操作', { exact: true }).selectOption('demo.task.Echo')
  const status = page.getByRole('combobox', { name: 'status', exact: true })
  await status.selectOption('paused')
  const response = page.waitForResponse(r => r.url().endsWith('/query') && r.request().method() === 'POST')
  await button(page, '执行查询').click()
  expect((await (await response).json()).data.v[0].v.status).toEqual({ t: 'str', v: 'paused' })
})

test('资源库编辑不自动升级，真实预演阻断、升级与同版本替换', async ({ page }) => {
  await login(page)
  await save(page, 1, '')
  await create(page, '蓝图升级', 'demo.studio')
  await save(page, 2, '\n      cooked: {type: bool, default: false}')
  await save(page, 1, '', 'demo.extra')
  await expect(page.getByText('demo.studio　v1', { exact: true })).toBeVisible()
  await button(page, '检查更新').click()
  await candidate(page, '升级 demo.studio v2').check()
  await page.getByText('高级参数', { exact: true }).click()
  await page.getByLabel(/迁移路径/).fill('["missing"]')
  await button(page, '预演变更').click()
  await expect(page.getByText('阻断原因')).toBeVisible()
  await expect(button(page, '确认应用蓝图变更')).toHaveCount(0)
  await page.getByLabel(/迁移路径/).fill('')
  await button(page, '添加蓝图').click()
  await candidate(page, '添加 demo.extra v1').check()
  await expect(page.getByText('变更草稿 · 2')).toBeVisible()
  await preview(page)
  await confirm(page)
  await expect(page.getByText('demo.studio　v2', { exact: true })).toBeVisible()
  await expect(page.getByText('demo.extra　v1', { exact: true })).toBeVisible()
  await save(page, 2, '\n      cooked: {type: bool, default: true}')
  await button(page, '检查更新').click()
  await candidate(page, '同版本替换 demo.studio v2').check()
  await preview(page)
  await confirm(page)
  await button(page, '进入工作台').click()
  await button(page, '蓝图图谱').click()
  await page.getByLabel('搜索蓝图定义').fill('demo.studio.Recipe')
  await expect(page.getByLabel('定义检查器')).toContainText('cooked')
  await expect(page.getByLabel('定义检查器')).toContainText('true')
})

test('空锁窄屏手选初始化、丢失真实响应后核对回执、按指定参数迁移', async ({ page, context }) => {
  await login(page)
  await save(page, 1, `
installation:
  params: {initial: {type: int}}
  steps:
    - op: attach_component
      target: node
      component: Recipe
      select: 'not has(self, Recipe)'
      fields: {amount: params.initial}`, 'demo.pantry')
  await page.setViewportSize({ width: 390, height: 844 })
  await create(page, '蓝图回执')
  await button(page, '添加蓝图').click()
  await candidate(page, '添加 demo.pantry v1').check()
  await page.getByLabel('初始化方式').selectOption('selected')
  await page.getByLabel(/初始化参数/).fill('{"initial":2}')
  await button(page, '添加对象').click()
  await page.getByLabel('对象 ID').fill('bag')
  await page.getByLabel('代次').fill('1')
  await preview(page)
  await expect(page.getByText('修改实例', { exact: false })).toContainText('1')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  // Drop only the response after the real server commits. No synthetic HTTP responses.
  const client = await context.newCDPSession(page)
  await client.send('Fetch.enable', { patterns: [{ urlPattern: `*${routes.WorkspacesIdBlueprintsApply.replace('{id}', '*')}`, requestStage: 'Response' }] })
  const status = new Promise<number | undefined>(resolve => client.once('Fetch.requestPaused', async e => {
    await client.send('Fetch.failRequest', { requestId: e.requestId, errorReason: 'ConnectionReset' })
    await client.send('Fetch.disable')
    resolve(e.responseStatusCode)
  }))
  await button(page, '确认应用蓝图变更').click()
  expect(await status).toBe(200)
  await button(page, '用原稿重试并核对回执').click()
  await expect(page.getByText(/已取回原回执/)).toBeVisible()
  await expect(page.getByText('蓝图变更已提交 · 修订 2')).toBeVisible()
  await expect(page.getByRole('heading', { name: '已安装 · 1' })).toBeVisible()
  await button(page, '关闭提示').click()
  await save(page, 2, `
migrations:
  - id: scale
    from: 1
    to: 2
    params: {factor: {type: int}}
    steps:
      - op: transform_component
        component: Recipe
        fields: {amount: 'old.amount * params.factor'}
    assertions: [{component: Recipe, expr: 'new.amount == 2000'}]`, 'demo.pantry')
  await button(page, '检查更新').click()
  await candidate(page, '升级 demo.pantry v2').check()
  await page.getByText('高级参数', { exact: true }).click()
  await page.getByLabel(/迁移路径/).fill('["scale"]')
  await page.getByLabel(/迁移参数/).fill('{"scale":{"factor":1000}}')
  await preview(page)
  await expect(page.getByText('修改实例', { exact: false })).toContainText('1')
  await confirm(page)
  await expect(page.getByText('demo.pantry　v2', { exact: true })).toBeVisible()
})

test('同一分支的外部提交清除审批并刷新执行台，分叉不影响预演', async ({ page, context }) => {
  await login(page)
  await create(page, '并行预演', 'std.inventory')
  await button(page, '添加蓝图').click()
  await candidate(page, '添加 std.clothing v1').check()
  await preview(page)
  const writer = await context.newPage()
  await login(writer)
  await button(writer, '并行预演').click()
  await writer.getByLabel('目标名称').fill('试装')
  await button(writer, '新建分支').click()
  await expect(branch(page).getByRole('option', { name: '试装' })).toBeAttached()
  await expect(button(page, '确认应用蓝图变更')).toBeEnabled()
  await button(writer, '蓝图管理').click()
  await button(writer, '添加蓝图').click()
  await candidate(writer, '添加 std.clothing v1').check()
  await preview(writer)
  await confirm(writer)
  await expect(page.getByText(/草稿和预演已失效/)).toBeVisible()
  await expect(button(page, '确认应用蓝图变更')).toHaveCount(0)
  await button(page, '进入工作台').click()
  const operation = page.getByRole('combobox', { name: '操作', exact: true })
  await operation.selectOption('std.clothing.Outfit')
  await button(writer, '撤销蓝图变更').click()
  await preview(writer, true)
  await confirm(writer, true)
  await expect(page.getByText(/旧规则下的操作草稿和查询结果已清除/)).toBeVisible()
  await expect(operation).toBeVisible()
  await expect(operation.locator('option[value="std.clothing.Outfit"]')).toHaveCount(0)
  await writer.close()
})
