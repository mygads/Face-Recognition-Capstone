import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

async function loginAsTeacher(
  page: Page,
  redirect = '/app/dashboard',
  extraPermissions: string[] = [],
): Promise<void> {
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'session-test-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      status: 200,
      json: {
        id: 'teacher-1',
        email: 'teacher@example.test',
        full_name: 'Guru Praktikum',
        roles: ['TEACHER'],
        permissions: [
          'roster_read',
          'laboratory_read',
          'schedule_read',
          'schedule_manage',
          'session_view',
          'session_operate',
          'attendance_manual',
          'attendance_read',
          'reports_read',
          ...extraPermissions,
        ],
      },
    }),
  )
  await page.goto(
    redirect === '/app/dashboard' ? '/auth/login' : '/auth/login?redirect=' + redirect,
  )
  await page.getByLabel('Email sekolah').fill('teacher@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL((url) => url.pathname === redirect)
}

test('teacher opens and manually closes a session with a roster snapshot', async ({ page }) => {
  const timestamp = '2026-10-01T10:00:00Z'
  const policy = {
    mode: 'manual',
    auto_open_minutes_before: 0,
    auto_open_minutes_after: 15,
    default_grace_period_minutes: 15,
    revision: 0,
    updated_at: null,
  }
  let session: Record<string, unknown> | null = null
  let submittedGrace: number | undefined
  // Fallback generik DULU agar tidak menutupi stub spesifik di bawah:
  // request yang belum di-stub tidak boleh jatuh ke API dev lokal (401 -> logout).
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/sessions**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname.endsWith('/policy')) {
      return route.fulfill({ status: 200, json: policy })
    }
    if (url.pathname.endsWith('/openable-schedules')) {
      return route.fulfill({
        status: 200,
        json: [
          {
            id: 'schedule-1',
            subject: 'Praktikum Biologi',
            class_name: 'Kelas X A',
            laboratory_name: 'Lab Biologi',
            teacher_name: 'Guru Praktikum',
            weekday: 3,
            start_time: '09:00:00',
            end_time: '11:00:00',
            timezone_name: 'Asia/Jakarta',
          },
        ],
      })
    }
    if (request.method() === 'POST' && url.pathname === '/api/v1/sessions') {
      const body = request.postDataJSON() as { grace_period_minutes: number }
      submittedGrace = body.grace_period_minutes
      session = {
        id: 'session-1',
        practicum_schedule_id: 'schedule-1',
        status: 'active',
        opened_automatically: false,
        opened_at: timestamp,
        closed_at: null,
        grace_period_minutes: body.grace_period_minutes,
        student_count: 2,
        subject: 'Praktikum Biologi',
        class_name: 'Kelas X A',
        laboratory_name: 'Lab Biologi',
        teacher_name: 'Guru Praktikum',
        weekday: 3,
        start_time: '09:00:00',
        end_time: '11:00:00',
        timezone_name: 'Asia/Jakarta',
        scheduled_end_at: '2026-10-01T04:00:00Z',
      }
      return route.fulfill({ status: 201, json: session })
    }
    if (request.method() === 'POST' && url.pathname.endsWith('/close')) {
      if (session) {
        session.status = 'closed'
        session.closed_at = timestamp
      }
      return route.fulfill({ status: 200, json: session })
    }
    if (request.method() === 'GET' && url.pathname.endsWith('/roster')) {
      return route.fulfill({ status: 200, json: [] })
    }
    if (request.method() === 'GET' && url.pathname.endsWith('/session-1')) {
      return route.fulfill({ status: 200, json: session })
    }
    return route.fulfill({
      status: 200,
      json: {
        items: session ? [session] : [],
        pagination: { total: session ? 1 : 0, limit: 50, offset: 0 },
      },
    })
  })

  await loginAsTeacher(page)
  await page.getByTestId('sessions-link').click()
  await expect(page.getByRole('heading', { name: 'Sesi presensi' })).toBeVisible()
  await page.setViewportSize({ width: 320, height: 900 })
  const readyTab = page.getByTestId('session-tab-ready')
  await expect(readyTab).toHaveAttribute('aria-selected', 'true')
  await readyTab.press('ArrowRight')
  await expect(page.getByTestId('session-tab-active')).toHaveAttribute('aria-selected', 'true')
  await page.getByTestId('session-tab-active').press('End')
  await expect(page.getByTestId('session-tab-history')).toHaveAttribute('aria-selected', 'true')
  await page.getByTestId('session-tab-history').press('Home')
  await expect(readyTab).toHaveAttribute('aria-selected', 'true')
  const openSession = page.getByTestId('open-session-schedule-1')
  await expect(openSession).toBeInViewport({ ratio: 1 })
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(320)
  await openSession.click()
  await expect(page.getByRole('dialog')).toContainText('toleransi 15 menit')
  await page.getByTestId('confirm-open-session').click()
  await expect(page.locator('p.st-alert--success')).toContainText('2 siswa dalam daftar peserta')
  expect(submittedGrace).toBe(15)
  // Sesi aktif tampil di kartu "Sedang Berlangsung", bukan di tabel riwayat.
  await expect(page.getByTestId('session-tab-active')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('close-session-session-1')).toBeVisible()

  await page.getByTestId('close-session-session-1').click()
  await page.getByTestId('confirm-close-session').click()
  await expect(page.locator('p.st-alert--success')).toContainText('telah ditutup')
  // Sesi yang ditutup pindah ke tabel "Riwayat Sesi Terakhir".
  await expect(page.getByTestId('session-tab-history')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('cell', { name: /Praktikum Biologi/ })).toBeVisible()
  await expect(page.getByRole('cell', { name: /toleransi 15 menit/ })).toBeVisible()
  await expect(page.getByRole('cell', { name: 'Ditutup' })).toBeVisible()

  // The populated history table must scroll inside its own region rather than
  // expanding the session grid beyond a tablet or a narrow handset.
  const historyTable = page.getByRole('region', { name: 'Riwayat sesi presensi' })
  for (const width of [768, 390]) {
    await page.setViewportSize({ width, height: 900 })
    const region = await historyTable.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      const history = element.closest('section')!.getBoundingClientRect()
      return {
        right: rect.right,
        sectionRight: history.right,
        localOverflow: element.scrollWidth - element.clientWidth,
      }
    })
    expect(region.right).toBeLessThanOrEqual(width)
    expect(region.sectionRight).toBeLessThanOrEqual(width)
    if (width === 390) expect(region.localOverflow).toBeGreaterThan(0)
  }
})

