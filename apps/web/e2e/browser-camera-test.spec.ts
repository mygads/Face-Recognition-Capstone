import { expect, test, type Page } from '@playwright/test'
import { readdirSync } from 'node:fs'

async function prepare(page: Page, denied = false, profile?: string, origin = '') {
  const captureRequests: string[] = []
  await page.route('**/api/v1/**', (route) => {
    if (route.request().url().includes('/browser-capture/'))
      captureRequests.push(route.request().url())
    return route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } })
  })
  if (profile) {
    await page.route('**/api/v1/browser-capture/capabilities', (route) =>
      route.fulfill({ json: { deployment_profile: profile, enabled: false } }),
    )
  }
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
        permissions: ['session_operate', 'session_view', 'device_operate'],
        must_change_password: false,
      },
    }),
  )
  await page.addInitScript((shouldDeny) => {
    if (!navigator.mediaDevices) return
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
  await page.goto(origin + (profile ? '/app/camera-preview' : '/app/browser-camera-test'))
  if (!profile || profile === 'AI_WEB_CENTRAL')
    await expect(
      page.getByRole('heading', { name: 'Uji kamera browser', exact: true }),
    ).toBeVisible()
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

test('preview menu selects Web Central diagnostics without creating a lease', async ({ page }) => {
  const requests = await prepare(page, false, 'AI_WEB_CENTRAL')
  await page.getByRole('button', { name: 'Uji kamera saja' }).click()
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Pindai peserta' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Hentikan', exact: true }).click()
  expect(requests).toEqual([])
})

test('legacy central preview states the actual limitation', async ({ page }) => {
  await prepare(page, false, 'AI_CENTRAL')
  await expect(page.getByRole('heading', { name: 'AI Central / STB Gateway' })).toBeVisible()
  await expect(
    page.getByText('Preview identitas lintas kelas melalui gateway belum didukung.', {
      exact: false,
    }),
  ).toBeVisible()
  await expect(page.getByRole('link', { name: 'Periksa perangkat STB' })).toBeVisible()
  await expect(page.locator('video')).toHaveCount(0)
})

test('unknown profile never silently opens an Edge camera', async ({ page }) => {
  await prepare(page, false, 'invalid')
  await expect(page.getByRole('alert')).toContainText('Profil AI tidak dapat dipastikan')
  await expect(page.locator('video')).toHaveCount(0)
})

test('production CSP permits actual landmark worker and synthetic camera frames', async ({
  page,
}) => {
  test.skip(
    process.env.PRESENSI_E2E_PRODUCTION_CSP !== '1',
    'requires the production build with enforced candidate policy',
  )
  test.setTimeout(60_000)
  const consoleViolations: string[] = []
  page.on('console', (message) => {
    if (
      message.type() === 'error' &&
      /content security policy|violates the following content security policy/i.test(message.text())
    ) {
      // Retain only a bounded classification, not URLs or payloads.
      consoleViolations.push('csp_console_error')
    }
  })
  await page.addInitScript(() => {
    const violations: string[] = []
    Object.defineProperty(window, '__qaCspViolations', { value: violations })
    window.addEventListener('securitypolicyviolation', (event) => {
      if (event.disposition === 'enforce') violations.push(event.effectiveDirective)
    })
  })
  const requests = await prepare(page, false, 'AI_WEB_CENTRAL')
  const response = await page.request.get('/')
  const policy = response.headers()['content-security-policy']
  expect(policy).toContain("default-src 'self'")
  expect(policy).toContain("'wasm-unsafe-eval'")
  await page.getByRole('button', { name: 'Uji kamera saja' }).click()
  await expect(page.getByText('Landmark: siap.', { exact: false })).toBeVisible({
    timeout: 45_000,
  })
  await expect
    .poll(() => page.locator('video').evaluate((v) => (v as HTMLVideoElement).videoWidth))
    .toBe(640)
  await page.getByRole('button', { name: 'Hentikan', exact: true }).click()
  await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
  const violations = await page.evaluate(
    () => (window as Window & { __qaCspViolations?: string[] }).__qaCspViolations,
  )
  expect(violations).toEqual([])
  expect(consoleViolations).toEqual([])
  expect(requests).toEqual([])
})

test('Apple mobile compatibility path initializes real CPU model and processes local frames', async ({
  page,
  baseURL,
}) => {
  test.skip(process.env.PRESENSI_E2E_PRODUCTION_CSP !== '1', 'requires the production build')
  test.setTimeout(90_000)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'userAgent', {
      configurable: true,
      value:
        'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile Safari/605.1.15',
    })
  })
  const workers: string[] = []
  page.on('worker', (worker) => workers.push(worker.url()))
  if (!baseURL) throw new Error('Missing local test application URL')
  const origin = 'https://presensi-apple-mesh.test'
  await page.route(origin + '/**', async (route) => {
    const url = new URL(route.request().url())
    await route.fulfill({
      response: await route.fetch({ url: new URL(url.pathname + url.search, baseURL).href }),
    })
  })
  const requests = await prepare(page, false, 'AI_WEB_CENTRAL', origin)
  const canSimulateCamera = await page.evaluate(() =>
    Boolean(
      window.isSecureContext &&
      typeof navigator.mediaDevices?.getUserMedia === 'function' &&
      typeof HTMLCanvasElement.prototype.captureStream === 'function',
    ),
  )
  test.skip(
    !canSimulateCamera,
    'This desktop test engine has no camera/media stream API; the separate WebKit model test still runs.',
  )
  await page.getByRole('button', { name: 'Uji kamera saja' }).click()
  const status = page.getByTestId('browser-landmark-status')
  await expect(status).toContainText('Landmark: siap.', { timeout: 60_000 })
  await expect(status).toHaveAttribute('data-frame-ready', 'true', { timeout: 30_000 })
  expect(workers.filter((url) => url.includes('faceLandmarker'))).toEqual([])
  await page.getByRole('button', { name: 'Hentikan', exact: true }).click()
  await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
  expect(requests).toEqual([])
})

test('WebKit production DOM model processes a synthetic canvas without a camera API', async ({
  page,
  browserName,
}) => {
  test.skip(
    browserName !== 'webkit' || process.env.PRESENSI_E2E_PRODUCTION_CSP !== '1',
    'requires WebKit and the production build',
  )
  test.setTimeout(60_000)
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ status: 401, json: { error: { code: 'unauthenticated' } } }),
  )
  await page.goto('/')
  const filename = readdirSync('dist/assets').find((name) =>
    /^domFaceLandmarker-.*\.js$/.test(name),
  )
  expect(filename).toBeTruthy()
  const result = await page.evaluate(async (path) => {
    const { createDomFaceLandmarker } = await import(path)
    const engine = await createDomFaceLandmarker(new AbortController().signal)
    try {
      const canvas = document.createElement('canvas')
      canvas.width = 640
      canvas.height = 480
      const context = canvas.getContext('2d')!
      context.fillStyle = '#b89b70'
      context.fillRect(0, 0, 640, 480)
      const output = engine.detect(canvas, 640, 480, performance.now())
      return { width: output.width, height: output.height, faces: output.faces.length }
    } finally {
      engine.close()
    }
  }, '/assets/' + filename)
  expect(result).toEqual({ width: 320, height: 240, faces: 0 })
})
