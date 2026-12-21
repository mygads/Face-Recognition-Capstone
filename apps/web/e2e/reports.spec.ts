import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

const sessionId = '6f512941-780f-4650-a720-6d0bdd5635bf'
const studentId = '0d32e04f-676e-4a84-a781-78ebd7c373a6'

async function signInAsTeacher(page: Page): Promise<void> {
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', async (route) => {
    await route.fulfill({
      status: 200,
      json: { access_token: 'e2e-report-token', token_type: 'bearer', expires_in_seconds: 900 },
    })
  })
  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      json: {
        id: 'a5268097-f1f8-4557-9680-cc5337882249',
        email: 'teacher@example.test',
        full_name: 'Test Teacher',
        roles: ['TEACHER'],
        permissions: [
          'roster_read',
          'laboratory_read',
          'schedule_read',
          'schedule_manage',
          'session_operate',
          'attendance_read',
          'attendance_correct',
          'reports_read',
          'reports_export',
        ],
      },
    })
  })
  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('teacher@example.test')
  await page.getByLabel('Kata sandi').fill('e2e-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/dashboard$/)
}

test.use({ timezoneId: 'UTC' })

test('teacher can filter attendance and download a CSV report', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-11-29T17:05:00Z'))
  // Fallback generik DULU agar request yang belum di-stub tidak jatuh ke API dev lokal (401 -> logout).
  await page.route('**/api/v1/**', async (route) => {
    await route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    })
  })
  const row = {
    attendance_record_id: '281718b7-d74f-4fd4-9a55-110f0a4ed1c2',
    session_id: sessionId,
    student_id: studentId,
    student_number: 'S-001',
    student_name: 'Synthetic Student',
    class_id: '46aa4453-6e80-4b14-9b6a-82c1daeeded1',
    class_code: 'X-A',
    class_name: 'Kelas X-A',
    laboratory_id: 'c9c1822e-5be0-4a9a-9de9-f8944cf9b949',
    laboratory_code: 'LAB-A',
    laboratory_name: 'Lab A',
    subject: 'Kimia',
    teacher_name: 'Test Teacher',
    status: 'present',
    source: 'manual',
    session_opened_at: '2026-09-15T02:00:00Z',
    occurred_at: '2026-09-15T02:05:00Z',
    recorded_at: '2026-09-15T02:10:00Z',
  }
  await page.route('**/api/v1/schedules*', async (route) => {
    await route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: '2e63da03-bcbc-47ec-8f2a-55a39440cf96',
            class_id: row.class_id,
            laboratory_id: row.laboratory_id,
            teacher_user_id: 'a5268097-f1f8-4557-9680-cc5337882249',
            subject: 'Kimia',
            weekday: 1,
            start_time: '09:00:00',
            end_time: '10:00:00',
            timezone_name: 'Asia/Jakarta',
            effective_from: '2026-01-01',
            effective_through: null,
            is_active: true,
            class_name: 'Kelas X-A',
            laboratory_name: 'Lab A',
            teacher_name: 'Test Teacher',
            created_at: row.session_opened_at,
            updated_at: row.session_opened_at,
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    })
  })
  await page.route('**/api/v1/sessions*', async (route) => {
    await route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: sessionId,
            practicum_schedule_id: '3db9a1ba-fbd7-4554-8d56-378ef9fe1cb2',
            status: 'active',
            opened_at: row.session_opened_at,
            closed_at: '2026-09-15T03:00:00Z',
            grace_period_minutes: 15,
            student_count: 1,
            subject: 'Kimia',
            class_name: 'Kelas X-A',
            laboratory_name: 'Lab A',
            teacher_name: 'Test Teacher',
            weekday: 1,
            start_time: '09:00:00',
            end_time: '10:00:00',
            timezone_name: 'Asia/Jakarta',
            scheduled_end_at: '2026-09-15T03:00:00Z',
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    })
  })
  await page.route('**/api/v1/sessions/*/dashboard', async (route) => {
    await route.fulfill({
      status: 200,
      json: {
        session_id: sessionId,
        session_status: 'active',
        generated_at: '2026-09-15T02:20:00Z',
        summary: { total_roster: 1, present: 1, late: 0, excused: 0, absent: 0, not_present: 0 },
        devices: [],
        recent_activity: [],
      },
    })
  })
  await page.route('**/api/v1/devices*', async (route) => {
    await route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    })
  })
  await page.route('**/api/v1/reports/attendance?*', async (route) => {
    await route.fulfill({
      status: 200,
      json: {
        starts_on: '2026-09-01',
        ends_on: '2026-09-30',
        total_rows: 1,
        present_count: 1,
        late_count: 0,
        absent_count: 0,
        excused_count: 0,
        not_recorded_count: 0,
        generated_at: '2026-09-30T10:00:00Z',
      },
    })
  })
  await page.route('**/api/v1/reports/attendance/records?*', async (route) => {
    const requested = new URL(route.request().url())
    expect(requested.searchParams.get('starts_on')).toBe('2026-11-24')
    expect(requested.searchParams.get('ends_on')).toBe('2026-11-30')
    expect(requested.searchParams.get('timezone_name')).toBe('Asia/Jakarta')
    if (requested.searchParams.has('student_number')) {
      expect(requested.searchParams.get('student_number')).toBe('S-001')
    }
    await route.fulfill({
      status: 200,
      json: { items: [row], pagination: { total: 1, limit: 20, offset: 0 } },
    })
  })
  await page.route('**/api/v1/reports/attendance/export?*', async (route) => {
    const requested = new URL(route.request().url())
    expect(requested.searchParams.get('format')).toBe('csv')
    expect(requested.searchParams.get('csv_delimiter')).toBe(';')
    await route.fulfill({
      status: 200,
      body: '\ufeffNIS/NISN;Nama siswa;Kelas;Sesi dibuka (WIB);Status;Sumber presensi\r\nS-001;Synthetic Student;X A;15/09/2026 09:00:00;Hadir;Pengenalan wajah\r\n',
      headers: {
        'content-type': 'text/csv; charset=utf-8',
        'content-disposition':
          "attachment; filename*=UTF-8''rekap-presensi-2026-09-01-sampai-2026-09-30.csv",
      },
    })
  })

  await signInAsTeacher(page)
  await page.getByTestId('reports-link').click()
  await expect(page).toHaveURL(/\/app\/reports$/)
  await expect(page.getByRole('heading', { name: 'Laporan kehadiran' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Cetak Slip' })).toHaveCount(0)
  await page.getByLabel('Siswa · NIS/NISN').fill('S-001')
  await page.getByRole('button', { name: 'Terapkan filter' }).click()
  await expect(page.getByText('Synthetic Student', { exact: true })).toBeVisible()
  const studentRow = page.getByRole('row', { name: /Synthetic Student/ })
  await expect(studentRow.getByText('Hadir', { exact: true })).toBeVisible()
  await expect(studentRow.locator('[data-label="Waktu datang"]')).toContainText('09.05')
  await expect(studentRow.locator('[data-label="Waktu tercatat"]')).toContainText('09.10')

  const downloadPromise = page.waitForEvent('download')
  await expect(page.getByRole('button', { name: 'Unduh Excel' })).toBeEnabled()
  await page.getByRole('button', { name: 'Unduh CSV' }).click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toBe('rekap-presensi-2026-09-01-sampai-2026-09-30.csv')
  const stream = await download.createReadStream()
  expect(stream).not.toBeNull()
  let downloadedText = ''
  for await (const chunk of stream!) downloadedText += chunk.toString()
  expect(downloadedText).toContain('Synthetic Student')
})

for (const width of [320, 390, 480]) {
  test(`report column controls fit and close with Escape on a ${width}px screen`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 720 })
    await page.route('**/api/v1/**', (route) =>
      route.fulfill({ json: { items: [], pagination: { total: 0, limit: 20, offset: 0 } } }),
    )
    await page.route('**/api/v1/reports/attendance?*', (route) =>
      route.fulfill({
        json: {
          starts_on: '2026-11-24',
          ends_on: '2026-11-30',
          total_rows: 0,
          present_count: 0,
          late_count: 0,
          absent_count: 0,
          excused_count: 0,
          not_recorded_count: 0,
          generated_at: '2026-11-30T10:00:00Z',
        },
      }),
    )
    await signInAsTeacher(page)
    await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).click()
    await page.getByTestId('reports-link').click()
    await expect(page.getByRole('heading', { name: 'Laporan kehadiran' })).toBeVisible()
    const toggle = page.locator('.st-coltoggle > summary')
    await toggle.focus()
    await toggle.press('Enter')
    const panel = page.getByRole('group', { name: 'Visibilitas kolom' })
    await expect(panel).toBeVisible()
    const metrics = await panel.evaluate((element) => {
      const box = element.getBoundingClientRect()
      const tableRegion = element
        .closest('section')!
        .querySelector('[role="region"]')!
        .getBoundingClientRect()
      return {
        left: box.left,
        right: box.right,
        panelBottom: box.bottom,
        tableTop: tableRegion.top,
        viewport: document.documentElement.clientWidth,
        document: document.documentElement.scrollWidth,
      }
    })
    const checkbox = panel.getByRole('checkbox', { name: 'Waktu sesi' })
    await checkbox.focus()
    await checkbox.press('Space')
    await expect(page.getByRole('columnheader', { name: 'Waktu sesi' })).toHaveCount(0)
    await checkbox.press('Escape')
    await expect(toggle).toBeFocused()
    await expect(panel).toBeHidden()
    expect(metrics.left).toBeGreaterThanOrEqual(0)
    expect(metrics.right).toBeLessThanOrEqual(metrics.viewport)
    expect(metrics.document).toBe(metrics.viewport)
    expect(metrics.panelBottom).toBeLessThanOrEqual(metrics.tableTop)
  })
}

