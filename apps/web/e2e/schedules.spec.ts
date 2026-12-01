import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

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
        access_token: 'schedule-test-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      status: 200,
      json: {
        id: 'admin-1',
        email: 'admin@example.test',
        full_name: 'Test Administrator',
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
  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('admin@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/dashboard$/)
}

test('shows schedule conflict and saves a corrected schedule', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  // Fallback generik DULU agar request yang belum di-stub tidak jatuh ke API dev lokal (401 -> logout).
  await page.route('**/api/v1/**', (route) => {
    return route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    })
  })
  let schedule: Record<string, unknown> | null = null
  let createAttempt = 0
  let releaseSave!: () => void
  const holdSave = new Promise<void>((resolve) => (releaseSave = resolve))
  const timestamp = '2026-10-01T00:00:00Z'

  await page.route('**/api/v1/classes**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: 'class-1',
            code: 'X-A',
            name: 'Kelas X A',
            grade: 10,
            academic_year: '2026-2027',
            homeroom_teacher_id: null,
            is_active: true,
            created_at: timestamp,
            updated_at: timestamp,
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/laboratories**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: 'lab-1',
            code: 'LAB-A',
            name: 'Lab Biologi',
            location: null,
            is_active: true,
            created_at: timestamp,
            updated_at: timestamp,
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/schedules**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname.endsWith('/teachers')) {
      return route.fulfill({
        status: 200,
        json: [{ id: 'teacher-1', full_name: 'Guru Praktikum' }],
      })
    }
    if (request.method() === 'POST') {
      createAttempt += 1
      if (createAttempt === 1) {
        return route.fulfill({
          status: 409,
          json: {
            error: {
              code: 'schedule_conflict',
              message:
                'Jadwal bertabrakan untuk kelas, laboratorium, atau guru pada waktu yang sama.',
            },
          },
        })
      }
      await holdSave
      const body = request.postDataJSON() as Record<string, unknown>
      schedule = {
        ...body,
        id: 'schedule-1',
        class_name: 'Kelas X A',
        laboratory_name: 'Lab Biologi',
        teacher_name: 'Guru Praktikum',
        effective_through: null,
        is_active: true,
        created_at: timestamp,
        updated_at: timestamp,
      }
      return route.fulfill({ status: 201, json: schedule })
    }
    return route.fulfill({
      status: 200,
      json: {
        items: schedule ? [schedule] : [],
        pagination: { total: schedule ? 1 : 0, limit: 10, offset: 0 },
      },
    })
  })

  await loginAsAdmin(page)
  await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
  await page.getByTestId('schedules-link').press('Enter')
  await expect(page.getByRole('heading', { name: 'Jadwal praktikum' })).toBeVisible()
  await page.getByRole('button', { name: 'Tambah Jadwal' }).click()
  await page.getByLabel('Nama pertemuan').fill('Praktikum Biologi')
  await page.getByLabel('Pilih Kelas Praktikum').selectOption('class-1')
  await page.getByLabel('Pilihan Laboratorium').selectOption('lab-1')
  await page.getByLabel('Guru').selectOption('teacher-1')
  await page.getByLabel('Jam Mulai').fill('09:00')
  await page.getByLabel('Jam Selesai').fill('10:00')

  const save = page.getByRole('button', { name: 'Simpan jadwal' })
  const start = page.getByLabel('Jam Mulai')
  await start.fill('')
  await save.press('Enter')
  await expect(start).toBeFocused({ timeout: 1000 })
  expect(createAttempt).toBe(0)
  await expect(page.getByLabel('Nama pertemuan')).toHaveValue('Praktikum Biologi')
  const finish = page.getByLabel('Jam Selesai')
  await start.fill('09:00')
  await finish.fill('')
  await save.press('Enter')
  await expect(finish).toBeFocused({ timeout: 1000 })
  expect(createAttempt).toBe(0)
  await finish.fill('10:00')
  await save.press('Enter')
  await expect(page.getByRole('alert')).toContainText('Jadwal bertabrakan')
  await page.getByLabel('Jam Mulai').fill('10:00')
  await page.getByLabel('Jam Selesai').fill('11:00')
  try {
    await save.press('Enter')
    await expect.poll(() => createAttempt).toBe(2)
    await expect(page.getByRole('button', { name: 'Menyimpan…' })).toBeDisabled()
    await page
      .locator('#schedule-editor-form')
      .evaluate((form: HTMLFormElement) => form.requestSubmit())
    expect(createAttempt).toBe(2)
  } finally {
    releaseSave()
  }

  await expect(page.getByRole('heading', { name: 'Praktikum Biologi' })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(createAttempt).toBe(2)
})

