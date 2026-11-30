import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('operator recovers failed EWS reads with keyboard on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 720 })
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({ json: { items: [], pagination: { total: 0, limit: 20, offset: 0 } } }),
  )
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: { access_token: 'ews-retry-fixture', token_type: 'bearer', expires_in_seconds: 900 },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'lab-qa-account',
        email: 'laboran@example.test',
        full_name: 'Laboran Uji',
        roles: ['LABORANT'],
        permissions: ['ews_read', 'ews_follow_up'],
      },
    }),
  )
  let watchReads = 0
  let noteReads = 0
  let reportRowsReads = 0
  let writes = 0
  const temporaryError = { error: { code: 'fixture_unavailable', message: 'Gangguan sementara.' } }
  await page.route('**/api/v1/reports/attendance/at-risk?**', async (route) => {
    watchReads += 1
    if (watchReads === 1) return route.fulfill({ status: 503, json: temporaryError })
    return route.fulfill({
      json: {
        items: [
          {
            student_id: 'student-qa',
            student_number: 'NIS-TEST',
            full_name: 'Siswa Uji Sintetis',
            class_name: 'Kelas QA',
            absence_pct: 20,
            late_count: 3,
            absent_count: 2,
            total_sessions: 10,
          },
        ],
        pagination: { total: 1, limit: 20, offset: 0 },
        generated_at: '2026-11-15T18:00:00Z',
        effective_window_days: 30,
        effective_absence_pct_threshold: 20,
        effective_late_count_threshold: 3,
      },
    })
  })
  await page.route('**/api/v1/reports/attendance/records?**', async (route) => {
    reportRowsReads += 1
    await route.fulfill({ json: { items: [] } })
  })
  await page.route('**/api/v1/reports/attendance/at-risk/*/follow-ups', async (route) => {
    if (route.request().method() !== 'GET') {
      writes += 1
      return route.fulfill({ status: 422, json: temporaryError })
    }
    noteReads += 1
    if (noteReads === 1) return route.fulfill({ status: 503, json: temporaryError })
    return route.fulfill({
      json: [
        {
          id: 'note-qa',
          note: 'Catatan sintetis berhasil dimuat',
          status: 'open',
          author_name: 'Lab QA',
          created_at: '2026-11-01T12:45:00Z',
        },
      ],
    })
  })
  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('laboran@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/dashboard$/)
  await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
  await page.getByTestId('ews-link').press('Enter')
  await expect(page.getByRole('alert')).toContainText('Gangguan sementara')
  await page.getByTestId('reload-ews-watchlist').press('Enter')
  const detail = page.getByTestId('ews-row').getByRole('button', { name: 'Detail siswa' })
  await detail.press('Enter')
  const drawer = page.getByRole('dialog', { name: 'Detail peringatan dini' })
  await expect(drawer.getByRole('alert')).toContainText('Riwayat tindak lanjut belum dapat dimuat')
  await drawer.getByTestId('ews-note-input').fill('Draf tidak dikirim')
  await expect(drawer.getByTestId('ews-note-save')).toBeDisabled()
  await drawer.getByTestId('retry-ews-notes').press('Enter')
  await expect(drawer.getByTestId('ews-note')).toContainText('Catatan sintetis berhasil dimuat')
  await expect(drawer.getByTestId('ews-note-input')).toHaveValue('Draf tidak dikirim')
  await expect(drawer.getByTestId('ews-note-save')).toBeEnabled()
  await page.keyboard.press('Escape')
  await expect(detail).toBeFocused()
  await expect(drawer).toBeHidden()
  expect(watchReads).toBe(2)
  expect(noteReads).toBe(2)
  expect(reportRowsReads).toBe(0)
  expect(writes).toBe(0)
})
