import { expect, test, type Page } from '@playwright/test'
import { readdirSync } from 'node:fs'

async function prepare(
  page: Page,
  denied = false,
  profile?: string,
  origin = '',
  identityPreview = false,
) {
  const captureRequests: string[] = []
  await page.route('**/api/v1/**', (route) => {
    if (route.request().url().includes('/browser-capture/'))
      captureRequests.push(route.request().url())
    return route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } })
  })
  if (profile) {
    await page.route('**/api/v1/browser-capture/capabilities', (route) =>
      route.fulfill({
        json: {
          deployment_profile: profile,
          enabled: false,
          identity_preview_enabled: identityPreview,
        },
      }),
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
    if (!navigator.mediaDevices || typeof HTMLCanvasElement.prototype.captureStream !== 'function')
      return
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
      configurable: true,
      value: async (constraints: MediaStreamConstraints) => {
        if (shouldDeny) throw new DOMException('Synthetic camera denial', 'NotAllowedError')
        const canvas = document.createElement('canvas')
        const wide = new URLSearchParams(location.search).has('wideTest')
        const request = constraints?.video as MediaTrackConstraints
        canvas.width = wide ? Number((request.width as ConstrainULongRange).ideal) : 640
        canvas.height = wide ? Number((request.height as ConstrainULongRange).ideal) : 480
        const context = canvas.getContext('2d')!
        let n = 0
        const draw = () => {
          context.fillStyle = 'hsl(' + (n++ % 360) + ',80%,50%)'
          context.fillRect(0, 0, canvas.width, canvas.height)
        }
        draw()
        const stream = canvas.captureStream(30)
        if (wide) {
          Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', {
            configurable: true,
            value: async () => [
              { deviceId: 'synthetic', kind: 'videoinput', label: 'Synthetic Camera' },
            ],
          })
          Object.defineProperty(stream.getVideoTracks()[0], 'getSettings', {
            value: () => ({ deviceId: 'synthetic' }),
          })
        }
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
      page.getByRole('heading', {
        name: profile ? 'Preview Kamera' : 'Uji kamera browser',
        exact: true,
      }),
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

test('preview menu auto-starts Web Central diagnostics and supports switching devices', async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', {
      configurable: true,
      value: async () => [
        { deviceId: 'test-front', kind: 'videoinput', label: 'Front camera' },
        { deviceId: 'test-rear', kind: 'videoinput', label: 'Rear camera' },
      ],
    })
  })
  const requests = await prepare(page, false, 'AI_WEB_CENTRAL')
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Uji kamera saja' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Hentikan', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Pindai peserta' })).toHaveCount(0)
  const picker = page.getByTestId('browser-camera-selector')
  await expect(picker.locator('option')).toHaveCount(3)
  await picker.selectOption('test-rear')
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(picker).toHaveValue('test-rear')
  await page.getByTestId('browser-fullscreen-open').click()
  await expect(page.getByTestId('browser-fullscreen-close')).toBeVisible()
  await expect(picker).toHaveCount(0)
  await expect(page.getByTestId('browser-fullscreen-open')).toHaveCount(0)
  await page.getByTestId('browser-fullscreen-close').click()
  await expect(picker).toBeVisible()
  await expect(picker).toHaveValue('test-rear')

  await simulateVisibility(page, true)
  await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
  await simulateVisibility(page, false)
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  expect(requests).toEqual([])
})

test('single physical camera and default alias do not show a picker', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', {
      configurable: true,
      value: async () => [
        { deviceId: 'default', kind: 'videoinput', label: 'Default' },
        { deviceId: 'only-camera', kind: 'videoinput', label: 'Single camera' },
      ],
    })
  })
  await prepare(page, false, 'AI_WEB_CENTRAL')
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(page.getByTestId('browser-camera-selector')).toHaveCount(0)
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
  await expect(page.getByTestId('browser-landmark-status')).toContainText('siap', {
    timeout: 45_000,
  })
  await expect
    .poll(() => page.locator('video').evaluate((v) => (v as HTMLVideoElement).videoWidth))
    .toBe(640)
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
  const status = page.getByTestId('browser-landmark-status')
  await expect(status).toContainText('Landmark: siap.', { timeout: 60_000 })
  await expect(status).toHaveAttribute('data-frame-ready', 'true', { timeout: 30_000 })
  expect(workers.filter((url) => url.includes('faceLandmarker'))).toEqual([])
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

