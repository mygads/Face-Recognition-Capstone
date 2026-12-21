import { blinkWorker, webkitBlink } from './syntheticBlink'
import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.route('**/api/v1/public/display-profile', (route) =>
    route.fulfill({ json: { deployment_profile: 'AI_EDGE' } }),
  )
})

test('kiosk shows the current schedule and opens true browser fullscreen', async ({ page }) => {
  const snapshot = {
    laboratory_id: 'lab-kiosk-test',
    laboratory_name: 'Lab Kimia 1',
    session_id: null,
    subject: 'Praktikum Larutan',
    class_name: 'Kelas XI MIPA 2',
    status: 'scheduled',
    opened_at: null,
    present_count: 0,
    late_count: 0,
    total_roster: 0,
    students: [],
  }

  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({
      status: 200,
      json: [{ id: 'lab-kiosk-test', code: 'K-1', name: 'Lab Kimia 1' }],
    }),
  )
  await page.route('**/api/v1/public/kiosk-screens**', (route) =>
    route.fulfill({ status: 200, json: [] }),
  )
  await page.route('**/api/v1/public/display/session', (route) =>
    route.fulfill({
      status: 200,
      json: {
        display_token: 'synthetic-kiosk-display-token',
        expires_in_seconds: 3600,
        snapshot,
      },
    }),
  )
  await page.route('**/api/v1/public/display?*', (route) =>
    route.fulfill({ status: 200, json: snapshot }),
  )
  await page.route('**/api/v1/public/display/stream', (route) =>
    route.fulfill({
      status: 200,
      contentType: 'text/event-stream',
      body: `event: snapshot\ndata: ${JSON.stringify(snapshot)}\n\n`,
    }),
  )
  await page.route('http://127.0.0.1:8765/**', (route) => route.abort())

  await page.goto('/presensi')
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()

  await expect(page.getByTestId('display-session-state')).toHaveText('Jadwal menunggu dibuka')
  await expect(page.getByTestId('display-session-details')).toContainText(
    'Praktikum Larutan · Kelas XI MIPA 2 · Lab Kimia 1',
  )
  await expect(page.getByTestId('display-session-opened')).toHaveText(
    'Belum dibuka oleh guru atau laboran.',
  )
  await expect(page.getByText(/478 titik/)).toHaveCount(0)

  await expect(page.locator('.display-view.kiosk:fullscreen')).toHaveCount(1)
  await expect(page.getByRole('button', { name: 'Keluar layar penuh' })).toBeVisible()
  const cameraFrame = await page.locator('.camera-frame__viewport').boundingBox()
  const cameraActions = await page.locator('.kiosk__board-actions').boundingBox()
  expect(cameraFrame).not.toBeNull()
  expect(cameraActions).not.toBeNull()
  expect(Math.abs(cameraFrame!.width / cameraFrame!.height - 4 / 3)).toBeLessThan(0.03)
  expect(cameraFrame!.y + cameraFrame!.height).toBeLessThanOrEqual(cameraActions!.y)

  await page.getByRole('button', { name: 'Keluar layar penuh' }).click()
  await expect(page.locator('.display-view.kiosk:fullscreen')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Masuk layar penuh' })).toBeVisible()

  await page.reload()
  await expect(page.getByTestId('display-board')).toBeVisible()
  await expect(page.getByTestId('display-pin-input')).toHaveCount(0)
})

test('active kiosk guides one person using agent data without a browser model', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('Kiosk fixture requires a baseURL')
  const origin = new URL(baseURL).origin
  let crowded = false
  let freshObservation = true
  const snapshot = {
    laboratory_id: 'lab-kiosk-test',
    laboratory_name: 'Lab Kimia 1',
    session_id: 'session-test',
    subject: 'Praktikum Sintetis',
    class_name: 'Kelas Uji',
    status: 'active',
    opened_at: new Date().toISOString(),
    present_count: 0,
    late_count: 0,
    total_roster: 20,
    students: [],
  }
  const workers: string[] = []
  const modelRequests: string[] = []
  page.on('worker', (worker) => workers.push(worker.url()))
  page.on('request', (request) => {
    if (/face_landmarker\.task|vision_wasm/.test(request.url())) modelRequests.push(request.url())
  })
  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({ json: [{ id: 'lab-kiosk-test', code: 'K-1', name: 'Lab Kimia 1' }] }),
  )
  await page.route('**/api/v1/public/kiosk-screens**', (route) => route.fulfill({ json: [] }))
  await page.route('**/api/v1/public/display/session', (route) =>
    route.fulfill({
      json: { display_token: 'synthetic-kiosk', expires_in_seconds: 3600, snapshot },
    }),
  )
  await page.route('**/api/v1/public/display?*', (route) => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/public/display/stream', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: `event: snapshot\ndata: ${JSON.stringify({ ...snapshot, server_time: new Date().toISOString(), spotlight: null })}\n\n`,
    }),
  )
  await page.route('http://127.0.0.1:8765/**', (route) => {
    const headers = { 'Access-Control-Allow-Origin': origin, 'Cache-Control': 'no-store' }
    if (route.request().url().includes('/kiosk-hint')) {
      const face = { x: 0.2, y: 0.1, width: 0.4, height: 0.5, acceptable: true, role: 'primary' }
      return route.fulfill({
        headers,
        json: {
          camera_open: true,
          frame_fresh: true,
          observation_fresh: freshObservation,
          attendance_result: crowded ? null : 'pending',
          session_active: true,
          face_present: true,
          face_count: crowded ? 2 : 1,
          faces: crowded ? [face, { ...face, x: 0.6, role: 'background' }] : [face],
        },
      })
    }
    return route.fulfill({
      headers,
      contentType: 'image/png',
      body: Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nAAAAABJRU5ErkJggg==',
        'base64',
      ),
    })
  })
  await page.goto('/presensi')
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()
  await expect(page.getByTestId('display-agent-video')).toBeVisible()
  await expect(page.getByText('1 wajah', { exact: true })).toBeVisible()
  await expect(page.getByTestId('display-recognition-title')).toHaveText('Memeriksa kehadiran')
  await expect(page.locator('.face-overlay__coarse-box')).toHaveCount(1)
  await expect(page.locator('canvas.face-overlay__mesh')).toHaveCount(0)
  crowded = true
  await expect(page.getByText('2 wajah', { exact: true })).toBeVisible()
  await expect(page.getByText('Satu siswa di depan kamera.', { exact: true })).toBeVisible()
  await expect(page.getByTestId('face-overlay')).toHaveCount(0)
  freshObservation = false
  await expect(page.getByText('Status wajah belum tersedia', { exact: true })).toBeVisible()
  await expect(page.getByText('2 wajah', { exact: true })).toHaveCount(0)
  expect(workers).toEqual([])
  expect(modelRequests).toEqual([])
})

