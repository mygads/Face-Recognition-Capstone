import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('failed audit filter hides the old result and can be retried at 390px', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const old = {
    id: 'synthetic-audit-old',
    actor_user_id: null,
    action: 'fixture.activity.old',
    entity_type: 'session',
    entity_id: 'fixture-session',
    before_state: null,
    after_state: { status: 'synthetic previously loaded detail' },
    created_at: '2026-11-29T05:00:00Z',
  }
  const empty = { items: [], pagination: { total: 0, offset: 0, limit: 20 } }
  const filteredReads: string[] = []
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: {
        access_token: 'synthetic-audit-admin',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'synthetic-admin',
        email: 'audit@example.test',
        full_name: 'Synthetic Admin',
        roles: ['ADMIN'],
        permissions: [],
      },
    }),
  )
  await page.route('**/api/v1/audit/activity?**', (route) => {
    const query = new URL(route.request().url()).searchParams
    expect(route.request().method()).toBe('GET')
    const action = query.get('action')
    if (action) {
      filteredReads.push(query.toString())
      if (filteredReads.length === 1) {
        return route.fulfill({
          status: 503,
          json: { error: { code: 'fixture_unavailable', message: 'Server log sementara sibuk' } },
        })
      }
    }
    return route.fulfill({
      json: {
        items: [action ? { ...old, id: 'synthetic-audit-new', action, after_state: null } : old],
        pagination: { total: 1, limit: 20, offset: 0 },
      },
    })
  })

  await page.goto('/auth/login?redirect=/app/audit')
  await page.getByLabel('Email sekolah').fill('audit@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  const row = page.getByTestId('audit-row')
  await expect(row).toContainText('fixture.activity.old')
  await row.getByRole('button', { name: 'Lihat' }).press('Enter')
  await expect(page.getByText(/synthetic previously loaded detail/)).toBeVisible()

  await page.getByTestId('audit-action').fill('fixture.activity.new')
  await page.getByTestId('audit-entity').fill('session')
  await page.getByTestId('audit-filter').press('Enter')
  await expect(page.getByRole('alert')).toHaveText('Server log sementara sibuk')
  await expect(row).toHaveCount(0)
  await expect(page.getByText(/synthetic previously loaded detail/)).toHaveCount(0)
  await expect(page.getByTestId('audit-total')).toHaveCount(0)

  await page.getByRole('button', { name: 'Muat ulang peristiwa audit' }).press('Enter')
  await expect(row).toContainText('fixture.activity.new')
  await expect(page.getByTestId('audit-total')).toHaveText('Total 1 peristiwa')
  expect(filteredReads).toEqual([filteredReads[0], filteredReads[0]])
  expect(Object.fromEntries(new URLSearchParams(filteredReads[0]))).toMatchObject({
    action: 'fixture.activity.new',
    entity_type: 'session',
    offset: '0',
  })
})
