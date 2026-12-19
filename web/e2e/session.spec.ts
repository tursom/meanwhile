import { expect, test, type Page } from '@playwright/test'
import { routes } from '../src/gen/client'

async function signIn(page: Page, login = 'tester') {
  await page.goto('/')
  await page.getByLabel('账号').fill(login)
  await page.getByLabel('密码').fill(login === 'tester' ? 'test-only-password' : 'other-test-password')
  const response = page.waitForResponse(r => new URL(r.url()).pathname === routes.AuthLogin)
  await page.getByRole('button', { name: '登录' }).click()
  expect(await (await response).json()).not.toHaveProperty('token')
  await expect(page.getByText('已连接')).toBeVisible()
}

test('刷新恢复同一标签页的登录和事件流，不串账号，退出后不恢复', async ({ page, context }) => {
  await signIn(page)
  const cookie = (await context.cookies()).find(c => c.name.startsWith('mw_session_'))!
  expect(cookie).toMatchObject({ httpOnly: true, sameSite: 'Strict', expires: -1 })
  const stored = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, document.cookie]))
  expect(stored.includes(cookie.value)).toBe(false)
  expect(stored).not.toContain('test-only-password')
  const other = await context.newPage()
  await signIn(other, 'other')
  let logins = 0
  page.on('request', r => { if (new URL(r.url()).pathname === routes.AuthLogin) logins++ })
  await page.reload()
  await expect(page.getByText('已连接')).toBeVisible()
  await expect(page.getByRole('button', { name: '个人令牌' })).toHaveText('tester')
  expect(logins).toBe(0)
  page.once('dialog', d => d.accept())
  await page.getByRole('button', { name: '退出' }).click()
  await expect(page.getByLabel('密码')).toBeVisible()
  await page.reload()
  await expect(page.getByLabel('密码')).toBeVisible()
  expect((await context.cookies()).some(c => c.name === cookie.name)).toBe(false)
  await other.reload()
  await expect(other.getByRole('button', { name: '个人令牌' })).toHaveText('other')
})

test('恢复时网络失败可重试，失效会话返回登录页', async ({ page, context }) => {
  await signIn(page)
  await page.route(`**${routes.Me}`, route => route.abort(), { times: 1 })
  await page.reload()
  await page.getByRole('button', { name: '重试' }).click()
  await expect(page.getByText('已连接')).toBeVisible()
  await context.clearCookies()
  await page.reload()
  await expect(page.getByRole('alert')).toContainText('登录已过期')
  await expect(page.getByLabel('密码')).toBeVisible()
  await page.reload()
  await expect(page.getByLabel('密码')).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
})
