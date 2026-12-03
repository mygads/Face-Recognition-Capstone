import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

async function openSyntheticPreview(page: Page, baseURL: string | undefined) {
  if (!baseURL) throw new Error('Camera preview fixture requires a Playwright baseURL')
  const origin = new URL(baseURL).origin
  let attendanceRecorded = false
  let recognitionState = 'waiting_for_calibration'
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/browser-capture/capabilities', (route) =>
    route.fulfill({ json: { deployment_profile: 'AI_EDGE', enabled: false } }),
  )
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'synthetic-preview-operator-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      status: 200,
      json: {
        id: 'synthetic-admin',
        email: 'admin@example.test',
        full_name: 'Synthetic Administrator',
        roles: ['ADMIN'],
        permissions: [
          'manage_master_data',
          'manage_accounts',
          'manage_settings',
          'roster_read',
          'laboratory_read',
          'device_operate',
          'schedule_read',
          'schedule_manage',
          'session_operate',
          'enrollment_manage',
          'attendance_read',
          'attendance_correct',
          'reports_read',
        ],
        must_change_password: false,
      },
    }),
  )
  await page.route('**/api/v1/admin/system/ai-readiness', (route) =>
    route.fulfill({
      status: 200,
      json: {
        deployment_profile: 'AI_EDGE',
        enrollment_models_ready: true,
        enrollment_model_version: 'opencv-zoo-sface-2021dec',
        enrollment_quality_revision: 0,
        central_ai_status: 'disabled',
        central_ai_models_ready: null,
        central_ai_model_version: null,
        central_ai_thresholds_configured: null,
        central_ai_recognition_ready: null,
        central_ai_config_desired_revision: null,
        central_ai_config_applied_revision: null,
        central_ai_config_sync_status: null,
      },
    }),
  )
  await page.route('**/api/v1/devices?**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: [
          {
            device_id: '00000000-0000-4000-8000-000000000001',
            name: 'Synthetic camera',
            laboratory_id: 'synthetic-lab',
            deployment_profile: 'AI_EDGE',
            is_active: true,
          },
        ],
        pagination: { total: 1, limit: 10, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/laboratories?**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('http://127.0.0.1:8765/**', async (route) => {
    const request = route.request()
    const syntheticFrame = Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nAAAAABJRU5ErkJggg==',
      'base64',
    )
    const headers = {
      'Access-Control-Allow-Origin': origin,
      'Access-Control-Allow-Headers':
        'Authorization, Content-Type, X-Presensi-Preview-Token, X-Presensi-Preview-Device-ID',
      'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
      'Cache-Control': 'no-store',
    }
    if (request.method() === 'OPTIONS') {
      await route.fulfill({ status: 204, headers })
    } else if (
      request.url().endsWith('/v1/session?purpose=camera-preview') &&
      request.method() === 'POST'
    ) {
      expect(request.headers()['x-presensi-preview-device-id']).toBe(
        '00000000-0000-4000-8000-000000000001',
      )
      await route.fulfill({
        status: 201,
        headers,
        json: { preview_token: 'synthetic-local-preview-token', attendance_suppressed: true },
      })
    } else if (request.url().includes('/v1/stream?')) {
      await route.fulfill({
        status: 200,
        headers: { ...headers, 'Content-Type': 'image/png' },
        body: syntheticFrame,
      })
    } else if (request.url().endsWith('/v1/frame.jpg')) {
      await route.fulfill({
        status: 200,
        headers: { ...headers, 'Content-Type': 'image/png' },
        body: syntheticFrame,
      })
    } else if (request.url().endsWith('/v1/status')) {
      await route.fulfill({
        status: 200,
        headers,
        json: {
          device_id: '00000000-0000-4000-8000-000000000001',
          camera_open: true,
          session_active: true,
          recognition_state: recognitionState,
          display_name: 'Siswa Sintetis',
          diagnostic_candidate:
            recognitionState === 'waiting_for_calibration'
              ? {
                  display_name: 'Siswa Sintetis',
                  class_name: 'MIPA 1',
                  similarity: 0.902,
                  updated_at: Date.now() / 1000,
                }
              : null,
          updated_at: Date.now() / 1000,
          camera_observation: {
            state: 'ready',
            message:
              'Frame siap diperiksa. Indikator ini belum memastikan identitas atau mencatat presensi.',
            frame_width: 1280,
            frame_height: 720,
            face_count: 1,
            faces: [
              {
                x: 0.4,
                y: 0.15,
                width: 0.2,
                height: 0.32,
                acceptable: true,
                quality_score: 0.9,
                reason_codes: [],
                face_pixels: 200,
                sharpness: 72,
                brightness: 96,
              },
            ],
          },
          attendance_result: attendanceRecorded
            ? {
                decision: 'recorded',
                attendance_status: 'present',
                display_name: 'Siswa Sintetis',
                updated_at: Date.now() / 1000,
              }
            : null,
        },
      })
    } else {
      await route.fulfill({ status: 200, headers, json: { closed: true } })
    }
  })

  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('admin@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/dashboard$/)
  await expect(page.getByTestId('camera-preview-link')).toBeVisible({ timeout: 5000 })
  await page.getByTestId('camera-preview-link').click()
  await page.getByRole('button', { name: 'Uji kamera', exact: true }).click()

  return {
    accept() {
      recognitionState = 'accepted'
    },
    record() {
      attendanceRecorded = true
    },
  }
}

