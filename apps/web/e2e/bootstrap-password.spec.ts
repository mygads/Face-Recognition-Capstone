import { expect, test } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

const temporaryPassword = 'synthetic-one-time-password'
const newPassword = 'synthetic-long-password-123'

test('bootstrap admin changes its temporary password before entering the app', async ({ page }) => {
  let changeRequest: Record<string, string> | undefined
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'bootstrap-only-test-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
        password_change_required: true,
      },
    }),
  )
  await page.route('**/api/v1/auth/change-password', async (route) => {
    changeRequest = route.request().postDataJSON() as Record<string, string>
    await route.fulfill({
      status: 200,
      json: { password_changed: true, sign_in_again: true },
    })
  })

  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('admin@local.test')
  await page.getByLabel('Kata sandi').fill(temporaryPassword)
  await page.getByRole('button', { name: 'Masuk' }).click()

  await expect(page).toHaveURL(/\/auth\/change-password$/)
  await expect(page.getByRole('heading', { name: 'Buat kata sandi baru' })).toBeVisible()
  await page.locator('#profile-current-password').fill(temporaryPassword)
  await page.locator('#profile-new-password').fill(newPassword)
  await page.locator('#profile-confirm-password').fill(newPassword)
  await page.getByRole('button', { name: 'Simpan kata sandi baru' }).click()

  await expect(page).toHaveURL(/\/auth\/login\?passwordChanged=1$/)
  await expect(page.getByRole('status')).toContainText('berhasil diperbarui')
  expect(changeRequest).toEqual({
    current_password: temporaryPassword,
    new_password: newPassword,
  })
})

test('profile offers password change to an authenticated user', async ({ page }) => {
  let changeRequest: Record<string, string> | undefined
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/sessions**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'profile-test-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
        password_change_required: false,
      },
    }),
  )
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      status: 200,
      json: {
        id: 'profile-user-id',
        email: 'admin@local.test',
        full_name: 'Local Administrator',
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
        must_change_password: false,
      },
    }),
  )
  await page.route('**/api/v1/auth/change-password', async (route) => {
    changeRequest = route.request().postDataJSON() as Record<string, string>
    await route.fulfill({
      status: 200,
      json: { password_changed: true, sign_in_again: true },
    })
  })

  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('admin@local.test')
  await page.getByLabel('Kata sandi').fill('synthetic-current-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/dashboard$/)
  await page.getByRole('link', { name: 'Profil', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Profil akun' })).toBeVisible()
  await page.locator('#profile-current-password').fill('synthetic-current-password')
  await page.locator('#profile-new-password').fill(newPassword)
  await page.locator('#profile-confirm-password').fill(newPassword)
  await page.getByRole('button', { name: 'Simpan kata sandi baru' }).click()

  await expect(page).toHaveURL(/\/auth\/login\?passwordChanged=1$/)
  expect(changeRequest).toEqual({
    current_password: 'synthetic-current-password',
    new_password: newPassword,
  })
})

test('first-login standard rejection preserves keyboard focus', async ({ page }) => {
  let writes = 0
  let release!: () => void
  const held = new Promise<void>((resolve) => (release = resolve))
  await page.setViewportSize({ width: 390, height: 844 })
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill({
      status: 200,
      json: {
        access_token: 'bootstrap-only-test-token',
        token_type: 'bearer',
        expires_in_seconds: 900,
        password_change_required: true,
      },
    }),
  )
  await page.route('**/api/v1/auth/change-password', async (route) => {
    ++writes
    if (writes === 1) {
      await held
      return route.fulfill({
        status: 422,
        json: { error: { code: 'validation_error', message: 'Kata sandi fixture ditolak' } },
      })
    }
    return route.fulfill({ json: { password_changed: true, sign_in_again: true } })
  })

  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('admin@local.test')
  await page.getByLabel('Kata sandi').fill(temporaryPassword)
  await page.getByRole('button', { name: 'Masuk' }).click()

  await expect(page).toHaveURL(/\/auth\/change-password$/)
  await expect(page.getByRole('heading', { name: 'Buat kata sandi baru' })).toBeVisible()
  await page.locator('#profile-current-password').fill(temporaryPassword)
  await page.locator('#profile-new-password').fill(newPassword)
  await page.locator('#profile-confirm-password').fill(newPassword)
  const save = page.getByRole('button', { name: 'Simpan kata sandi baru' })
  await save.press('Enter')
  await expect.poll(() => writes).toBe(1)
  const busySave = page.getByRole('button', { name: 'Menyimpan…' })
  await expect(busySave).toBeFocused()
  await expect(busySave).toHaveAttribute('aria-busy', 'true')
  await expect(busySave).toHaveAttribute('aria-disabled', 'true')
  await page.keyboard.press('Enter')
  await busySave
    .locator('xpath=ancestor::form')
    .evaluate((form: HTMLFormElement) => form.requestSubmit())
  release()
  await expect(page.getByRole('alert')).toContainText('Kata sandi fixture ditolak')
  await expect(save).toBeFocused()
  expect(writes).toBe(1)
  await page.keyboard.press('Shift+Tab')
  const confirmation = page.locator('#profile-confirm-password')
  await expect(confirmation).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  const replacement = page.locator('#profile-new-password')
  await expect(replacement).toBeFocused()
  await page.keyboard.press('End')
  await page.keyboard.type('a')
  await page.keyboard.press('Tab')
  await page.keyboard.press('End')
  await page.keyboard.type('a')
  await page.keyboard.press('Tab')
  await expect(save).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL(/\/auth\/login\?passwordChanged=1$/)
  expect(writes).toBe(2)
})
