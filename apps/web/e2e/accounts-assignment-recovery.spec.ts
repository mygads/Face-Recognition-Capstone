import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

test('staff assignment retry is GET-only and a delayed write cannot update another open drawer', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const account = (id: string, name: string) => ({
    id,
    full_name: name,
    email: `${id}@example.test`,
    roles: ['TEACHER'],
    is_active: true,
    opening_mode: 'manual',
    created_at: '2026-01-01T00:00:00Z',
  })
  const first = account('teacher-a-fixture', 'Guru A Sintetis')
  const second = account('teacher-b-fixture', 'Guru B Sintetis')
  const option = { id: 'class-qa', code: 'QA', name: 'Kelas pilihan', academic_year: '2026-2027' }
  const empty = { items: [], pagination: { total: 0, limit: 100, offset: 0 } }
  const readIds: string[] = []
  const writeIds: string[] = []
  let acknowledge!: () => void
  const writeHold = new Promise<void>((resolve) => (acknowledge = resolve))

  await page.route('**/api/v1/**', (route) => route.fulfill({ json: empty }))
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: {
        access_token: 'fixture-admin-assignment',
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'admin-fixture',
        full_name: 'Admin Sintetis',
        email: 'admin@example.test',
        roles: ['ADMIN'],
        permissions: [],
      },
    }),
  )
  await page.route('**/api/v1/accounts?**', (route) =>
    route.fulfill({
      json: { items: [first, second], pagination: { total: 2, offset: 0, limit: 20 } },
    }),
  )
  await page.route(`**/api/v1/accounts/${first.id}`, (route) => route.fulfill({ json: first }))
  await page.route(`**/api/v1/accounts/${second.id}`, (route) => route.fulfill({ json: second }))
  await page.route('**/api/v1/accounts/*/permission-grants', (route) =>
    route.fulfill({
      json: { base_permissions: ['roster_read'], extra_permissions: [], grantable: [] },
    }),
  )
  await page.route('**/api/v1/classes?**', (route) =>
    route.fulfill({
      json: { items: [option], pagination: { limit: 100, offset: 0, total: 1 } },
    }),
  )
  await page.route('**/api/v1/accounts/*/teacher-assignments', async (route) => {
    const req = route.request()
    const id = new URL(req.url()).pathname.split('/').at(-2) ?? ''
    if (req.method() === 'POST') {
      writeIds.push(id)
      expect(req.postDataJSON()).toMatchObject({ class_id: option.id })
      await writeHold
      return route.fulfill({ status: 201, json: { class_id: option.id } })
    }
    readIds.push(id)
    if (id === first.id && readIds.length === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Sementara tidak tersedia' } },
      })
    }
    return route.fulfill({
      json: {
        items:
          id === first.id
            ? []
            : [
                {
                  class_id: 'class-b',
                  code: 'QB',
                  name: 'Kelas untuk B',
                  starts_on: null,
                  ends_on: null,
                  is_substitute: false,
                },
              ],
      },
    })
  })

  try {
    await page.goto('/auth/login?redirect=/app/accounts')
    await page.getByLabel('Email sekolah').fill('admin@example.test')
    await page.getByLabel('Kata sandi').fill('synthetic-password')
    await page.getByRole('button', { name: 'Masuk' }).click()
    await page.getByTestId(`manage-${first.id}`).press('Enter')
    const drawer = page.getByTestId('account-manage')
    await expect(drawer.getByTestId('staff-assignment-read-error')).toBeVisible()
    await expect(drawer.getByRole('heading', { name: 'Akses akun' })).toBeVisible()
    await expect(drawer.getByText('Belum ada penugasan kelas.')).toHaveCount(0)
    await drawer.getByTestId('retry-staff-assignment-read').press('Enter')
    await expect(drawer.getByText('Belum ada penugasan kelas.')).toBeVisible()
    expect(writeIds).toEqual([])
    await drawer.getByRole('combobox', { name: 'Pilih kelas untuk guru' }).selectOption(option.id)
    await drawer.getByRole('button', { name: 'Tugaskan' }).press('Enter')
    await expect.poll(() => writeIds).toEqual([first.id])
    await drawer.getByRole('button', { name: 'Tutup', exact: true }).press('Enter')
    await page.getByTestId(`manage-${second.id}`).press('Enter')
    await expect(drawer.getByText('QB - Kelas untuk B')).toBeVisible()
    const response = page.waitForResponse(
      (res) =>
        res.request().method() === 'POST' &&
        res.url().includes(`/accounts/${first.id}/teacher-assignments`),
    )
    acknowledge()
    await (await response).finished()
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    )
    await expect(drawer.getByText('QB - Kelas untuk B')).toBeVisible()
    await expect(drawer.getByText('Penugasan guru diperbarui.')).toHaveCount(0)
    expect(readIds).toEqual([first.id, first.id, second.id])
    expect(writeIds).toEqual([first.id])
  } finally {
    acknowledge()
  }
})