test('admin can configure the automatic opening window', async ({ page }) => {
  const timestamp = '2026-10-05T02:05:00Z'
  let policy: Record<string, unknown> = {
    mode: 'manual',
    auto_open_minutes_before: 0,
    auto_open_minutes_after: 15,
    default_grace_period_minutes: 15,
    revision: 0,
    updated_at: null,
  }
  let ewsPolicy: Record<string, unknown> = {
    window_days: 30,
    absence_pct_threshold: 20,
    late_count_threshold: 3,
  }

  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'automatic-session-admin-token',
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
        full_name: 'Admin Presensi',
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
          'session_view',
          'session_operate',
          'enrollment_manage',
          'attendance_manual',
          'attendance_read',
          'reports_read',
        ],
      },
    }),
  )
  await page.route('**/api/v1/sessions/policy', async (route) => {
    const request = route.request()
    if (request.method() === 'PUT') {
      policy = {
        ...(request.postDataJSON() as Record<string, unknown>),
        revision: Number(policy['revision']) + 1,
        updated_at: timestamp,
      }
    }
    return route.fulfill({ status: 200, json: policy })
  })
  await page.route('**/api/v1/reports/attendance/at-risk/policy', async (route) => {
    const request = route.request()
    if (request.method() === 'PUT') {
      ewsPolicy = { ...(request.postDataJSON() as Record<string, unknown>) }
    }
    return route.fulfill({ status: 200, json: ewsPolicy })
  })

  await page.goto('/auth/login?redirect=/app/attendance-policy')
  await page.getByLabel('Email sekolah').fill('admin@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/attendance-policy$/)
  await expect(page.getByRole('heading', { name: 'Kebijakan Presensi Laboratorium' })).toBeVisible()

  await page.getByTestId('policy-before').fill('10')
  await page.getByTestId('policy-after').fill('5')
  await page.getByTestId('policy-save').click()

  await expect(page.getByRole('status')).toContainText('Kebijakan tersimpan')
  expect(policy).toMatchObject({
    auto_open_minutes_before: 10,
    auto_open_minutes_after: 5,
  })
})

