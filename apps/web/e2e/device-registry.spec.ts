import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

const deviceId = 'f0591f13-e2ab-4b6e-8ba2-23ebca5d18ce'

async function loginAsAdmin(page: Page): Promise<void> {
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/sessions?**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'synthetic-device-registry-token',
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
      },
    }),
  )

  await page.goto('/auth/login?redirect=/app/devices')
  await page.getByLabel('Email sekolah').fill('admin@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/devices$/)
}

test('AI_EDGE admin confirms device removal and can inspect the inactive device', async ({
  page,
}) => {
  // Fallback generik DULU agar request yang belum di-stub tidak jatuh ke API dev lokal (401 -> logout).
  await page.route('**/api/v1/**', (route) => {
    return route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    })
  })
  let isActive = true
  let isRemoved = false
  let deleteRequests = 0
  const device = {
    device_id: deviceId,
    laboratory_id: 'synthetic-lab-id',
    laboratory_code: 'K-1',
    laboratory_name: 'Kimia 1',
    name: 'tes-perangkat1',
    device_type: 'edge_pc',
    deployment_profile: 'AI_EDGE',
    app_version: null,
    model_version: null,
    camera_status: 'unknown',
    camera_enabled: true,
    latency_summary: null,
    config_applied_revision: 0,
    config_apply_status: 'not_configured',
    config_error_code: null,
    health_status: 'offline',
    heartbeat_timeout_seconds: 60,
    is_active: true,
    last_seen_at: null,
    created_at: '2026-10-01T00:00:00Z',
  }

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
  await page.route('**/api/v1/laboratories?**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/devices**', async (route) => {
    const request = route.request()
    if (request.method() === 'DELETE') {
      deleteRequests += 1
      const permanent = new URL(request.url()).searchParams.get('permanent') === 'true'
      if (permanent) isRemoved = true
      else isActive = false
      return route.fulfill({ status: 204 })
    }
    const url = new URL(request.url())
    const activeFilter = url.searchParams.get('is_active')
    const profileFilter = url.searchParams.get('deployment_profile')
    const visible =
      !isRemoved &&
      (profileFilter === null || profileFilter === 'AI_EDGE') &&
      (activeFilter === null || String(isActive) === activeFilter)
    return route.fulfill({
      status: 200,
      json: {
        items: visible ? [{ ...device, is_active: isActive }] : [],
        pagination: { total: visible ? 1 : 0, limit: 10, offset: 0 },
      },
    })
  })

  await loginAsAdmin(page)
  const deviceRow = page.getByRole('row').filter({ hasText: 'tes-perangkat1' })
  await expect(deviceRow).toBeVisible()
  await expect(page.getByRole('button', { name: 'Siapkan kamera' })).toHaveCount(0)

  await deviceRow.getByRole('button', { name: 'Nonaktifkan tes-perangkat1' }).click()
  const confirmation = page.getByRole('alertdialog')
  await expect(confirmation).toContainText('Data presensi dan audit lama tetap tersimpan')
  await expect(
    confirmation.getByRole('button', { name: 'Ya, nonaktifkan perangkat' }),
  ).toBeVisible()
  expect(deleteRequests).toBe(0)

  await confirmation.getByRole('button', { name: 'Ya, nonaktifkan perangkat' }).click()
  await expect(page.getByText('Belum ada perangkat dalam daftar ini.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Siapkan kamera' })).toBeVisible()
  expect(deleteRequests).toBe(1)

  await page.getByLabel('Tampilkan perangkat nonaktif').check()
  const inactiveDeviceRow = page.getByRole('row').filter({ hasText: 'tes-perangkat1' })
  await expect(inactiveDeviceRow).toBeVisible()
  await expect(inactiveDeviceRow.getByRole('button', { name: 'Lanjutkan setup' })).toBeDisabled()
  await inactiveDeviceRow.getByRole('button', { name: 'Hapus permanen tes-perangkat1' }).click()
  const permanentConfirmation = page.getByRole('alertdialog')
  await expect(permanentConfirmation).toContainText(
    'dihapus dari daftar hanya jika tidak memiliki riwayat',
  )
  await permanentConfirmation.getByRole('button', { name: 'Ya, hapus permanen' }).click()
  await expect(page.getByText('Belum ada perangkat dalam daftar ini.')).toBeVisible()
  expect(deleteRequests).toBe(2)
})

