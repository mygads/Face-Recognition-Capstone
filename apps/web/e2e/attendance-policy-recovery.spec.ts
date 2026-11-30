import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('phone admin keeps the session draft while retrying only a temporary EWS policy failure', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const requests: string[] = []
  const session = {
    mode: 'manual',
    auto_open_minutes_before: 2,
    auto_open_minutes_after: 8,
    default_grace_period_minutes: 4,
  }
  let ewsReads = 0
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: {
        access_token: 'synthetic-policy-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'policy-fixture',
        email: 'policy@example.test',
        full_name: 'Admin QA',
        roles: ['ADMIN'],
        permissions: ['manage_settings', 'reports_read'],
      },
    }),
  )
  await page.route('**/api/v1/sessions/policy', (route) => {
    requests.push('session:' + route.request().method())
    return route.fulfill({
      json: route.request().method() === 'PUT' ? route.request().postDataJSON() : session,
    })
  })
  await page.route('**/api/v1/reports/attendance/at-risk/policy', (route) => {
    requests.push('ews:' + route.request().method())
    if (++ewsReads === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Coba lagi sebentar.' } },
      })
    }
    return route.fulfill({
      json: { window_days: 30, absence_pct_threshold: 20, late_count_threshold: 3 },
    })
  })

  await page.goto('/auth/login?redirect=/app/attendance-policy')
  await page.getByLabel('Email sekolah').fill('policy@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()

  await expect(page.getByRole('alert')).toContainText('Ambang EWS belum dapat dimuat')
  await expect(page.getByTestId('policy-save-ews')).toHaveCount(0)
  await page.getByTestId('policy-before').fill('11')
  await page.getByRole('button', { name: 'Muat ulang ambang EWS' }).press('Enter')
  await expect(page.getByTestId('policy-save-ews')).toBeEnabled()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByTestId('policy-before')).toHaveValue('11')
  expect([...requests].sort()).toEqual(['ews:GET', 'ews:GET', 'session:GET'])

  await page.getByTestId('policy-save').press('Enter')
  await expect(page.getByRole('status')).toContainText('Kebijakan tersimpan')
  expect(requests.at(-1)).toBe('session:PUT')
  expect(requests).toHaveLength(4)
})