test('paired kiosk renders all 478 guide points automatically and allows an opt-out', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('Paired kiosk fixture requires a baseURL')
  const origin = new URL(baseURL).origin
  const deviceId = 'test-guide-device'
  let crowded = false
  const openedAt = new Date().toISOString()
  const snapshot = {
    laboratory_id: 'lab-guide-test',
    laboratory_name: 'Lab Uji',
    session_id: 'guide-session-test',
    subject: 'Praktikum Sintetis',
    class_name: 'Kelas Uji',
    status: 'active',
    opened_at: openedAt,
    present_count: 0,
    late_count: 0,
    waiting_count: 20,
    total_roster: 20,
    students: [],
  }
  const face = { x: 0.2, y: 0.1, width: 0.4, height: 0.5, acceptable: true, role: 'primary' }

  // A real Browser Worker exchanges real ImageBitmaps from the synthetic PNG.
  // Only the model output is faked, so the test uses no camera or face image.
  await page.addInitScript((box) => {
    const NativeWorker = window.Worker
    window.Worker = class extends NativeWorker {
      constructor(url: string | URL, options?: WorkerOptions) {
        if (options?.name !== 'presensi-face-mesh') {
          super(url, options)
          return
        }
        const workerCode = `
          self.onmessage = ({ data }) => {
            if (data.type === 'initialize') {
              self.postMessage({ type: 'ready', delegate: 'CPU' })
              return
            }
            if (data.type !== 'frame' || !(data.bitmap instanceof ImageBitmap)) return
            const { width, height } = data.bitmap
            data.bitmap.close()
            self.postMessage({
              type: 'result',
              width,
              height,
              inferenceMs: 1,
              delegate: 'CPU',
              faces: [{
                ...${JSON.stringify(box)},
                landmarks: Array.from({ length: 478 }, (_, i) => [0.30 + (i % 7) * 0.025, 0.20 + (i % 11) * 0.025]),
              }],
            })
          }
        `
        const workerUrl = URL.createObjectURL(new Blob([workerCode], { type: 'text/javascript' }))
        super(workerUrl, options)
        this.addEventListener('message', () => URL.revokeObjectURL(workerUrl), { once: true })
      }
    }
  }, face)

  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({ json: [{ id: snapshot.laboratory_id, code: 'K-2', name: 'Lab Uji' }] }),
  )
  await page.route('**/api/v1/public/kiosk-screens**', (route) =>
    route.fulfill({
      json: [{ device_id: deviceId, display_name: 'Kios Uji', camera_label: null }],
    }),
  )
  await page.route('**/api/v1/public/kiosk-display/session', (route) => {
    expect(route.request().postDataJSON()).toMatchObject({ device_id: deviceId })
    return route.fulfill({
      json: { display_token: 'synthetic-guide', expires_in_seconds: 3600, snapshot },
    })
  })
  await page.route('**/api/v1/public/kiosk-display?*', (route) => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/public/kiosk-display/stream', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: `event: snapshot\ndata: ${JSON.stringify({ ...snapshot, server_time: openedAt, spotlight: null })}\n\n`,
    }),
  )
  await page.route('http://127.0.0.1:8765/**', (route) => {
    const headers = { 'Access-Control-Allow-Origin': origin, 'Cache-Control': 'no-store' }
    if (route.request().url().includes('/kiosk-hint')) {
      return route.fulfill({
        headers,
        json: {
          device_id: deviceId,
          camera_open: true,
          frame_fresh: true,
          observation_fresh: true,
          session_active: true,
          face_present: true,
          face_count: crowded ? 2 : 1,
          faces: crowded ? [face, { ...face, x: 0.6, role: 'background' }] : [face],
        },
      })
    }
    return route.fulfill({
      headers,
      contentType: 'image/png',
      body: Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAABAAAAAMCAAAAABOjGJdAAAA10lEQVR4AQHMADP/AFpaWlpaWlpaWlpaWlpaWloAWlpaWlpaWlpaWlpaWlpaWgBaWlpaWlpaWlpaWlpaWlpaAFpaWlpaWlpaWlpaWlpaWloAWlpaWlpaWlpaWlpaWlpaWgBaWlpaWlpaWlpaWlpaWlpaAFpaWlpaWlpaWlpaWlpaWloAWlpaWlpaWlpaWlpaWlpaWgBaWlpaWlpaWlpaWlpaWlpaAFpaWlpaWlpaWlpaWlpaWloAWlpaWlpaWlpaWlpaWlpaWgBaWlpaWlpaWlpaWlpaWlpa51JDgRTyXU8AAAAASUVORK5CYII=',
        'base64',
      ),
    })
  })

  await page.goto('/presensi')
  await expect(page.getByRole('radio', { name: /Kios Uji/ })).toBeChecked()
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()
  const video = page.getByTestId('display-agent-video')
  const dots = page.getByTestId('display-guide-dots')
  const toggle = page.getByTestId('display-guide-toggle')
  const status = page.getByTestId('display-guide-status')
  await expect(video).toBeVisible()
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  await expect(dots.locator('circle')).toHaveCount(478)
  await expect(dots.locator('path')).toHaveAttribute('d', /M.+L.+/)
  await expect(page.locator('canvas.face-overlay__mesh')).toHaveCount(0)

  crowded = true
  await expect(status).toContainText('Berdiri sendiri')
  await expect(dots).toHaveCount(0)
  crowded = false
  await expect(dots.locator('circle')).toHaveCount(478)

  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', 'false')
  await expect(status).toContainText('dimatikan')
  await expect(dots).toHaveCount(0)
  await expect(page.locator('.face-overlay__coarse-box')).toHaveCount(1)
  await expect(video).toBeVisible()
})

