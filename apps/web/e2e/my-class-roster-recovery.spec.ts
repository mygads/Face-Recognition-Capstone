import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('teacher opens and retries a deep-linked roster while the class summary is stalled', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const classId = 'class-fixture'
  const roster = {
    id: classId,
    code: 'XI QA',
    name: 'Kelas QA',
    grade: 11,
    academic_year: '2026-2027',
    is_active: true,
    students: [
      {
        id: 'student-qa',
        student_number: 'QA-001',
        full_name: 'Siswa Sintetis',
        is_active: true,
      },
    ],
  }
  const emptyPage = { items: [], pagination: { total: 0, limit: 50, offset: 0 } }
  let completeList!: () => void
  const listHold = new Promise<void>((resolve) => (completeList = resolve))
  const rosterReads: string[] = []
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: emptyPage }))
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: {
        access_token: 'synthetic-teacher-test',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'teacher-fixture',
        email: 'teacher@example.test',
        full_name: 'Synthetic Teacher',
        roles: ['TEACHER'],
        permissions: ['roster_read'],
      },
    }),
  )
  await page.route('**/api/v1/my-classes?**', async (route) => {
    await listHold
    await route.fulfill({ json: emptyPage }).catch(() => undefined)
  })
  await page.route('**/api/v1/my-classes/class-fixture', (route) => {
    rosterReads.push(route.request().method())
    if (rosterReads.length === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
      })
    }
    return route.fulfill({ json: roster })
  })

  try {
    await page.goto('/auth/login?redirect=/app/my-classes/class-fixture')
    await page.getByLabel('Email sekolah').fill('teacher@example.test')
    await page.getByLabel('Kata sandi').fill('synthetic-password')
    await page.getByRole('button', { name: 'Masuk' }).click()
    await expect(page.getByRole('alert')).toContainText('Daftar siswa belum dapat dimuat')
    await expect(page.getByText('Belum ada siswa terdaftar')).toHaveCount(0)
    await page.getByRole('button', { name: 'Muat ulang daftar siswa' }).press('Enter')
    await expect(page.getByRole('heading', { name: 'Daftar Siswa · XI QA' })).toBeVisible()
    await expect(page.getByRole('table', { name: 'Daftar siswa di kelas' })).toContainText(
      'Siswa Sintetis',
    )
    await expect(page.getByRole('alert')).toHaveCount(0)
    expect(rosterReads).toEqual(['GET', 'GET'])
  } finally {
    completeList()
  }
})
