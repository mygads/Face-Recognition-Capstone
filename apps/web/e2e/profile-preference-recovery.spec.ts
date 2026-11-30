import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('teacher retries preference read without saving the default or reloading classes', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const empty = { items: [], pagination: { total: 0, offset: 0, limit: 100 } }
  const calls: string[] = []
  let profileClassReads = 0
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
  await page.route('**/api/v1/sessions/opening-preference', (route) => {
    const request = route.request()
    calls.push(request.method())
    if (calls.length === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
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
  await page.getByTestId('retry-opening-preference').press('Enter')
  await expect(automatic).toBeChecked()
  await expect(save).toBeDisabled()
  expect(calls).toEqual(['GET', 'GET'])
  expect(profileClassReads).toBe(1)

  await manual.press('Space')
  await expect(manual).toBeChecked()
  await save.press('Enter')
  await expect(page.getByText('Preferensi tersimpan.', { exact: false })).toBeVisible()
  expect(calls).toEqual(['GET', 'GET', 'PUT'])
  await expect(save).toBeDisabled()
})