test('AI_EDGE admin can pause and reactivate the camera without removing the device', async ({
  page,
}) => {
  // Fallback generik DULU agar request yang belum di-stub tidak jatuh ke API dev lokal (401 -> logout).
  await page.route('**/api/v1/**', (route) => {
    return route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    })
  })
  let cameraEnabled = true
  let setupCardLoads = 0
  const cameraCommands: boolean[] = []
  const device = {
    device_id: deviceId,
    laboratory_id: 'synthetic-lab-id',
    laboratory_code: 'K-1',
    laboratory_name: 'Kimia 1',
    name: 'tes-perangkat1',
    device_type: 'edge_pc',
    deployment_profile: 'AI_EDGE',
    app_version: null,
    model_version: null,
    camera_status: 'online',
    latency_summary: null,
    config_applied_revision: 0,
    config_apply_status: 'not_configured',
    config_error_code: null,
    health_status: 'online',
    heartbeat_timeout_seconds: 60,
    is_active: true,
    last_seen_at: '2026-11-19T08:00:00Z',
    created_at: '2026-10-01T00:00:00Z',
  }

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
  await page.route('**/api/v1/laboratories?**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/devices**', async (route) => {
    if (route.request().method() === 'PUT') {
      cameraEnabled = Boolean((route.request().postDataJSON() as { enabled: boolean }).enabled)
      cameraCommands.push(cameraEnabled)
      return route.fulfill({ status: 200, json: { ...device, camera_enabled: cameraEnabled } })
    }
    if (new URL(route.request().url()).searchParams.get('limit') === '1') {
      setupCardLoads += 1
    }
    return route.fulfill({
      status: 200,
      json: {
        items: [{ ...device, camera_enabled: cameraEnabled }],
        pagination: { total: 1, limit: 10, offset: 0 },
      },
    })
  })

  await loginAsAdmin(page)
  const row = page.getByRole('row').filter({ hasText: 'tes-perangkat1' })
  const setupCard = page.getByTestId('edge-setup-progress')
  await expect(row.getByRole('button', { name: 'Jeda kamera' })).toBeVisible()
  await expect(setupCard.getByRole('link', { name: 'Buka preview kamera' })).toBeVisible()
  const initialSetupLoads = setupCardLoads
  await row.getByRole('button', { name: 'Jeda kamera' }).click()
  await expect(row.getByRole('button', { name: 'Aktifkan kamera' })).toBeVisible()
  const activateFromSetup = setupCard.getByRole('button', { name: 'Aktifkan kamera' })
  await expect(activateFromSetup).toBeVisible()
  await expect(setupCard.getByRole('link', { name: 'Buka preview kamera' })).toHaveCount(0)
  await expect(row).toContainText('Menunggu agent dijeda')
  await expect(row).toContainText('Menunggu agent menghentikan kamera')
  expect(cameraEnabled).toBe(false)

  await activateFromSetup.click()
  await expect(row.getByRole('button', { name: 'Jeda kamera' })).toBeVisible()
  await expect(activateFromSetup).toHaveCount(0)
  await expect(setupCard.getByRole('link', { name: 'Buka preview kamera' })).toBeVisible()
  expect(setupCardLoads).toBe(initialSetupLoads)
  expect(cameraCommands).toEqual([false, true])
})

test('late runtime feedback from the old camera does not change current AI readiness', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const model = 'opencv-zoo-sface-2021dec'
  const oldCamera = {
    device_id: 'camera-old-fixture',
    laboratory_id: 'lab-fixture',
    laboratory_code: 'LAB-1',
    laboratory_name: 'Lab QA',
    name: 'Kamera sebelumnya',
    device_type: 'edge_pc',
    deployment_profile: 'AI_EDGE',
    app_version: 'test',
    model_version: model,
    camera_status: 'online',
    camera_enabled: true,
    latency_summary: null,
    health_status: 'online',
    heartbeat_timeout_seconds: 60,
    is_active: true,
    last_seen_at: '2026-11-29T01:00:00Z',
  }
  const replacement = {
    ...oldCamera,
    device_id: 'camera-new-fixture',
    name: 'Kamera pengganti',
  }
  const emptyPage = { items: [], pagination: { total: 0, limit: 100, offset: 0 } }
  let currentCamera = oldCamera
  let oldRequestSeen = false
  let deliverOld!: () => void
  const holdOld = new Promise<void>((resolve) => (deliverOld = resolve))
  const writes: string[] = []
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: emptyPage }))
  await page.route('**/api/v1/admin/system/ai-readiness', (route) =>
    route.fulfill({
      json: {
        deployment_profile: 'AI_EDGE',
        enrollment_models_ready: true,
        enrollment_model_version: model,
        central_ai_status: 'disabled',
      },
    }),
  )
  await page.route('**/api/v1/devices?**', (route) => {
    if (route.request().method() !== 'GET') writes.push(route.request().method())
    return route.fulfill({
      json: { items: [currentCamera], pagination: { total: 1, limit: 10, offset: 0 } },
    })
  })
  await page.route('**/api/v1/admin/settings/devices/*', async (route) => {
    if (route.request().method() !== 'GET') writes.push(route.request().method())
    const id = new URL(route.request().url()).pathname.split('/').pop()
    const isOld = id === oldCamera.device_id
    if (isOld) {
      oldRequestSeen = true
      await holdOld
    }
    await route.fulfill({
      json: {
        device_id: id,
        deployment_profile: 'AI_EDGE',
        camera_enabled: true,
        revision: 1,
        settings: {
          min_top1_similarity: 0.4,
          min_top1_top2_margin: 0.1,
          calibration_reference: 'synthetic-lab-calibration',
        },
        applied_revision: isOld ? 0 : 1,
        apply_status: isOld ? 'error' : 'applied',
        error_code: isOld ? 'synthetic_fixture_error' : null,
      },
    })
  })

  try {
    await loginAsAdmin(page)
    await expect.poll(() => oldRequestSeen).toBe(true)
    currentCamera = replacement
    await page.getByLabel('Filter status perangkat').selectOption('online')
    const setup = page.getByTestId('edge-setup-progress')
    await expect(setup).toContainText('AI siap menerima sesi')
    await expect(
      page.locator('td[data-label="Perangkat"]').filter({ hasText: 'Kamera pengganti' }),
    ).toBeVisible()
    const late = page.waitForResponse('**/api/v1/admin/settings/devices/camera-old-fixture')
    deliverOld()
    await (await late).finished()
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    )
    await expect(setup).toContainText('AI siap menerima sesi')
    await expect(setup).not.toContainText('Konfigurasi AI gagal diterapkan')
    expect(writes).toEqual([])
  } finally {
    deliverOld()
  }
})