// Reproduce visibility changes without requesting a physical camera.
async function simulateVisibility(page: Page, hidden: boolean) {
  await page.evaluate((hidden) => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: hidden })
    document.dispatchEvent(new Event('visibilitychange'))
  }, hidden)
}

async function deferCameraPermission(page: Page) {
  await page.evaluate(() => {
    const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices)
    const fixture = {
      requested: false,
      media: null as MediaStream | null,
      allow: () => {},
    }
    Object.defineProperty(window, '__qaPermission', { value: fixture })
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
      configurable: true,
      value: (constraints: MediaStreamConstraints) => {
        fixture.requested = true
        return new Promise<MediaStream>((resolve, reject) => {
          fixture.allow = () => {
            void original(constraints).then((media) => {
              fixture.media = media
              resolve(media)
            }, reject)
          }
        })
      },
    })
  })
}

type PermissionFixture = {
  requested: boolean
  media: MediaStream | null
  allow: () => void
}
async function grantCameraPermission(page: Page) {
  await page.evaluate(() => {
    ;(window as Window & { __qaPermission?: PermissionFixture }).__qaPermission!.allow()
  })
}
async function waitForPermissionRequest(page: Page) {
  await expect
    .poll(() =>
      page.evaluate(
        () => (window as Window & { __qaPermission?: PermissionFixture }).__qaPermission?.requested,
      ),
    )
    .toBe(true)
}

test('idle preview ignores visibility changes and shows one clear local-only instruction', async ({
  page,
}) => {
  const requests = await prepare(page)
  await simulateVisibility(page, true)
  await simulateVisibility(page, false)
  await expect(
    page.getByRole('heading', { name: 'Aktifkan kamera untuk memulai.', exact: true }),
  ).toBeVisible()
  await expect(page.getByText('Aktifkan kamera untuk memulai.', { exact: true })).toHaveCount(1)
  await expect(page.getByText('Tidak mencatat presensi.', { exact: true })).toBeVisible()
  await expect(page.getByText('Kamera dihentikan untuk menjaga privasi.')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Uji kamera saja' })).toBeEnabled()
  expect(requests).toEqual([])
})

test('permission dialog may briefly hide mobile preview without cancelling start', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const requests = await prepare(page)
  await deferCameraPermission(page)
  await page.getByRole('button', { name: 'Uji kamera saja' }).click()
  await waitForPermissionRequest(page)
  await simulateVisibility(page, true)
  await simulateVisibility(page, false)
  await expect(page.getByText('MENYIAPKAN KAMERA', { exact: true })).toBeVisible()
  await grantCameraPermission(page)
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await simulateVisibility(page, true)
  await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
  await expect(
    page.getByText('Kamera dihentikan untuk menjaga privasi.', { exact: true }),
  ).toHaveCount(1)
  await simulateVisibility(page, false)
  await expect(page.getByRole('button', { name: 'Uji kamera saja' })).toBeEnabled()
  expect(await page.locator('video').evaluate((v) => (v as HTMLVideoElement).srcObject)).toBeNull()
  expect(
    await page.evaluate(() =>
      (window as Window & { __qaPermission?: PermissionFixture })
        .__qaPermission!.media!.getTracks()
        .every((track) => track.readyState === 'ended'),
    ),
  ).toBe(true)
  expect(requests).toEqual([])
})

for (const cancellation of ['hidden', 'pagehide', 'manual'] as const) {
  test('late permission result is released after ' + cancellation, async ({ page }) => {
    const requests = await prepare(page)
    await deferCameraPermission(page)
    await page.getByRole('button', { name: 'Uji kamera saja' }).click()
    await waitForPermissionRequest(page)
    if (cancellation === 'hidden') await simulateVisibility(page, true)
    else if (cancellation === 'pagehide')
      await page.evaluate(() => window.dispatchEvent(new Event('pagehide')))
    else await page.getByRole('button', { name: 'Hentikan' }).click()
    await grantCameraPermission(page)
    await expect
      .poll(() =>
        page.evaluate(() => {
          const media = (window as Window & { __qaPermission?: PermissionFixture }).__qaPermission
            ?.media
          return !!media && media.getTracks().every((track) => track.readyState === 'ended')
        }),
      )
      .toBe(true)
    await simulateVisibility(page, false)
    await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Uji kamera saja' })).toBeEnabled()
    expect(
      await page.locator('video').evaluate((v) => (v as HTMLVideoElement).srcObject),
    ).toBeNull()
    expect(requests).toEqual([])
  })
}

