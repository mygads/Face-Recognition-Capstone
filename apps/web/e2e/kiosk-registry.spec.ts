import { randomInt } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.route('**/api/v1/public/display-profile', (route) =>
    route.fulfill({ json: { deployment_profile: 'AI_EDGE' } }),
  )
})
import { stubNoActiveBrowserSession } from './session-fixture'

// Credential-like values should not be persisted in browser artifacts.
test.use({ trace: 'off', screenshot: 'off', video: 'off' })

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
      route.fulfill({ json: { items: [lab], pagination: { total: 1, limit: 100, offset: 0 } } }),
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

test('kiosk registry exposes second-page screen, lab action and device on a narrow display', async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const first = Array.from({ length: 100 }, (_, index) => index)
  const lastDevice = {
    device_id: 'device-101',
    laboratory_id: 'lab-101',
    laboratory_name: 'Lab terakhir',
    name: 'Perangkat terakhir',
  }
  const kiosk = {
    id: 'kiosk-101',
    device_id: 'device-101',
    laboratory_id: 'lab-101',
    display_name: 'Layar terakhir',
    camera_label: null,
    token_ttl_hours: null,
    has_pin: false,
    is_active: true,
    last_seen_at: null,
  }
  const lab = { id: 'lab-101', name: 'Lab terakhir', code: 'L-101', has_display_pin: false }
  const reads = { kiosks: [] as number[], devices: [] as number[], labs: [] as number[] }
  await openRegistry(page, async () => {
    const paged = async (
      pattern: string,
      offsets: number[],
      items: object[],
      later: object,
    ): Promise<void> => {
      await page.route(pattern, (route) => {
        const offset = Number(new URL(route.request().url()).searchParams.get('offset'))
        offsets.push(offset)
        return route.fulfill({
          json: {
            items: offset === 0 ? items : [later],
            pagination: { total: 101, limit: 100, offset },
          },
        })
      })
    }
    await paged(
      '**/api/v1/kiosks?**',
      reads.kiosks,
      first.map((n) => ({ ...kiosk, id: `kiosk-a${n}`, display_name: `Layar ${n}` })),
      kiosk,
    )
    await paged(
      '**/api/v1/devices?**',
      reads.devices,
      first.map((n) => ({ ...lastDevice, device_id: `device-a${n}`, name: `Perangkat ${n}` })),
      lastDevice,
    )
    await paged(
      '**/api/v1/laboratories?**',
      reads.labs,
      first.map((n) => ({ ...lab, id: `lab-a${n}`, name: `Lab ${n}`, code: `L-${n}` })),
      lab,
    )
  })

  const finalRow = page.getByTestId('kiosk-row').filter({ hasText: 'Layar terakhir' })
  await expect(finalRow).toContainText('Perangkat terakhir')
  await expect(finalRow).toContainText('Lab terakhir')
  await page.getByTestId('edit-public-pin-lab-101').press('Enter')
  const pin = page.getByTestId('laboratory-display-pin-dialog')
  await expect(pin).toBeVisible()
  await expect(page.getByTestId('laboratory-display-pin-input')).toHaveAttribute('type', 'password')
  await page.keyboard.press('Escape')
  await expect(pin).toHaveCount(0)
  await page.getByTestId('open-kiosk-registration').press('Enter')
  await page.getByTestId('kiosk-device').selectOption('device-101')
  await expect(page.getByTestId('selected-kiosk-lab')).toHaveText('Lab terakhir')
  expect(reads).toEqual({ kiosks: [0, 100], devices: [0, 100], labs: [0, 100] })
})

test.describe('synthetic once-only PIN receipt', () => {
  test('keeps keyboard access to the receipt and restores the row afterward', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const kiosk = {
      id: 'kiosk-qa-credential',
      device_id: kioskFixture.device_id,
      laboratory_id: kioskFixture.laboratory_id,
      display_name: 'Layar PIN Sintetis',
      camera_label: null,
      token_ttl_hours: null,
      has_pin: false,
      is_active: true,
      last_seen_at: null,
    }
    const dummy = String(randomInt(100000, 1000000))
    let issueCalls = 0
    await openRegistry(page, async () => {
      await page.route('**/api/v1/kiosks?**', (route) =>
        route.fulfill({
          json: {
            items: [{ ...kiosk, has_pin: issueCalls > 0 }],
            pagination: { total: 1, limit: 100, offset: 0 },
          },
        }),
      )
      await page.route(`**/api/v1/kiosks/${kiosk.id}/pin`, (route) => {
        expect(route.request().method()).toBe('POST')
        issueCalls += 1
        return route.fulfill({ json: { id: kiosk.id, temporary_pin: dummy } })
      })
    })

    const trigger = page.getByTestId(`kiosk-pin-action-${kiosk.id}`)
    await trigger.press('Enter')
    const receipt = page.getByTestId('kiosk-pin-once')
    const heading = receipt.getByRole('heading', { name: 'PIN sementara siap ditampilkan' })
    await expect(heading).toBeFocused()
    expect(
      await receipt.evaluate(
        (element) => element.closest('[aria-live], [role="status"], [role="alert"]') === null,
      ),
    ).toBe(true)
    await expect(trigger).toBeEnabled()
    const dismiss = receipt.getByTestId('dismiss-kiosk-pin')
    await page.keyboard.press('Tab')
    await expect(dismiss).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(receipt).toHaveCount(0)
    await expect(trigger).toBeFocused()
    expect(issueCalls).toBe(1)
  })
})