test('phone correction returns keyboard focus to the mandatory reason before saving', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const id = 'session-correction-fixture'
  const studentId = 'student-correction-fixture'
  const when = '2026-10-01T02:00:00Z'
  const closed = {
    id,
    practicum_schedule_id: 'schedule-fixture',
    status: 'closed',
    opened_at: when,
    closed_at: when,
    student_count: 1,
    subject: 'Praktikum Sintetis',
    class_name: 'Kelas QA',
    laboratory_name: 'Lab QA',
    teacher_name: 'Guru Praktikum',
    weekday: 3,
    start_time: '09:00:00',
    end_time: '11:00:00',
    timezone_name: 'Asia/Jakarta',
    grace_period_minutes: 15,
  }
  let recordStatus: string | null = null
  let failRead = false
  const writes: unknown[] = []
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } }),
  )
  await page.route(`**/api/v1/sessions/${id}`, (route) => route.fulfill({ json: closed }))
  await page.route(`**/api/v1/sessions/${id}/roster`, (route) =>
    failRead
      ? route.fulfill({ status: 503 })
      : route.fulfill({
          json: [
            {
              student_id: studentId,
              student_number: 'QA-01',
              full_name: 'Siswa Sintetis',
              record_status: recordStatus,
            },
          ],
        }),
  )
  await page.route(`**/api/v1/attendance/sessions/${id}/manual-marks`, (route) => {
    const body = route.request().postDataJSON()
    writes.push(body)
    recordStatus = body.status
    failRead = true
    return route.fulfill({ json: { record: {} } })
  })

  await loginAsTeacher(page, '/app/sessions/' + id, ['attendance_correct_closed'])
  await page.getByTestId('roster-search').fill('QA-01')
  await page.getByTestId('edit-attendance-' + studentId).press('Enter')
  const drawer = page.getByTestId('attendance-edit-drawer')
  const note = drawer.getByRole('textbox', { name: 'Alasan koreksi' })
  const submit = drawer.getByTestId('submit-attendance-edit')
  await expect(note).toHaveAttribute('required', '')
  await expect(note).toHaveAttribute('placeholder', 'Tuliskan alasan koreksi sesi tertutup')
  await drawer.getByRole('combobox', { name: 'Status kehadiran' }).selectOption('present')
  await note.fill('   ')
  await submit.press('Enter')
  await expect(note).toBeFocused()
  await expect(note).toHaveAttribute('aria-invalid', 'true')
  await expect(note).toHaveAccessibleDescription(/alasan wajib diisi/)
  expect(writes).toEqual([])

  await note.fill('  Koreksi catatan sintetis  ')
  await expect(note).not.toHaveAttribute('aria-invalid', 'true')
  await submit.press('Enter')
  await expect(drawer).toHaveCount(0)
  await expect(
    page.getByRole('status').filter({ hasText: /ditandai manual|diperbarui langsung/ }),
  ).toBeVisible()
  await expect(page.getByTestId('edit-attendance-' + studentId)).toHaveCount(0)
  const retry = page.getByTestId('retry-roster')
  await expect(retry).toBeVisible()
  failRead = false
  await retry.press('Enter')
  await expect(page.getByTestId('roster-search')).toHaveValue('QA-01')
  await expect(page.getByTestId('edit-attendance-' + studentId)).toBeVisible()
  expect(writes).toEqual([
    { student_id: studentId, status: 'present', note: 'Koreksi catatan sintetis' },
  ])
})