test('a confirmed result clears locally so the next person sees the queue instruction', async ({
  page,
  baseURL,
}) => {
  if (!baseURL) throw new Error('Kiosk fixture requires a baseURL')
  const origin = new URL(baseURL).origin
  const now = new Date()
  const snapshot = {
    laboratory_id: 'lab-timed-kiosk',
    laboratory_name: 'Lab Uji',
    session_id: 'session-timed-kiosk',
    subject: 'Praktikum Sintetis',
    class_name: 'Kelas Uji',
    status: 'active',
    opened_at: now.toISOString(),
    present_count: 1,
    late_count: 0,
    total_roster: 3,
    students: [],
  }
  const liveUpdate = {
    ...snapshot,
    waiting_count: 2,
    grace_period_minutes: 15,
    server_time: now.toISOString(),
    spotlight: {
      full_name: 'Peserta Sintetis',
      status: 'present',
      source: 'face_recognition',
      recognition_event_id: 'event-synthetic',
      recorded_at: new Date(now.getTime() - 1000).toISOString(),
    },
  }
  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({ json: [{ id: snapshot.laboratory_id, code: 'K1', name: 'Lab Uji' }] }),
  )
  await page.route('**/api/v1/public/kiosk-screens**', (route) => route.fulfill({ json: [] }))
  await page.route('**/api/v1/public/display/session', (route) =>
    route.fulfill({
      json: { display_token: 'synthetic-kiosk', expires_in_seconds: 3600, snapshot },
    }),
  )
  await page.route('**/api/v1/public/display?*', (route) => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/public/display/stream', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: `event: snapshot\ndata: ${JSON.stringify(liveUpdate)}\n\n`,
    }),
  )
  await page.route('http://127.0.0.1:8765/**', (route) => {
    const headers = { 'Access-Control-Allow-Origin': origin, 'Cache-Control': 'no-store' }
    if (route.request().url().includes('/kiosk-hint')) {
      const box = { x: 0.2, y: 0.1, width: 0.4, height: 0.5, acceptable: false, role: 'ambiguous' }
      return route.fulfill({
        headers,
        json: {
          camera_open: true,
          frame_fresh: true,
          observation_fresh: true,
          attendance_result: null,
          session_active: true,
          face_present: true,
          face_count: 2,
          faces: [box, { ...box, x: 0.25 }],
        },
      })
    }
    return route.fulfill({
      headers,
      contentType: 'image/png',
      body: Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nAAAAABJRU5ErkJggg==',
        'base64',
      ),
    })
  })
  await page.goto('/presensi')
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()
  const receipt = page.getByTestId('display-spotlight')
  await expect(receipt).toContainText('Peserta S.')
  const liveStatus = page.getByTestId('display-live-status')
  await expect(liveStatus).toHaveAttribute('role', 'status')
  await expect(liveStatus).toContainText('Presensi dikonfirmasi')
  await expect(receipt).toHaveCount(0, { timeout: 3900 })
  await expect(page.getByText('Peserta S.', { exact: true })).toHaveCount(0)
  await expect(page.getByTestId('display-recognition-title')).toHaveText(
    'Satu siswa di depan kamera',
  )
  await expect(liveStatus).toHaveText('Satu siswa di depan kamera')
  await expect(page.getByTestId('display-session-stats')).toContainText('Hadir 1')
})

