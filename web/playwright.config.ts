import { defineConfig } from '@playwright/test'

if (!process.env.STUDIO_TEST_URL) throw new Error('Run npm run e2e to start the disposable server')
export default defineConfig({
  testDir: './e2e',
  workers: 1,
  use: {
    baseURL: process.env.STUDIO_TEST_URL,
    launchOptions: { executablePath: process.env.CHROMIUM_PATH },
  },
})
