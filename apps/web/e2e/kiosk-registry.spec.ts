import { randomInt } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

const kioskFixture = {
  device_id: 'device-kiosk-fixture',
  laboratory_id: 'lab-kiosk-fixture',
  laboratory_name: 'Lab kiosk',
  name: 'Perangkat kiosk uji',
}
const emptyPage = { items: [], pagination: { total: 0, limit: 100, offset: 0 } }

async function openRegistry(page: Page, setup: () => Promise<void>): Promise<void> {
  await page.route('**/api/v1/**', (route) => route.fulfill({ json: emptyPage }))
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      json: { access_token: 'synthetic-kiosk-test', token_type: 'bearer', expires_in_seconds: 900 },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        id: 'synthetic-admin',
        email: 'admin@example.test',
        full_name: 'Synthetic Admin',
        roles: ['ADMIN'],
        permissions: ['device_operate'],
      },
    }),
  )
  await setup()
  await page.goto('/auth/login?redirect=/app/kiosks')
  await page.getByLabel('Email sekolah').fill('admin@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page.getByRole('heading', { name: 'Layar Presensi' })).toBeVisible()
}

test('registering a kiosk clears the optional camera label before the next registration', async ({
  page,
}) => {
  const posts: unknown[] = []
  await openRegistry(page, async () => {
    await page.route('**/api/v1/devices?**', (route) =>
      route.fulfill({
        json: { items: [kioskFixture], pagination: { total: 1, limit: 100, offset: 0 } },
      }),
    )
    await page.route('**/api/v1/kiosks', (route) => {
      posts.push(route.request().postDataJSON())
      return route.fulfill({ status: 201, json: { id: 'synthetic-kiosk-screen' } })
    })
  })

  const open = page.getByTestId('open-kiosk-registration')
  await open.click()
  await page.getByTestId('kiosk-name').fill('Layar pertama')
  await page.getByTestId('kiosk-camera').fill('Kamera pertama')
  await page.getByTestId('kiosk-ttl').selectOption('4')
  await page.getByTestId('kiosk-create').click()
  await expect(page.getByTestId('kiosk-registration-dialog')).toHaveCount(0)
  expect(posts).toEqual([
    expect.objectContaining({ camera_label: 'Kamera pertama', token_ttl_hours: 4 }),
  ])

  await open.click()
  await expect(page.getByTestId('kiosk-name')).toHaveValue('')
  await expect(page.getByTestId('kiosk-camera')).toHaveValue('')
  await expect(page.getByTestId('kiosk-ttl')).toHaveValue('')
})

test('laboratory PIN stays masked, normalizes the visible draft, and cannot submit too few digits', async ({
  page,
  context,
  baseURL,
}) => {
  const lab = { id: 'lab-kiosk-fixture', code: 'LAB', name: 'Lab kiosk', has_display_pin: false }
  // Test data stays in memory; assert only booleans/counts so a failure never prints PIN contents.
  const digits = String(randomInt(1000, 10000))
  let writeCount = 0
  let wroteExpectedDigits = false
  await openRegistry(page, async () => {
    await page.route('**/api/v1/laboratories?**', (route) =>
      route.fulfill({ json: { ...emptyPage, items: [lab] } }),
    )
    await page.route('**/api/v1/laboratories/*/display-pin', (route) => {
      writeCount += 1
      wroteExpectedDigits = route.request().postDataJSON()?.pin === digits
      return route.fulfill({ json: { ...lab, has_display_pin: true } })
    })
  })

  await page.getByTestId('edit-public-pin-lab-kiosk-fixture').click()
  const dialog = page.getByTestId('laboratory-display-pin-dialog')
  const field = page.getByTestId('laboratory-display-pin-input')
  const save = page.getByTestId('save-laboratory-display-pin')
  await expect(field).toHaveAttribute('type', 'password')
  await field.pressSequentially('xyz')
  expect((await field.inputValue()).length).toBe(0)
  await save.click()
  await expect(dialog.getByRole('alert')).toContainText('PIN harus berisi 4–32 angka.')
  expect(writeCount).toBe(0)

  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: baseURL })
  const paste = async (value: string) => {
    await field.focus()
    await field.press('Control+a')
    await page.evaluate((text) => navigator.clipboard.writeText(text), value)
    await field.press('Control+v')
    await page.evaluate(() => navigator.clipboard.writeText(''))
  }
  await paste(`x${digits.slice(0, 3)}y`)
  expect((await field.inputValue()).length).toBe(3)
  await save.click()
  await expect(dialog.getByRole('alert')).toContainText('PIN harus berisi 4–32 angka.')
  expect(writeCount).toBe(0)

  await paste(`x${digits.slice(0, 2)}y${digits.slice(2)}z`)
  expect((await field.inputValue()) === digits).toBe(true)
  await save.click()
  await expect(dialog).toHaveCount(0)
  await expect(
    page.getByTestId('laboratory-display-pin-table').getByText('Sudah diatur'),
  ).toBeVisible()
  expect(writeCount).toBe(1)
  expect(wroteExpectedDigits).toBe(true)
})