test('activation retries the kiosk list without sending a PIN to the lab endpoint', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 720 })
  let screenReads = 0
  let kioskStarts = 0
  let publicStarts = 0
  const snapshot = {
    laboratory_id: 'lab-kiosk-test',
    laboratory_name: 'Lab Kimia Uji',
    session_id: null,
    subject: 'Praktikum Sintetis',
    class_name: 'Kelas QA',
    status: 'scheduled',
    opened_at: null,
    present_count: 0,
    late_count: 0,
    total_roster: 0,
    students: [],
  }
  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({ json: [{ id: 'lab-kiosk-test', code: 'K-1', name: 'Lab Kimia Uji' }] }),
  )
  await page.route('**/api/v1/public/kiosk-screens**', (route) => {
    expect(new URL(route.request().url()).searchParams.get('laboratory_id')).toBe('lab-kiosk-test')
    screenReads += 1
    return screenReads === 1
      ? route.fulfill({
          status: 503,
          json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
        })
      : route.fulfill({
          json: [{ device_id: 'screen-fixture', display_name: 'Kiosk Uji', camera_label: null }],
        })
  })
  await page.route('**/api/v1/public/display/session', (route) => {
    publicStarts += 1
    return route.fulfill({ status: 409, json: {} })
  })
  await page.route('**/api/v1/public/kiosk-display/session', (route) => {
    kioskStarts += 1
    expect(route.request().postDataJSON()).toMatchObject({ device_id: 'screen-fixture' })
    return route.fulfill({
      json: { display_token: 'synthetic-screen-fixture-token', expires_in_seconds: 3600, snapshot },
    })
  })
  await page.route('**/api/v1/public/kiosk-display?*', (route) => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/public/kiosk-display/stream', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: `event: snapshot\ndata: ${JSON.stringify(snapshot)}\n\n`,
    }),
  )
  await page.route('http://127.0.0.1:8765/**', (route) => route.abort())

  await page.goto('/presensi')
  await expect(page.getByRole('alert')).toContainText('Daftar layar belum dapat dimuat')
  await expect(page.getByRole('button', { name: 'Mulai Layar Presensi' })).toBeDisabled()
  await expect(page.getByTestId('display-pin-input')).toBeDisabled()
  await expect(page.getByRole('radio', { name: /Otomatis/ })).toHaveCount(0)
  expect(publicStarts).toBe(0)
  await page.getByTestId('retry-display-kiosks').press('Enter')
  await expect(page.getByRole('radio', { name: /Kiosk Uji/ })).toBeChecked()
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()
  await expect(page.getByTestId('display-board')).toBeVisible()
  expect(screenReads).toBe(2)
  expect(kioskStarts).toBe(1)
  expect(publicStarts).toBe(0)
})

test('stored kiosk session reconnects after a startup 503 without asking for a PIN', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 720 })
  const token = 'synthetic-stored-kiosk-token'
  await page.addInitScript(
    ({ token }) => {
      sessionStorage.setItem(
        'presensi.display_session.v1',
        JSON.stringify({
          token,
          laboratoryId: 'lab-restore-fixture',
          deviceId: 'screen-restore-fixture',
          expiresAt: Date.now() + 3600000,
        }),
      )
    },
    { token },
  )
  const snapshot = {
    laboratory_id: 'lab-restore-fixture',
    laboratory_name: 'Lab Pemulihan Uji',
    session_id: null,
    subject: null,
    class_name: null,
    status: null,
    opened_at: null,
    present_count: 0,
    late_count: 0,
    total_roster: 0,
    students: [],
  }
  const writes: string[] = []
  let screenReads = 0
  let streamConnections = 0
  page.on('request', (request) => {
    if (request.method() === 'POST' && request.url().includes('/api/v1/public/')) {
      writes.push(new URL(request.url()).pathname)
    }
  })
  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({
      json: [{ id: 'lab-restore-fixture', code: 'UJI', name: 'Lab Pemulihan Uji' }],
    }),
  )
  await page.route('**/api/v1/public/kiosk-screens**', (route) => route.fulfill({ json: [] }))
  await page.route('**/api/v1/public/kiosk-display?*', (route) => {
    expect(route.request().method()).toBe('GET')
    expect(route.request().headers()['authorization']).toBe(`Bearer ${token}`)
    screenReads += 1
    return screenReads === 1
      ? route.fulfill({
          status: 503,
          json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
        })
      : route.fulfill({ json: snapshot })
  })
  await page.route('**/api/v1/public/kiosk-display/stream', (route) => {
    expect(route.request().headers()['authorization']).toBe(`Bearer ${token}`)
    streamConnections += 1
    return route.fulfill({ contentType: 'text/event-stream', body: ': synthetic stream\n\n' })
  })
  await page.route('http://127.0.0.1:8765/**', (route) => route.abort())

  await page.goto('/presensi')
  await expect(page.getByRole('alert')).toContainText('Koneksi layar belum pulih')
  await expect(page.getByTestId('display-pin-input')).toHaveCount(0)
  expect(await page.evaluate(() => !!sessionStorage.getItem('presensi.display_session.v1'))).toBe(
    true,
  )
  await page.getByTestId('retry-display-restore').press('Enter')
  const board = page.getByTestId('display-board')
  await expect(board).toBeVisible()
  await expect(board).toBeFocused()
  await expect.poll(() => streamConnections).toBe(1)
  expect(screenReads).toBe(2)
  expect(writes).toEqual([])
})

