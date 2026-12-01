import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('teacher retries preference read without saving the default or reloading classes', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const empty = { items: [], pagination: { total: 0, offset: 0, limit: 100 } }
  const calls: string[] = []
  let profileClassReads = 0
  let releaseRetry!: () => void
  const heldRetry = new Promise<void>((resolve) => (releaseRetry = resolve))
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: {
        access_token: 'synthetic-profile-fixture',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'teacher-fixture',
        full_name: 'Guru Sintetis',
        email: 'teacher@example.test',
        roles: ['TEACHER'],
        permissions: ['roster_read'],
      },
    }),
  )
  await page.route('**/api/v1/my-classes?**', (route) => {
    const query = new URL(route.request().url()).searchParams
    if (query.get('limit') === '100') profileClassReads += 1
    return route.fulfill({
      json: {
        items: [{ id: 'class-qa', name: 'Kelas Sintetis', code: 'QA-1' }],
        pagination: { total: 1, offset: 0, limit: 100 },
      },
    })
  })
  await page.route('**/api/v1/sessions/opening-preference', async (route) => {
    const request = route.request()
    calls.push(request.method())
    if (calls.length === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
      })
    }
    if (calls.length === 2) {
      await heldRetry
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Gangguan percobaan ulang' } },
      })
    }
    if (request.method() === 'GET') return route.fulfill({ json: { opening_mode: 'automatic' } })
    expect(request.postDataJSON()).toEqual({ opening_mode: 'manual' })
    return route.fulfill({ json: { opening_mode: 'manual' } })
  })

  await page.goto('/auth/login?redirect=/app/profile')
  await page.getByLabel('Email sekolah').fill('teacher@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page.getByTestId('profile-classes')).toContainText('Kelas Sintetis')
  await expect(page.getByTestId('opening-load-error')).toContainText(
    'Preferensi sesi belum dapat dimuat',
  )
  const manual = page.getByTestId('opening-manual')
  const automatic = page.getByTestId('opening-automatic')
  const save = page.getByTestId('opening-save')
  await expect(manual).not.toBeChecked()
  await expect(save).toBeDisabled()
  const retry = page.getByTestId('retry-opening-preference')
  try {
    await retry.press('Enter')
    await expect(retry).toBeFocused()
    await expect(retry).toHaveAttribute('aria-busy', 'true')
    await page.keyboard.press('Enter')
    expect(calls).toEqual(['GET', 'GET'])
  } finally {
    releaseRetry()
  }
  await expect(page.getByTestId('opening-load-error')).toContainText('Gangguan percobaan ulang')
  await expect(retry).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(automatic).toBeChecked()
  await expect(save).toBeDisabled()
  expect(calls).toEqual(['GET', 'GET', 'GET'])
  expect(profileClassReads).toBe(1)
  await expect(automatic).toBeFocused()

  await page.keyboard.press('ArrowLeft')
  await expect(manual).toBeChecked()
  await page.keyboard.press('Tab')
  await expect(save).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByText('Preferensi tersimpan.', { exact: false })).toBeVisible()
  expect(calls).toEqual(['GET', 'GET', 'GET', 'PUT'])
  await expect(save).toBeDisabled()
})