test('phone navigation discards a delayed opening policy and offers only the fresh one', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const id = 'session-qa-history'
  const when = '2026-10-01T02:00:00Z'
  const nextSchedule = {
    id: 'schedule-qa-next',
    subject: 'Praktikum berikutnya',
    class_name: 'Kelas QA',
    laboratory_name: 'Lab QA',
    teacher_name: 'Guru Praktikum',
    weekday: 3,
    start_time: '09:00:00',
    end_time: '11:00:00',
    timezone_name: 'Asia/Jakarta',
  }
  const previous = {
    ...nextSchedule,
    id,
    practicum_schedule_id: 'schedule-qa-history',
    subject: 'Praktikum sebelumnya',
    status: 'closed',
    opened_at: when,
    closed_at: when,
    student_count: 0,
    grace_period_minutes: 15,
  }
  let releaseOld!: () => void
  const oldRead = new Promise<void>((resolve) => (releaseOld = resolve))
  let oldCallbackFinished = false
  let reads = 0
  let writes = 0
  const empty = { items: [], pagination: { total: 0, limit: 50, offset: 0 } }
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await page.route('**/api/v1/sessions**', (route) => {
    const path = new URL(route.request().url()).pathname
    if (route.request().method() !== 'GET') writes += 1
    if (path.endsWith('/openable-schedules')) return route.fulfill({ json: [nextSchedule] })
    if (path.endsWith('/' + id)) return route.fulfill({ json: previous })
    if (path.endsWith('/roster')) return route.fulfill({ json: [] })
    return route.fulfill({
      json: { items: [previous], pagination: { ...empty.pagination, total: 1 } },
    })
  })
  await page.route('**/api/v1/sessions/policy', async (route) => {
    expect(route.request().method()).toBe('GET')
    reads += 1
    if (reads > 1) return route.fulfill({ json: { default_grace_period_minutes: 7 } })
    await oldRead
    await route.fulfill({ json: { default_grace_period_minutes: 24 } }).catch(() => undefined)
    oldCallbackFinished = true
  })
  try {
    await loginAsTeacher(page)
    await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
    await page.getByTestId('sessions-link').press('Enter')
    const opener = page.getByTestId('open-session-' + nextSchedule.id)
    await expect(opener).toBeEnabled()
    await opener.press('Enter')
    await expect.poll(() => reads).toBe(1)
    await page.getByTestId('session-tab-history').click()
    await page.getByTestId('show-status-' + id).press('Enter')
    await expect(page).toHaveURL(/\/app\/sessions\/session-qa-history$/)
    releaseOld()
    await expect.poll(() => oldCallbackFinished).toBe(true)
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    )
    await expect(page.getByTestId('confirm-open-session')).toHaveCount(0)
    expect(writes).toBe(0)

    await page.getByRole('button', { name: '← Kembali ke daftar sesi' }).press('Enter')
    await expect(page).toHaveURL(/\/app\/sessions$/)
    await page.getByTestId('session-tab-ready').click()
    // Enter on a disabled control is a no-op during the post-navigation reload.
    await expect(opener).toBeEnabled()
    await opener.press('Enter')
    const confirm = page.getByRole('dialog', { name: 'Buka sesi presensi?' })
    await expect(confirm).toContainText('toleransi 7 menit')
    await expect(confirm).not.toContainText('toleransi 24 menit')
    expect(reads).toBe(2)
    expect(writes).toBe(0)
  } finally {
    releaseOld()
  }
})

test('manual validation rejection retains keyboard focus', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const id = 'session-correction-fixture'
  const studentId = 'student-correction-fixture'
  const when = '2026-10-01T02:00:00Z'
  const closed = {
    id,
    practicum_schedule_id: 'schedule-fixture',
    status: 'closed',
    opened_at: when,
    closed_at: when,
    student_count: 1,
    subject: 'Praktikum Sintetis',
    class_name: 'Kelas QA',
    laboratory_name: 'Lab QA',
    teacher_name: 'Guru Praktikum',
    weekday: 3,
    start_time: '09:00:00',
    end_time: '11:00:00',
    timezone_name: 'Asia/Jakarta',
    grace_period_minutes: 15,
  }

  let writes = 0
  let release!: () => void
  const pending = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } }),
  )
  await page.route(`**/api/v1/sessions/${id}`, (route) => route.fulfill({ json: closed }))
  await page.route(`**/api/v1/sessions/${id}/roster`, (route) =>
    route.fulfill({
      json: [
        {
          student_id: studentId,
          student_number: 'QA-01',
          full_name: 'Siswa Sintetis',
          record_status: null,
        },
      ],
    }),
  )
  await page.route(`**/api/v1/attendance/sessions/${id}/manual-marks`, async (route) => {
    ++writes
    if (writes === 1) {
      await pending
      return route.fulfill({
        status: 422,
        json: { error: { code: 'validation_error', message: 'Koreksi fixture ditolak' } },
      })
    }
    if (writes === 2) {
      return route.fulfill({
        status: 422,
        json: { error: { code: 'reason_required', message: 'Alasan koreksi diperlukan' } },
      })
    }
    return route.fulfill({ json: { record: {} } })
  })
  await loginAsTeacher(page, '/app/sessions/' + id, ['attendance_correct_closed'])
  await page.getByTestId('edit-attendance-' + studentId).press('Enter')
  const drawer = page.getByTestId('attendance-edit-drawer')
  const note = drawer.getByRole('textbox', { name: 'Alasan koreksi' })
  await note.fill('Catatan sintetis yang valid')
  const submit = drawer.getByTestId('submit-attendance-edit')
  await submit.press('Enter')
  await expect.poll(() => writes).toBe(1)
  await expect(submit).toBeFocused()
  await expect(submit).toHaveAttribute('aria-disabled', 'true')
  await expect(submit).toHaveAttribute('aria-busy', 'true')
  await page.keyboard.press('Enter')
  await drawer.locator('form').evaluate((form: HTMLFormElement) => form.requestSubmit())
  expect(writes).toBe(1)
  release()
  await expect(drawer.getByRole('alert')).toContainText('Koreksi fixture ditolak')
  await expect(note).toHaveValue('Catatan sintetis yang valid')
  await expect(submit).toBeFocused()
  await expect(submit).not.toHaveAttribute('aria-disabled')
  expect(writes).toBe(1)

  await page.keyboard.press('Enter')
  await expect(drawer.getByRole('alert')).toContainText('Alasan wajib diisi')
  await expect(note).toBeFocused()
  await expect(note).toHaveAttribute('aria-invalid', 'true')
  expect(writes).toBe(2)

  await page.keyboard.type(' tambahan')
  await expect(note).not.toHaveAttribute('aria-invalid', 'true')
  await page.keyboard.press('Tab')
  await page.keyboard.press('Tab')
  await expect(submit).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(drawer).toHaveCount(0)
  expect(writes).toBe(3)
})