test('kiosk expires on time when rotation remains pending', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.clock.install()
  await page.route('**/api/v1/auth/refresh', (route) =>
    route.fulfill({
      status: 401,
      json: { error: { code: 'unauthorized', message: 'No session' } },
    }),
  )
  const lab = { id: 'synthetic-expiry-lab', code: 'T-EXP', name: 'Lab Uji' }
  const snapshot = {
    laboratory_id: lab.id,
    laboratory_name: lab.name,
    session_id: null,
    subject: 'Jadwal Sintetis',
    class_name: 'Kelas Uji',
    status: 'scheduled',
    opened_at: null,
    present_count: 0,
    late_count: 0,
    total_roster: 0,
    students: [],
  }
  await page.route('**/api/v1/public/laboratories', (route) => route.fulfill({ json: [lab] }))
  await page.route('**/api/v1/public/kiosk-screens**', (route) => route.fulfill({ json: [] }))
  let opens = 0
  await page.route('**/api/v1/public/display/session', (route) => {
    opens += 1
    return route.fulfill({
      json: { display_token: 'synthetic-stalled-rotation', expires_in_seconds: 12, snapshot },
    })
  })
  await page.route('**/api/v1/public/display?*', (route) => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/public/display/stream', (route) =>
    route.fulfill({ contentType: 'text/event-stream', body: ': waiting\n\n' }),
  )
  let rotated = 0
  let releaseRotation!: () => void
  const waitForLateResponse = new Promise<void>((resolve) => (releaseRotation = resolve))
  await page.route('**/api/v1/public/display/rotate', async (route) => {
    rotated += 1
    await waitForLateResponse
    await route
      .fulfill({
        json: {
          display_token: 'synthetic-late-rotation',
          expires_in_seconds: 3600,
          snapshot: { ...snapshot, subject: 'Balasan Terlambat' },
        },
      })
      .catch(() => undefined)
  })
  await page.route('http://127.0.0.1:8765/**', (route) => route.abort())

  try {
    await page.goto('/presensi')
    await page.getByTestId('display-pin-input').fill('1234')
    await page.getByRole('button', { name: 'Mulai Layar Presensi' }).press('Enter')
    await expect(page.getByTestId('display-board')).toBeVisible()
    await page.clock.runFor(6500)
    await expect.poll(() => rotated).toBe(1)
    await expect(page.getByTestId('display-board')).toBeVisible()
    await page.clock.runFor(6000)
    await expect(page.getByTestId('display-board')).toHaveCount(0)
    await expect(page.getByText(/Minta petugas memasukkan PIN/)).toBeVisible()
    releaseRotation()
    await expect(page.getByText('Balasan Terlambat')).toHaveCount(0)
    expect(opens).toBe(1)
  } finally {
    releaseRotation()
  }
})