test('phone report exports only the current verified filter after a failed refresh', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const empty = { items: [], pagination: { total: 0, limit: 20, offset: 0 } }
  let filterReads = 0
  let summaryReads = 0
  let release!: () => void
  const heldRead = new Promise<void>((resolve) => (release = resolve))
  const exports: string[] = []
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await page.route('**/api/v1/reports/attendance?*', (route) => {
    if (new URL(route.request().url()).searchParams.get('student_number') === 'QA-RECORD') {
      summaryReads += 1
    }
    return route.fulfill({
      json: {
        total_rows: 0,
        present_count: 0,
        late_count: 0,
        absent_count: 0,
        excused_count: 0,
        not_recorded_count: 0,
      },
    })
  })
  await page.route('**/api/v1/reports/attendance/records?*', async (route) => {
    if (new URL(route.request().url()).searchParams.get('student_number') === 'QA-RECORD') {
      filterReads += 1
      if (filterReads === 1) {
        await heldRead
        return route.fulfill({
          status: 503,
          json: { error: { code: 'fixture_unavailable', message: 'Rekap sementara gagal dimuat' } },
        })
      }
    }
    return route.fulfill({ json: empty })
  })
  await page.route('**/api/v1/reports/attendance/export?*', (route) => {
    const query = new URL(route.request().url()).searchParams
    exports.push(query.get('student_number') ?? '')
    expect(query.get('format')).toBe('csv')
    expect(query.get('offset')).toBe('0')
    return route.fulfill({
      body: 'NIS,Nama\r\nQA-RECORD,Siswa Sintetis\r\n',
      headers: {
        'content-type': 'text/csv; charset=utf-8',
        'content-disposition': "attachment; filename*=UTF-8''report-fixture.csv",
      },
    })
  })

  try {
    await signInAsTeacher(page)
    await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
    await page.getByTestId('reports-link').press('Enter')
    const csv = page.getByTestId('export-csv')
    const xlsx = page.getByTestId('export-xlsx')
    await expect(csv).toBeEnabled()
    await page.getByLabel('Siswa · NIS/NISN').fill('QA-RECORD')
    await expect(csv).toBeDisabled()
    await expect(page.locator('#reports-export-scope')).toContainText('Terapkan perubahan filter')
    const apply = page.locator('form[aria-label="Filter laporan"] button[type="submit"]')
    await apply.press('Enter')
    await expect.poll(() => filterReads).toBe(1)
    await expect(apply).toBeFocused()
    await expect(apply).toHaveAttribute('aria-busy', 'true')
    await expect(apply).toHaveAttribute('aria-disabled', 'true')
    await expect(apply).toHaveCSS('opacity', '0.55')
    await page.keyboard.press('Enter')
    await page.locator('form[aria-label="Filter laporan"]').evaluate((element) => {
      ;(element as HTMLFormElement).requestSubmit()
    })
    await expect(csv).toBeDisabled()
    await expect(xlsx).toBeDisabled()
    await csv.evaluate((element) => (element as HTMLButtonElement).click())
    await xlsx.evaluate((element) => (element as HTMLButtonElement).click())
    expect(exports).toEqual([])
    release()
    await expect(page.getByRole('alert')).toContainText('Rekap sementara gagal dimuat')
    await expect(apply).toBeFocused({ timeout: 1000 })
    await expect(csv).toBeDisabled()

    await page.keyboard.press('Enter')
    await expect(csv).toBeEnabled()
    expect(filterReads).toBe(2)
    expect(summaryReads).toBe(2)
    await page.getByRole('searchbox', { name: 'Cari NIS atau nama siswa' }).fill('Cari lokal saja')
    await expect(csv).toBeEnabled()
    const download = page.waitForEvent('download')
    await csv.press('Enter')
    expect((await download).suggestedFilename()).toBe('report-fixture.csv')
    expect(exports).toEqual(['QA-RECORD'])
  } finally {
    release()
  }
})
