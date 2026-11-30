import { randomUUID } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

// A transient dummy value exercises DOM binding without retaining network or screen artifacts.
test.use({ trace: 'off', screenshot: 'off', video: 'off' })

const deviceId = 'f0591f13-e2ab-4b6e-8ba2-23ebca5d18ce'

async function loginAsAdmin(page: Page): Promise<void> {
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: { access_token: randomUUID(), token_type: 'bearer', expires_in_seconds: 900 },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'synthetic-admin',
        email: 'admin@example.test',
        full_name: 'Synthetic Administrator',
        roles: ['ADMIN'],
        permissions: ['device_operate'],
      },
    }),
  )
  await page.goto('/auth/login?redirect=/app/devices')
  await page.getByLabel('Email sekolah').fill('admin@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/devices$/)
}

test('the newly rotated credential is visible read-only only until dismissal', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const name = 'Perangkat fixture kredensial'
  const dummy = randomUUID()
  let rotations = 0
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } }),
  )
  await page.route('**/api/v1/admin/system/ai-readiness', (route) =>
    route.fulfill({
      json: {
        deployment_profile: 'AI_EDGE',
        enrollment_models_ready: false,
        enrollment_model_version: 'opencv-zoo-sface-2021dec',
      },
    }),
  )
  await page.route('**/api/v1/devices?**', (route) =>
    route.fulfill({
      json: {
        items: [
          {
            device_id: deviceId,
            name,
            deployment_profile: 'AI_EDGE',
            device_type: 'edge_pc',
            laboratory_name: 'Lab UAT',
            is_active: true,
            camera_enabled: true,
            camera_status: 'online',
            health_status: 'online',
            last_seen_at: '2026-11-19T08:00:00Z',
            created_at: '2026-10-01T00:00:00Z',
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route(`**/api/v1/devices/${deviceId}/credentials/rotate`, (route) => {
    rotations += 1
    return route.fulfill({ json: { device_id: deviceId, token: dummy } })
  })

  await loginAsAdmin(page)
  const open = page.getByRole('row').filter({ hasText: name }).getByRole('button', {
    name: 'Kredensial',
    exact: true,
  })
  const panel = page.getByTestId('device-credential-dialog')
  const input = panel.getByTestId('device-token-value')
  await open.press('Enter')
  await expect(panel).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(panel.getByRole('button', { name: 'Batal' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(panel.getByRole('button', { name: 'Tutup kredensial' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(panel).toHaveCount(0)
  await expect(open).toBeFocused()
  expect(rotations).toBe(0)
  await open.press('Enter')
  await expect(input).toHaveCount(0)
  await panel.getByText('Token pernah dibuat, hilang, atau perlu diganti?').click()
  await panel.getByLabel('Alasan rotasi').fill('Uji rotasi tanpa menyimpan token')
  const visibleState = await (async () => {
    try {
      await panel.getByRole('button', { name: 'Rotasi dan tampilkan token baru' }).click()
      await expect(input).toBeVisible()
      await page.keyboard.press('Escape')
      await expect(input).toBeVisible()
      return await input.evaluate(
        (element: HTMLInputElement, expected) => ({
          matches: element.value === expected,
          readOnly: element.readOnly,
        }),
        dummy,
      )
    } finally {
      const dismiss = panel.getByRole('button', { name: 'Saya sudah menyimpan token' })
      if (await dismiss.isVisible()) await dismiss.click()
      else await page.close()
    }
  })()
  expect(visibleState).toEqual({ matches: true, readOnly: true })
  await expect(panel).toHaveCount(0)
  await open.click()
  await expect(input).toHaveCount(0)
  expect(rotations).toBe(1)
})
