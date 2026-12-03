import { expect, test, type Page } from '@playwright/test'

async function prepare(page: Page, denied = false) {
  const captureRequests: string[] = []
  await page.route('**/api/v1/**', (route) => {
    if (route.request().url().includes('/browser-capture/'))
      captureRequests.push(route.request().url())
    return route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } })
  })
  await page.route('**/api/v1/auth/refresh', (route) =>
    route.fulfill({
      json: {
        access_token: 'diagnostic-synthetic-operator',
        token_type: 'bearer',
        expires_in_seconds: 900,
        password_change_required: false,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'synthetic-admin',
        email: 'operator@example.test',
        full_name: 'Synthetic Operator',
        roles: ['ADMIN'],
        permissions: ['session_operate', 'session_view'],
        must_change_password: false,
      },
    }),
  )
  await page.addInitScript((shouldDeny) => {
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
      configurable: true,
      value: async () => {
        if (shouldDeny) throw new DOMException('Synthetic camera denial', 'NotAllowedError')
        const canvas = document.createElement('canvas')
        canvas.width = 640
        canvas.height = 480
        const context = canvas.getContext('2d')!
        let n = 0
        const draw = () => {
          context.fillStyle = 'hsl(' + (n++ % 360) + ',80%,50%)'
          context.fillRect(0, 0, 640, 480)
        }
        draw()
        const stream = canvas.captureStream(30)
        const timer = setInterval(draw, 30)
        for (const track of stream.getTracks()) {
          const stop = track.stop.bind(track)
          track.stop = () => {
            clearInterval(timer)
            stop()
          }
        }
        return stream
      },
    })
  }, denied)
  await page.goto('/app/browser-camera-test')
  await expect(page.getByRole('heading', { name: 'Uji kamera browser', exact: true })).toBeVisible()
  return captureRequests
}

for (const viewport of [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
]) {
  test('local-only browser camera diagnostic at ' + viewport.width, async ({ page }) => {
    await page.setViewportSize(viewport)
    const requests = await prepare(page)
    await page.getByRole('button', { name: 'Uji kamera saja' }).click()
    await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
    await expect
      .poll(() => page.locator('video').evaluate((v) => (v as HTMLVideoElement).videoWidth))
      .toBe(640)
    await expect(page.getByRole('button', { name: 'Pindai peserta' })).toHaveCount(0)
    await expect(page.getByText('Tidak mencatat presensi.', { exact: false }).last()).toBeVisible()
    await page.getByRole('button', { name: 'Hentikan', exact: true }).click()
    await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
    expect(
      await page.locator('video').evaluate((v) => (v as HTMLVideoElement).srcObject),
    ).toBeNull()
    expect(requests).toEqual([])
  })
}

test('denied camera remains inactive and does not call capture API', async ({ page }) => {
  const requests = await prepare(page, true)
  await page.getByRole('button', { name: 'Uji kamera saja' }).click()
  await expect(page.getByRole('alert')).toContainText('Izin kamera ditolak')
  await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
  expect(requests).toEqual([])
})
