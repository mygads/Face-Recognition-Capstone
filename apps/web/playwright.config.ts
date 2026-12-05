import { defineConfig, devices } from '@playwright/test'

const productionCsp = process.env.PRESENSI_E2E_PRODUCTION_CSP === '1'

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: process.env.CI ? 'github' : 'list',
  use: {
    baseURL: 'http://127.0.0.1:4173',
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
    ...(process.env.PRESENSI_E2E_WEBKIT === '1'
      ? [{ name: 'webkit-mobile', use: { ...devices['iPhone 13'] } }]
      : []),
  ],
  webServer: {
    command: productionCsp
      ? 'npm run preview -- --host 127.0.0.1 --port 4173 --strictPort'
      : 'npm run dev -- --host 127.0.0.1 --port 4173 --strictPort',
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: !process.env.CI && !productionCsp,
  },
})