test('failed schedule search hides stale actions and retries with the keyboard', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const schedule = {
    id: 'fixture-original',
    subject: 'Praktikum lama',
    class_id: 'class-fixture',
    class_name: 'Kelas QA',
    laboratory_id: 'lab-fixture',
    laboratory_name: 'Laboratorium QA',
    teacher_user_id: 'teacher-fixture',
    teacher_name: 'Guru QA',
    weekday: 0,
    start_time: '13:00:00',
    end_time: '14:00:00',
    timezone_name: 'Asia/Jakarta',
    effective_from: '2026-07-01',
    effective_through: null,
    is_active: true,
  }
  const emptyPage = { items: [], pagination: { total: 0, limit: 10, offset: 0 } }
  const submittedSearches: string[] = []
  const scheduleWrites: string[] = []
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: emptyPage }))
  await page.route('**/api/v1/schedules**', (route) => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/teachers')) return route.fulfill({ json: [] })
    if (route.request().method() !== 'GET') scheduleWrites.push(route.request().method())
    const query = url.searchParams.get('search')
    if (query !== null) {
      submittedSearches.push(url.searchParams.toString())
      if (submittedSearches.length === 1) {
        return route.fulfill({
          status: 503,
          json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
        })
      }
    }
    return route.fulfill({
      json: {
        items: [
          query === null ? schedule : { ...schedule, id: 'fixture-kimia', subject: 'Kimia QA' },
        ],
        pagination: { total: 1, limit: 10, offset: 0 },
      },
    })
  })

  await loginAsAdmin(page)
  await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
  await page.getByTestId('schedules-link').press('Enter')
  await expect(page.getByRole('heading', { name: 'Praktikum lama' })).toBeVisible()
  const search = page.getByRole('searchbox', { name: 'Cari jadwal' })
  await search.fill('kimia')
  await search.press('Enter')
  await expect(page.getByRole('alert')).toContainText('Jadwal belum dapat dimuat')
  await expect(page.getByRole('heading', { name: 'Praktikum lama' })).toHaveCount(0)
  await expect(page.getByTestId('delete-schedule-fixture-original')).toHaveCount(0)
  await page.getByRole('button', { name: 'Muat ulang jadwal' }).press('Enter')
  await expect(page.getByRole('heading', { name: 'Kimia QA' })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(search).toHaveValue('kimia')
  expect(submittedSearches).toEqual([submittedSearches[0], submittedSearches[0]])
  expect(new URLSearchParams(submittedSearches[0]).get('search')).toBe('kimia')
  expect(scheduleWrites).toEqual([])
})

test('schedule retries an incomplete active catalog and exposes option 101 on a phone', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const empty = { items: [], pagination: { limit: 100, offset: 0, total: 0 } }
  const classOffsets: number[] = []
  const labOffsets: number[] = []
  let writes = 0
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await page.route('**/api/v1/schedules**', (route) => {
    if (route.request().method() !== 'GET') writes += 1
    if (new URL(route.request().url()).pathname.endsWith('/teachers')) {
      return route.fulfill({ json: [{ id: 'teacher-qa', full_name: 'Guru Sintetis' }] })
    }
    return route.fulfill({ json: empty })
  })

  const fixture = (kind: string, offset: number) => ({
    items: (offset ? [101] : Array.from({ length: 100 }, (_, index) => index + 1)).map((id) => ({
      id: `${kind}-${id}`,
      name: `${kind} ${id}`,
      code: `QA-${id}`,
    })),
    pagination: { total: 101, limit: 100, offset },
  })
  await page.route('**/api/v1/classes?**', (route) => {
    const query = new URL(route.request().url()).searchParams
    if (query.get('limit') !== '100' || query.get('is_active') !== 'true') {
      return route.fulfill({ json: empty })
    }
    const offset = Number(query.get('offset'))
    classOffsets.push(offset)
    if (offset === 100 && classOffsets.filter((value) => value === 100).length === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Halaman kedua belum tersedia' } },
      })
    }
    return route.fulfill({ json: fixture('class', offset) })
  })
  await page.route('**/api/v1/laboratories?**', (route) => {
    const query = new URL(route.request().url()).searchParams
    if (query.get('limit') !== '100' || query.get('is_active') !== 'true') {
      return route.fulfill({ json: empty })
    }
    const offset = Number(query.get('offset'))
    labOffsets.push(offset)
    return route.fulfill({ json: fixture('lab', offset) })
  })

  await loginAsAdmin(page)
  await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
  await page.getByTestId('schedules-link').press('Enter')
  const add = page.getByRole('button', { name: 'Tambah Jadwal' })
  await expect(page.getByRole('alert')).toContainText('Pilihan jadwal belum dapat dimuat')
  await expect(add).toBeDisabled()
  await page.getByRole('button', { name: 'Muat ulang pilihan' }).press('Enter')
  await expect(add).toBeEnabled()
  await add.press('Enter')
  const drawer = page.getByRole('dialog', { name: 'Tambah Jadwal Praktikum' })
  const kelas = drawer.getByLabel('Pilih Kelas Praktikum')
  const lab = drawer.getByLabel('Pilihan Laboratorium')
  await kelas.selectOption('class-101')
  await lab.selectOption('lab-101')
  await expect(kelas).toHaveValue('class-101')
  await expect(lab).toHaveValue('lab-101')
  expect(classOffsets).toEqual([0, 100, 0, 100])
  expect(labOffsets.slice(-2)).toEqual([0, 100])
  expect(writes).toBe(0)
})