for (const canCorrect of [true, false]) {
  test(`phone roster labels notes and hints based on correction access (${canCorrect})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const id = 'session-roster-columns-fixture'
    const studentId = 'student-roster-columns-fixture'
    const when = '2026-10-01T02:00:00Z'
    await page.route('**/api/v1/**', (route) =>
      route.fulfill({ json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } } }),
    )
    await page.route(`**/api/v1/sessions/${id}`, (route) =>
      route.fulfill({
        json: {
          id,
          practicum_schedule_id: 'schedule-fixture',
          status: 'closed',
          opened_at: when,
          closed_at: when,
          student_count: 1,
          subject: 'Praktikum Sintetis',
          class_name: 'Kelas QA',
          laboratory_name: 'Lab QA',
          teacher_name: 'Guru Praktikum',
          weekday: 3,
          start_time: '09:00:00',
          end_time: '11:00:00',
          timezone_name: 'Asia/Jakarta',
          grace_period_minutes: 15,
        },
      }),
    )
    await page.route(`**/api/v1/sessions/${id}/roster`, (route) =>
      route.fulfill({
        json: [
          {
            student_id: studentId,
            student_number: 'QA-01',
            full_name: 'Siswa Sintetis',
            record_status: 'present',
            record_note: 'Koreksi catatan sintetis',
          },
        ],
      }),
    )

    await loginAsTeacher(
      page,
      '/app/sessions/' + id,
      canCorrect ? ['attendance_correct_closed'] : [],
    )
    const region = page.getByRole('region', { name: 'Daftar presensi sesi' })
    const table = region.getByTestId('roster-table')
    const headers = table.getByRole('columnheader')
    const noteIndex = (await headers.allTextContents()).indexOf('Catatan')
    expect(noteIndex).toBeGreaterThanOrEqual(0)
    await expect(table.getByRole('columnheader', { name: 'Verifikasi' })).toHaveCount(0)
    await expect(table.getByTestId('roster-row').getByRole('cell').nth(noteIndex)).toHaveText(
      'Koreksi catatan sintetis',
    )
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(390)
    const hint = region.getByText(/Geser tabel ke samping/)
    await expect(hint).toBeVisible()
    const edit = table.getByTestId('edit-attendance-' + studentId)
    if (canCorrect) {
      await expect(hint).toContainText('aksi')
      await expect(table.getByRole('columnheader', { name: 'Aksi' })).toHaveCount(1)
      await edit.scrollIntoViewIfNeeded()
      await expect(edit).toBeInViewport({ ratio: 1 })
    } else {
      await expect(hint).not.toContainText('aksi')
      await expect(table.getByRole('columnheader', { name: 'Aksi' })).toHaveCount(0)
      await expect(edit).toHaveCount(0)
    }
  })
}
