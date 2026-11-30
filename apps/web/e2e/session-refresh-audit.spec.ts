import { expect, test } from '@playwright/test'

test('operator remains on the same view when an early renewal recovers', async ({ page }) => {
  await page.clock.install()
  let attempts = 0
  let started = false
  let signedIn = 0
  let loggedOut = 0
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ json: { items: [], pagination: { total: 0, offset: 0, limit: 100 } } }),
  )
  await page.route('**/api/v1/auth/login', (route) => {
    started = true
    signedIn += 1
    return route.fulfill({
      json: {
        access_token: `synthetic-login-${signedIn}`,
        token_type: 'bearer',
        expires_in_seconds: signedIn === 1 ? 60 : 900,
        password_change_required: false,
      },
    })
  })
  await page.route('**/api/v1/auth/refresh', (route) => {
    if (!started)
      return route.fulfill({ status: 401, json: { error: { code: 'browser_session_invalid' } } })
    attempts += 1
    if (attempts === 1)
      return route.fulfill({ status: 503, json: { error: { code: 'temporary_unavailable' } } })
    return route.fulfill({
      json: {
        access_token: 'synthetic-renewed-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
        password_change_required: false,
      },
    })
  })
  await page.route('**/api/v1/auth/logout', (route) => {
    loggedOut += 1
    started = false
    return route.fulfill({ status: 204 })
  })
  await page.route('**/api/v1/auth/me', (route) => {
    return route.fulfill({
      json: {
        id: 'synthetic-operator',
        email: 'teacher@example.test',
        full_name: 'Synthetic Operator',
        roles: ['TEACHER'],
        permissions: ['roster_read'],
      },
    })
  })

  async function login() {
    await page.getByLabel('Email sekolah').fill('teacher@example.test')
    await page.getByLabel('Kata sandi').fill('synthetic-password')
    await page.getByRole('button', { name: 'Masuk' }).click()
    await expect(page).toHaveURL(/\/app\/dashboard$/)
  }
  await page.goto('/auth/login')
  await login()
  await page.getByRole('link', { name: 'Profil & Preferensi' }).click()
  await expect(page).toHaveURL(/\/app\/profile$/)

  await page.clock.runFor(30_200)
  await expect.poll(() => attempts).toBe(1)
  await expect(page).toHaveURL(/\/app\/profile$/)
  await expect(page.getByRole('button', { name: 'Keluar dari aplikasi' })).toBeVisible()

  await page.clock.runFor(5_100)
  await expect.poll(() => attempts).toBe(2)
  await expect(page).toHaveURL(/\/app\/profile$/)
  await page.getByRole('button', { name: 'Keluar dari aplikasi' }).click()
  await expect(page).toHaveURL(/\/auth\/login$/)
  expect(loggedOut).toBe(1)
  await login()
  expect(signedIn).toBe(2)
})
