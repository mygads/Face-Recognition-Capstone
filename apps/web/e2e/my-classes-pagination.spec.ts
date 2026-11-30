import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('phone teacher can recover page two and open assignment 51 with the keyboard', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const classes = Array.from({ length: 51 }, (_, index) => ({
    id: `class-${index + 1}`,
    code: `XI QA ${index + 1}`,
    name: `Kelas Sintetis ${index + 1}`,
    grade: 11,
    academic_year: '2026-2027',
    is_active: true,
  }))
  const empty = { items: [], pagination: { total: 0, limit: 50, offset: 0 } }
  const attempts: [string, number][] = []
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: {
        access_token: 'synthetic-teacher-pagination',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'teacher-pagination',
        email: 'teacher@example.test',
        full_name: 'Guru Sintetis',
        roles: ['TEACHER'],
        permissions: ['roster_read'],
      },
    }),
  )
  await page.route('**/api/v1/my-classes?**', (route) => {
    const request = route.request()
    const query = new URL(request.url()).searchParams
    const offset = Number(query.get('offset') ?? 0)
    const limit = Number(query.get('limit') ?? 50)
    // Topbar separately reads five classes for its summary.
    if (limit === 50) attempts.push([request.method(), offset])
    if (
      limit === 50 &&
      offset === 50 &&
      attempts.filter(([, start]) => start === 50).length === 1
    ) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Gangguan sementara' } },
      })
    }
    return route.fulfill({
      json: {
        items: classes.slice(offset, offset + limit),
        pagination: { total: classes.length, limit, offset },
      },
    })
  })
  await page.route('**/api/v1/my-classes/class-*', (route) => {
    const id = new URL(route.request().url()).pathname.split('/').at(-1)
    const cls = classes.find((item) => item.id === id)
    if (!cls) return route.fulfill({ status: 404 })
    return route.fulfill({
      json: {
        ...cls,
        students:
          id === 'class-51'
            ? [
                {
                  id: 'student-51',
                  student_number: 'QA-051',
                  full_name: 'Siswa Sintetis 51',
                  is_active: true,
                },
              ]
            : [],
      },
    })
  })

  await page.goto('/auth/login?redirect=/app/my-classes')
  await page.getByLabel('Email sekolah').fill('teacher@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  const pageOneCard = page.getByRole('heading', { name: 'XI QA 1', exact: true })
  await expect(pageOneCard).toBeVisible()
  const pager = page.getByRole('navigation', { name: 'Navigasi halaman kelas' })
  const next = pager.getByRole('button', { name: 'Berikutnya' })
  await expect(next).toBeEnabled()
  await next.press('Enter')
  await expect(page.getByRole('alert')).toContainText('Gangguan sementara')
  await expect(pageOneCard).toHaveCount(0)
  await expect(page.getByText('Belum ada kelas yang ditugaskan')).toHaveCount(0)
  await page.getByRole('button', { name: 'Muat ulang kelas' }).press('Enter')
  await expect(pager.getByRole('status')).toContainText('51–51 dari 51 kelas')
  await expect(next).toBeDisabled()
  await expect(pageOneCard).toHaveCount(0)
  await page.getByRole('button', { name: /Buka Daftar Siswa/ }).press('Enter')
  await expect(page).toHaveURL(/\/app\/my-classes\/class-51$/)
  await expect(page.getByRole('heading', { name: 'Daftar Siswa · XI QA 51' })).toBeVisible()
  await expect(page.getByRole('table', { name: 'Daftar siswa di kelas' })).toContainText(
    'Siswa Sintetis 51',
  )
  expect(attempts).toEqual([
    ['GET', 0],
    ['GET', 50],
    ['GET', 50],
  ])
})