test('Web Central public kiosk auto-starts one camera and never grants a guest a capture lease', async ({
  page,
}) => {
  const snapshot = {
    laboratory_id: 'lab-browser',
    laboratory_name: 'Lab Browser',
    session_id: 'session-browser',
    subject: 'Praktikum Uji',
    class_name: 'Kelas Uji',
    status: 'active',
    opened_at: new Date().toISOString(),
    present_count: 0,
    late_count: 0,
    total_roster: 10,
    students: [],
  }
  let pinActivations = 0
  const forbiddenRequests: string[] = []
  page.on('request', (request) => {
    if (
      request.url().includes('127.0.0.1:8765') ||
      request.url().includes('/browser-capture/leases')
    )
      forbiddenRequests.push(request.url())
  })
  await page.route('**/api/v1/public/display-profile', (route) =>
    route.fulfill({ json: { deployment_profile: 'AI_WEB_CENTRAL' } }),
  )
  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({ json: [{ id: 'lab-browser', code: 'LAB-1', name: 'Lab Browser' }] }),
  )
  await page.route('**/api/v1/public/display/session', (route) => {
    pinActivations++
    return route.fulfill({
      json: {
        display_token: 'synthetic-browser-display-token',
        expires_in_seconds: 3600,
        snapshot,
      },
    })
  })
  await page.route('**/api/v1/public/display?*', (route) => route.fulfill({ json: snapshot }))
  await page.route('**/api/v1/public/display/stream', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body:
        'event: snapshot\ndata: ' +
        JSON.stringify({
          ...snapshot,
          server_time: new Date().toISOString(),
          spotlight: null,
        }) +
        '\n\n',
    }),
  )
  await page.route('**/api/v1/auth/refresh', (route) =>
    route.fulfill({ status: 401, json: { error: { code: 'unauthenticated' } } }),
  )
  await page.addInitScript(() => {
    Object.defineProperty(navigator.mediaDevices, 'enumerateDevices', {
      configurable: true,
      value: async () => [
        { deviceId: 'front', kind: 'videoinput', label: 'Front camera' },
        { deviceId: 'rear', kind: 'videoinput', label: 'Rear camera' },
      ],
    })
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
      configurable: true,
      value: async () => {
        const canvas = document.createElement('canvas')
        canvas.width = 640
        canvas.height = 480
        const context = canvas.getContext('2d')!
        let n = 0
        const draw = () => {
          context.fillStyle = 'hsl(' + ((n++ * 17) % 360) + ',70%,50%)'
          context.fillRect(0, 0, 640, 480)
        }
        draw()
        const stream = canvas.captureStream(20)
        const timer = setInterval(draw, 50)
        for (const track of stream.getTracks()) {
          const original = track.stop.bind(track)
          track.stop = () => {
            clearInterval(timer)
            original()
          }
        }
        return stream
      },
    })
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/presensi')
  await expect(page.getByTestId('display-open-staff')).toHaveCount(0)
  await expect(page.getByTestId('display-open-preview')).toHaveAttribute(
    'href',
    '/presensi?preview=1',
  )
  // Local preview must work without a PIN or a staff session.
  await page.getByTestId('display-open-preview').click()
  await expect(page.getByRole('heading', { name: 'Preview Kamera', exact: true })).toBeVisible()
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect
    .poll(() => page.locator('video').evaluate((v) => (v as HTMLVideoElement).videoWidth))
    .toBe(640)
  await page.getByRole('link', { name: 'Kembali ke layar presensi' }).click()
  await expect(page.getByTestId('display-open-preview')).toBeVisible()
  expect(forbiddenRequests).toEqual([])
  await expect(page.getByText('Kamera yang Diizinkan')).toHaveCount(0)
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()
  await expect(page.getByTestId('display-board')).toBeVisible()
  await expect(page.getByTestId('display-agent-video')).toHaveCount(0)
  await expect(page.getByText('Stream Lab Terputus')).toHaveCount(0)
  await expect(page.getByTestId('display-local-network-guidance')).toHaveCount(0)
  await expect(page.getByTestId('display-guide-toggle')).toHaveCount(0)
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect
    .poll(() => page.locator('video').evaluate((v) => (v as HTMLVideoElement).videoWidth))
    .toBe(640)
  await expect(page.locator('video')).toHaveCount(1)
  await expect(page.getByTestId('browser-camera-selector')).toBeVisible()
  await expect(page.locator('.kiosk__top').getByTestId('browser-camera-selector')).toBeVisible()
  await page.getByTestId('web-kiosk-fullscreen-open').click()
  await expect(page.getByTestId('web-kiosk-fullscreen-close')).toBeVisible()
  await expect(page.getByTestId('browser-camera-selector')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Ganti layar', exact: true })).not.toBeVisible()
  await page.getByTestId('web-kiosk-fullscreen-close').click()
  await expect(page.getByTestId('browser-camera-selector')).toBeVisible()
  await page.reload()
  await expect(page.getByTestId('display-board')).toBeVisible()
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(page.getByTestId('display-pin-input')).toHaveCount(0)
  expect(pinActivations).toBe(1)

  await expect(page.getByText('Aktivasi ulang diperlukan')).toBeVisible()
  await expect(page.getByTestId('display-staff-capture')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Hentikan', exact: true })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(
    true,
  )
  expect(forbiddenRequests).toEqual([])
  await expect(page.getByRole('link', { name: 'Masuk sebagai petugas' })).toHaveCount(0)
  expect(forbiddenRequests).toEqual([])
})