test('device enumeration failure does not stop a functioning preview', async ({ page }) => {
  const requests = await prepare(page)
  await page.evaluate(() => {
    Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', {
      configurable: true,
      value: async () => {
        throw new Error('Enumeration not available')
      },
    })
  })
  await page.getByRole('button', { name: 'Uji kamera saja' }).click()
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Hentikan' }).click()
  await expect(page.getByText('KAMERA NONAKTIF', { exact: true })).toBeVisible()
  expect(requests).toEqual([])
})

test('authorized identity preview requests verification only with consent and never opens attendance leases', async ({
  page,
  browserName,
}) => {
  test.skip(process.env.PRESENSI_E2E_PRODUCTION_CSP !== '1', 'requires production worker asset')
  if (browserName === 'webkit') {
    // Windows WebKit has no MediaStream or canvas.captureStream. Supply the
    // same moving synthetic source as the worker test, on the DOM path.
    await page.addInitScript(() => {
      if (typeof MediaStream !== 'undefined') return
      const track = { stop() {}, addEventListener() {}, getSettings: () => ({}) }
      const stream = { getTracks: () => [track], getVideoTracks: () => [track] }
      Object.defineProperty(navigator, 'mediaDevices', {
        value: { getUserMedia: async () => stream, enumerateDevices: async () => [] },
      })
      Object.defineProperties(HTMLVideoElement.prototype, {
        srcObject: { writable: true, value: null },
        videoWidth: { get: () => 640 },
        videoHeight: { get: () => 480 },
        readyState: { get: () => 4 },
        currentTime: { get: () => performance.now() / 1000 },
        play: { value: async () => undefined },
      })
      const draw = CanvasRenderingContext2D.prototype.drawImage
      CanvasRenderingContext2D.prototype.drawImage = function (
        this: CanvasRenderingContext2D,
        ...args: unknown[]
      ) {
        if (!(args[0] instanceof HTMLVideoElement)) return Reflect.apply(draw, this, args)
        this.fillStyle = 'hsl(' + (Math.floor(performance.now() / 5) % 360) + ',80%,50%)'
        this.fillRect(0, 0, this.canvas.width, this.canvas.height)
      }
    })
    await page.route('**/assets/domFaceLandmarker-*.js', (route) =>
      route.fulfill({
        contentType: 'application/javascript',
        body: `export async function createDomFaceLandmarker() {
          return { close(){}, detect(){return {faces:[{x:.25,y:.25,width:.5,height:.5,acceptable:true}],width:640,height:480}} }
        }`,
      }),
    )
  }
  await page.route('**/assets/faceLandmarker.worker-*.js', (route) =>
    route.fulfill({
      contentType: 'application/javascript',
      body: `self.addEventListener('message', ({data}) => {
      if(data.type === 'initialize') self.postMessage({type:'ready',delegate:'CPU'});
      if(data.type === 'frame') {
        self.postMessage({type:'result',faces:[{x:.25,y:.25,width:.5,height:.5,acceptable:true}],width:data.bitmap.width,height:data.bitmap.height,inferenceMs:1,delegate:'CPU'});
        data.bitmap.close();
      }
    });`,
    }),
  )
  await page.setViewportSize({ width: 360, height: 640 })
  let attempts = 0
  const requestTimes: number[] = []
  const requests = await prepare(page, false, 'AI_WEB_CENTRAL', '', true)
  await page.route('**/api/v1/browser-capture/identity-preview?supervised=true', async (route) => {
    attempts++
    expect(route.request().method()).toBe('POST')
    expect(route.request().postDataBuffer()?.readUInt32BE(0)).toBe(5)
    requestTimes.push(Date.now())
    if (attempts === 1)
      return route.fulfill({
        headers: { 'X-Preview-Interval': '2' },
        json: { outcome: 'retry', reason: 'frame_blurry' },
      })
    if (attempts === 2)
      return route.fulfill({
        status: 429,
        headers: { 'Retry-After': '2' },
        json: { error: { code: 'preview_rate_limit', message: 'Tunggu' } },
      })
    await route.fulfill({
      json: {
        outcome: 'verified',
        student_name: 'Siswa Sintetis',
        student_number: 'S-001',
        class_names: ['Kelas Sintetis'],
      },
    })
  })
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(page.getByText('Wajah terdeteksi.', { exact: true })).toBeVisible()
  expect(attempts).toBe(0)
  await page.getByTestId('identity-preview-toggle').check()
  await expect(page.getByTestId('identity-preview-wait')).toBeVisible({ timeout: 15000 })
  await expect(page.getByTestId('identity-preview-result')).toContainText('Gambar buram')
  await expect(page.getByText(/Tidak perlu membuka sesi/)).toBeVisible()
  await expect.poll(() => attempts, { timeout: 15000 }).toBe(2)
  await expect(page.getByTestId('identity-preview-wait')).toBeVisible()
  await expect(page.getByTestId('identity-preview-result')).toContainText('dijeda sementara')
  await page.getByTestId('identity-preview-toggle').uncheck()
  await expect(page.getByTestId('identity-preview-wait')).toHaveCount(0)
  await page.getByTestId('identity-preview-toggle').check()
  await expect(page.getByText('Siswa Sintetis', { exact: true })).toBeVisible({ timeout: 30000 })
  await expect(page.getByText('S-001', { exact: true })).toBeVisible()
  await expect(page.getByText('Kelas Sintetis', { exact: true })).toBeVisible()
  expect(attempts).toBe(3)
  expect(requestTimes[1]! - requestTimes[0]!).toBeGreaterThanOrEqual(2000)
  expect(requestTimes[2]! - requestTimes[1]!).toBeGreaterThanOrEqual(2000)
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollHeight - innerHeight))
    .toBeLessThanOrEqual(1)
  await expect(page.locator('.capture-video')).toBeInViewport()
  await page.getByTestId('identity-preview-toggle').uncheck()
  await expect(page.getByText('Siswa Sintetis', { exact: true })).toHaveCount(0)
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  expect(requests.filter((url) => url.includes('/leases'))).toEqual([])
})