test('AI_EDGE camera test displays quality but no classroom identity or attendance', async ({
  page,
  baseURL,
}) => {
  const preview = await openSyntheticPreview(page, baseURL)
  const section = page.getByTestId('camera-preview-page')
  const stream = page.getByTestId('preview-stream-img')
  await expect(page.getByRole('heading', { name: 'Preview Kamera Presensi' })).toBeVisible()
  await expect(stream).toBeVisible()
  // The 1×1 px synthetic image does not produce a mesh.
  await expect(page.getByTestId('face-overlay')).toHaveCount(0)
  await expect(page.getByText('Wajah terlihat jelas', { exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Atur kualitas kamera' })).toBeVisible()
  await expect(section).not.toContainText('Siswa Sintetis')
  await expect(section).not.toContainText('MIPA 1')
  await expect(page.getByRole('link', { name: 'Buka sesi presensi' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: /Ambil sampel/ })).toHaveCount(0)

  await page.getByRole('button', { name: 'Layar penuh' }).click()
  await expect(stream).toBeVisible()
  await expect(section).not.toContainText('Siswa Sintetis')
  await page.getByRole('button', { name: 'Keluar layar penuh' }).click()

  const nextStatus = page.waitForResponse((response) => response.url().endsWith('/v1/status'))
  preview.accept()
  preview.record()
  await nextStatus
  await expect(stream).toHaveCount(1)
  await expect(section).not.toContainText('Siswa Sintetis')
  await expect(section).not.toContainText('Presensi sudah tercatat')
})

test('AI_EDGE preview keeps video live if its mesh worker fails and retries only the overlay', async ({
  page,
  baseURL,
}) => {
  await page.addInitScript(() => {
    const NativeWorker = window.Worker
    let failFirstMesh = true
    window.Worker = class extends NativeWorker {
      constructor(url: string | URL, options?: WorkerOptions) {
        if (options?.name === 'presensi-face-mesh' && failFirstMesh) {
          failFirstMesh = false
          throw new Error('Injected browser worker startup failure')
        }
        super(url, options)
      }
    }
  })
  await openSyntheticPreview(page, baseURL)

  const stream = page.getByTestId('preview-stream-img')
  const before = await stream.getAttribute('src')
  const warning = page.getByTestId('preview-mesh-unavailable')
  await expect(warning).toContainText('Video tetap bisa dipakai untuk mengecek kamera.')
  await expect(stream).toBeVisible()
  await expect(page.getByTestId('face-overlay')).toHaveCount(0)
  await page.getByRole('button', { name: 'Coba ulang garis bantu' }).click()
  await expect(warning).toHaveCount(0)
  expect(await stream.getAttribute('src')).toBe(before)
})

test('lab preview opens when static AbortSignal composition helpers are unavailable', async ({
  page,
  baseURL,
}) => {
  await page.addInitScript(() => {
    for (const name of ['timeout', 'any']) {
      Object.defineProperty(AbortSignal, name, { configurable: true, value: undefined })
    }
  })
  await openSyntheticPreview(page, baseURL)
  await expect(page.getByRole('img', { name: 'Preview langsung kamera presensi' })).toBeVisible()
  await expect(page.getByText('Wajah terlihat jelas', { exact: true })).toBeVisible()
})