test('PIN grant activates Web Central presensi without staff login and survives refresh', async ({
  page,
  browserName,
}) => {
  if (browserName === 'webkit') await webkitBlink(page)
  await page.setViewportSize({ width: 390, height: 844 })
  // Simulate a proxy that accepts HTTP/2 but requires Content-Length on POST.
  // Only synthetic camera pixels are used in this test.
  await page.addInitScript(() => {
    const entries = performance.getEntriesByType.bind(performance)
    performance.getEntriesByType = (type) =>
      type === 'navigation'
        ? ([{ nextHopProtocol: 'h2' }] as PerformanceNavigationTiming[])
        : entries(type)
    const original = window.fetch.bind(window)
    let pending: { url: string; bytes: Uint8Array } | undefined
    window.fetch = async (request, init) => {
      if (
        request instanceof Request &&
        request.method === 'POST' &&
        request.url.includes('/attempts/')
      ) {
        if (request.redirect === 'error') {
          const bytes = new Uint8Array(await request.arrayBuffer())
          pending = { url: request.url, bytes }
          return new Response(null, { status: 411 })
        }
        if (pending) {
          const bytes = new Uint8Array(await request.clone().arrayBuffer())
          if (
            request.url === pending.url &&
            pending.bytes.length === bytes.length &&
            bytes.every((b, i) => b === pending!.bytes[i])
          ) {
            performance.mark('test-identical-retry')
          }
          pending = undefined
        }
      }
      return original(request, init)
    }
  })
  const snapshot = {
    laboratory_id: 'lab-browser',
    laboratory_name: 'Lab Browser',
    session_id: 'session-browser',
    subject: 'Praktikum Uji',
    class_name: 'Kelas Uji',
    status: 'active',
    opened_at: new Date().toISOString(),
    present_count: 0,
    waiting_count: 10,
    late_count: 0,
    total_roster: 10,
    students: [],
  }
  const forbiddenRequests: string[] = []
  page.on('request', (request) => {
    if (
      request.url().includes('127.0.0.1:8765') ||
      request.url().includes('/browser-capture/leases')
    )
      forbiddenRequests.push(request.url())
  })
  await page.route('**/api/v1/public/display-profile', (route) =>
    route.fulfill({ json: { deployment_profile: 'AI_WEB_CENTRAL' } }),
  )
  await page.route('**/api/v1/public/laboratories', (route) =>
    route.fulfill({ json: [{ id: 'lab-browser', code: 'LAB-1', name: 'Lab Browser' }] }),
  )
  await page.route('**/api/v1/public/display/session', (route) =>
    route.fulfill({
      json: {
        display_token: 'synthetic-browser-display-token',
        capture_token: 'synthetic-purpose-specific-pin-grant',
        expires_in_seconds: 3600,
        snapshot,
      },
    }),
  )
  await page.route('**/api/v1/public/display?*', (route) => {
    if (route.request().headers()['authorization'] !== 'Bearer synthetic-browser-display-token')
      return route.fulfill({ status: 401, json: { error: { code: 'display_token_invalid' } } })
    return route.fulfill({ json: snapshot })
  })
  await page.route('**/api/v1/public/display/stream', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body:
        'event: snapshot\ndata: ' +
        JSON.stringify({
          ...snapshot,
          server_time: new Date().toISOString(),
          spotlight: null,
        }) +
        '\n\n',
    }),
  )
  let staffRefreshes = 0
  await page.route('**/api/v1/auth/refresh', (route) => {
    staffRefreshes++
    return route.fulfill({ status: 503, json: { error: { code: 'unavailable' } } })
  })
  await page.addInitScript(() => {
    if (typeof MediaStream === 'undefined') return
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
      configurable: true,
      value: async () => {
        const canvas = document.createElement('canvas')
        canvas.width = 960
        canvas.height = 720
        const context = canvas.getContext('2d')!
        let n = 0
        const draw = () => {
          context.fillStyle = 'hsl(' + (n++ % 360) + ',70%,50%)'
          context.fillRect(0, 0, 960, 720)
        }
        draw()
        const stream = canvas.captureStream(20)
        const timer = setInterval(draw, 50)
        for (const track of stream.getTracks()) {
          const original = track.stop.bind(track)
          track.stop = () => {
            clearInterval(timer)
            original()
          }
        }
        return stream
      },
    })
  })

  await page.route('**/api/v1/browser-capture/kiosk/capabilities', (route) =>
    route.fulfill({
      json: { deployment_profile: 'AI_WEB_CENTRAL', enabled: true, consent_required: true },
    }),
  )
  let leases = 0
  let lostRequest = ''
  let checks = 0
  const videoHeight = () => page.locator('.capture-video').evaluate((el) => el.clientHeight)
  let initialHeight = 0
  let attempts = 0
  await page.route('**/api/v1/browser-capture/kiosk/leases', async (route) => {
    expect(route.request().headers()['authorization']).toBe(
      'Bearer synthetic-purpose-specific-pin-grant',
    )
    expect(route.request().method()).toBe('POST')
    expect(route.request().postDataJSON()).toEqual({
      session_id: snapshot.session_id,
      supervised: true,
    })
    leases++
    await route.fulfill({
      status: 201,
      json: {
        id: 'lease-test',
        station_id: 'station-test',
        session_id: snapshot.session_id,
        frames_per_attempt: 3,
        expires_at: new Date(Date.now() + 300000).toISOString(),
      },
    })
  })
  await page.route('**/api/v1/browser-capture/kiosk/leases/lease-test', async (route) => {
    expect(route.request().method()).toBe('DELETE')
    await route.fulfill({ status: 204, body: '' })
  })
  await page.route(
    '**/api/v1/browser-capture/kiosk/leases/lease-test/attempts/*',
    async (route) => {
      if (route.request().method() === 'GET') {
        expect(route.request().url()).toBe(lostRequest)
        checks++
        await expect(
          page.getByRole('heading', { name: 'Memeriksa catatan presensi' }),
        ).toBeVisible()
      } else {
        attempts++
        expect(await videoHeight()).toBe(initialHeight)
        expect(route.request().method()).toBe('POST')
        const body = route.request().postDataBuffer()
        expect(body && body.readUInt32BE(0)).toBe(3)
        const jpeg = body!.subarray(8, 8 + body!.readUInt32BE(4))
        const sof = jpeg.indexOf(Buffer.from([0xff, 0xc0]))
        expect(sof).toBeGreaterThan(0)
        // Keep native VGA on WebKit. Only the larger Chromium fixture downsizes again.
        expect(jpeg.readUInt16BE(sof + 7)).toBe(
          attempts === 2 && browserName === 'chromium' ? 512 : 640,
        )
        if (attempts === 1) {
          await route.fulfill({
            json: { attempt_id: 'synthetic-retry', outcome: 'retry', reason: 'frame_blurry' },
          })
          return
        }
        await expect(page.getByRole('heading', { name: 'Memverifikasi wajah' })).toBeVisible()
        await expect(page.getByRole('progressbar', { name: 'Menunggu hasil' })).toBeVisible()
        await expect(page.getByRole('button', { name: 'Pindai peserta' })).toHaveCount(0)
        if (attempts === 2) {
          lostRequest = route.request().url()
          await route.abort('failed')
          return
        }
      }
      await route.fulfill({
        json: {
          attempt_id: 'synthetic-attempt',
          outcome: attempts === 3 ? 'already_recorded' : 'recorded',
          student_name: 'Siswa Sintetis',
          student_number: 'S-001',
          status: 'present',
          attendance_at: new Date().toISOString(),
        },
      })
    },
  )
  // Synthetic visual signal and server response; never use student photos.
  await page.route(/\/faceLandmarker\.worker(?:-[\w-]+\.js|\.ts\?.*)$/, (route) =>
    route.fulfill({
      contentType: 'application/javascript',
      body: `${blinkWorker}
self.addEventListener('message', ({data}) => {
      if(data.type === 'initialize') setTimeout(()=>self.postMessage({type:'ready',delegate:'CPU'}),850);
      if(data.type === 'frame') {
        self.postMessage({type:'result',faces:[{x:.03,y:.1,width:.11,height:.12},sampleFace()],width:data.bitmap.width,height:data.bitmap.height,inferenceMs:1,delegate:'CPU'});
        data.bitmap.close();
      }
    });`,
    }),
  )
  await page.goto('/presensi')
  await page.getByTestId('display-pin-input').fill('1234')
  await page.getByRole('button', { name: 'Mulai Layar Presensi' }).click()
  await expect(page.getByText('KAMERA AKTIF', { exact: true })).toBeVisible()
  await expect(page.getByRole('progressbar', { name: 'Menyiapkan deteksi wajah' })).toBeVisible()
  initialHeight = await videoHeight()
  expect(initialHeight).toBeGreaterThan(0)
  await expect(page.getByText(/Pindai secara manual/)).toHaveCount(0)
  await expect(page.getByText(/Gambar buram.*otomatis/)).toBeVisible({ timeout: 12000 })
  if (browserName === 'chromium')
    expect(
      await page.evaluate(() => performance.getEntriesByName('test-identical-retry').length),
    ).toBe(1)
  await expect(page.getByRole('button', { name: 'Coba lagi', exact: true })).toHaveCount(0)
  await expect(page.locator('.live-hint')).toBeVisible()
  expect(await videoHeight()).toBe(initialHeight)
  expect(attempts).toBe(1)
  await expect(page.getByText('Siswa Sintetis', { exact: true })).toBeVisible({ timeout: 30000 })
  await expect(page.getByRole('heading', { name: 'Presensi berhasil' })).toBeVisible()
  expect(await videoHeight()).toBe(initialHeight)
  expect(attempts).toBe(2)
  const duration = await page.evaluate(
    () => performance.getEntriesByName('presensi.capture-to-confirmation')[0]?.duration,
  )
  expect(duration).toBeGreaterThan(0)
  const endToEnd = await page.evaluate(
    () => performance.getEntriesByName('presensi.face-to-confirmation')[0]?.duration,
  )
  // The first scan and automatic retry delay must count towards the total.
  expect(endToEnd! - duration!).toBeGreaterThanOrEqual(850 + 240)
  await expect(page.locator('.live-hint.confirmed')).toContainText('Sudah tercatat')
  await expect
    .poll(() =>
      page
        .locator('.face-overlay__mesh')
        .evaluate((el) => (el as HTMLCanvasElement).getContext('2d')?.fillStyle),
    )
    .toBe('#42ff87')
  for (const [width, height] of [
    [390, 844],
    [360, 640],
    [800, 390],
  ] as const) {
    await page.setViewportSize({ width, height })
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollHeight - innerHeight))
      .toBeLessThanOrEqual(1)
    const panel = await page.locator('.capture-result').boundingBox()
    expect(panel!.y + panel!.height).toBeLessThanOrEqual(height + 1)
    await expect(page.locator('.capture-video')).toBeInViewport()
  }
  await page.setViewportSize({ width: 390, height: 844 })
  expect(checks).toBe(1)
  await expect(page.getByText(/Dikonfirmasi dalam/)).toBeVisible()
  expect(leases).toBe(1)
  await expect(page.getByRole('link', { name: 'Masuk sebagai petugas' })).toHaveCount(0)
  await page.reload()
  await expect(page.getByTestId('display-board')).toBeVisible()
  await expect(page.getByTestId('display-pin-input')).toHaveCount(0)
  await expect(page.getByText('Siswa Sintetis', { exact: true })).toBeVisible({ timeout: 30000 })
  expect(leases).toBe(2)
  expect(attempts).toBe(3)
  await expect(page.getByRole('heading', { name: 'Sudah melakukan presensi' })).toBeVisible()
  await expect(page.getByText(/Dikonfirmasi dalam .* sejak wajah terdeteksi/)).toBeVisible()
  await page.getByRole('button', { name: 'Ganti layar' }).click()
  await expect(page.getByTestId('display-pin-input')).toBeVisible()
  expect(staffRefreshes).toBe(0)
  expect(forbiddenRequests).toEqual([])
})

test('unknown public display profile fails closed without contacting the native camera', async ({
  page,
}) => {
  const cameraRequests: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('127.0.0.1:8765')) cameraRequests.push(request.url())
  })
  await page.route('**/api/v1/public/display-profile', (route) =>
    route.fulfill({ json: { deployment_profile: 'unknown' } }),
  )
  await page.goto('/presensi')
  await expect(page.getByRole('alert')).toHaveText('Profil kamera belum dapat dimuat.')
  await expect(page.locator('video')).toHaveCount(0)
  expect(cameraRequests).toEqual([])
})