test('authorized identity preview retries on the same camera in 4:3 and respects a manual format', async ({
  page,
  browserName,
}) => {
  test.skip(
    browserName !== 'chromium' || process.env.PRESENSI_E2E_PRODUCTION_CSP !== '1',
    'desktop with production worker',
  )
  await page.route('**/assets/faceLandmarker.worker-*.js', (route) =>
    route.fulfill({
      contentType: 'application/javascript',
      body: `self.onmessage=({data})=>{
      if(data.type==='initialize') self.postMessage({type:'ready',delegate:'CPU'});
      if(data.type==='frame'){
        self.postMessage({type:'result',faces:[{x:.25,y:.25,width:.5,height:.5,acceptable:true}],width:data.bitmap.width,height:data.bitmap.height,inferenceMs:1,delegate:'CPU'});
        data.bitmap.close();
      }
    }`,
    }),
  )
  const requests = await prepare(page, false, 'AI_WEB_CENTRAL', '', true)
  await page.goto('/app/camera-preview?wideTest')
  const sizes: number[] = []
  await page.route('**/api/v1/browser-capture/identity-preview?supervised=true', async (route) => {
    sizes.push(await page.locator('video').evaluate((v) => (v as HTMLVideoElement).videoWidth))
    await route.fulfill({
      json:
        sizes.length <= 2
          ? { outcome: 'retry', reason: 'face_not_verified' }
          : { outcome: 'verified', student_name: 'QA', student_number: '001', class_names: ['QA'] },
    })
  })
  const picker = page.getByLabel('Format kamera')
  await expect(picker).toBeVisible()
  await page.getByTestId('identity-preview-toggle').check()
  await expect(page.getByText('Identitas terverifikasi')).toBeVisible({ timeout: 18000 })
  expect(sizes).toEqual([1280, 1280, 640])
  await picker.selectOption('wide')
  await expect.poll(() => sizes.length).toBe(4)
  expect(sizes[3]).toBe(1280)
  await page.getByTestId('identity-preview-toggle').uncheck()
  await expect(page.getByText('Identitas terverifikasi')).toHaveCount(0)
  expect(requests.filter((url) => url.includes('/leases'))).toEqual([])
})
