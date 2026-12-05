import { expect, test } from '@playwright/test'

/** Actual login and authorization against disposable CI Core and PostgreSQL. */
const LIVE = process.env.PRESENSI_E2E_LIVE === '1'
const ALL_ROLES = process.env.PRESENSI_E2E_ALL_ROLES === '1'
const API_URL = process.env.PRESENSI_E2E_API_URL ?? 'http://127.0.0.1:8000'

test.skip(!LIVE || !ALL_ROLES, 'requires the isolated all-role live CI fixture')

const cases = [
  {
    email: 'admin@local.test',
    password: process.env.PRESENSI_E2E_PASSWORD,
    role: 'ADMIN',
    heading: 'Dashboard Admin',
    canManageAccounts: true,
    canOperateDevices: true,
  },
  {
    email: 'teacher@local.test',
    password: process.env.PRESENSI_E2E_TEACHER_PASSWORD,
    role: 'TEACHER',
    heading: 'Selamat datang, Synthetic',
    canManageAccounts: false,
    canOperateDevices: false,
  },
  {
    email: 'laborant@local.test',
    password: process.env.PRESENSI_E2E_LABORANT_PASSWORD,
    role: 'LABORANT',
    heading: 'Dashboard Laboran',
    canManageAccounts: false,
    canOperateDevices: true,
  },
] as const

for (const fixture of cases) {
  test(`${fixture.role}: real login, API permissions and guarded pages`, async ({
    page,
    request,
  }) => {
    const password = fixture.password
    expect(Boolean(password), 'isolated fixture password is configured').toBe(true)
    if (!password) throw new Error('Missing isolated fixture')

    const accountResponse = page.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/auth/me') &&
        response.request().method() === 'GET' &&
        response.status() === 200,
    )
    await page.goto('/auth/login')
    await page.getByLabel('Email sekolah').fill(fixture.email)
    await page.getByLabel('Kata sandi').fill(password)
    await page.getByRole('button', { name: 'Masuk' }).click()
    const me = await accountResponse
    const account = await me.json()
    expect(account.roles).toEqual([fixture.role])
    expect(account.permissions.includes('manage_accounts')).toBe(fixture.canManageAccounts)
    expect(account.permissions.includes('device_operate')).toBe(fixture.canOperateDevices)

    // Use the authenticated request already made by the application, not a
    // fake bearer token or a browser-side permission-only check.
    const headers = await me.request().allHeaders()
    const authorization = headers.authorization
    expect(Boolean(authorization)).toBe(true)
    const accounts = await request.get(`${API_URL}/api/v1/accounts?limit=1`, {
      headers: { Authorization: authorization },
    })
    expect(accounts.status()).toBe(fixture.canManageAccounts ? 200 : 403)

    await expect(page).toHaveURL(/\/app\/dashboard$/)
    await expect(page.getByTestId('dashboard-page')).toBeVisible()
    await expect(page.getByRole('heading', { name: fixture.heading, exact: true })).toBeVisible()

    await page.goto('/app/accounts')
    if (fixture.canManageAccounts) {
      await expect(page.getByRole('heading', { name: 'Kelola akun staf' })).toBeVisible()
    } else {
      await expect(page).toHaveURL(/\/app\/forbidden$/)
    }
    await page.goto('/app/devices')
    if (fixture.canOperateDevices) {
      await expect(
        page.getByRole('heading', { name: 'Manajemen Perangkat & Kamera' }),
      ).toBeVisible()
    } else {
      await expect(page).toHaveURL(/\/app\/forbidden$/)
    }
  })
}
