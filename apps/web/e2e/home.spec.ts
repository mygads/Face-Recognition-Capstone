import { expect, test, type Page } from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

const fixtureToken = 'e2e-fixture-access-token'
const fixturePassword = 'e2e-fixture-password'

async function stubSuccessfulLogin(
  page: Page,
  role: 'TEACHER' | 'ADMIN' | 'LABORANT' = 'TEACHER',
  laborantDeviceAccess = true,
  profile: 'AI_EDGE' | 'AI_CENTRAL' | 'AI_WEB_CENTRAL' = 'AI_EDGE',
): Promise<{
  loginWasFormEncoded: () => boolean
  bearerHeaderWasPresent: () => boolean
  browserHeaderWasPresent: () => boolean
  refreshRequests: () => number
}> {
  let loginWasFormEncoded = false
  let bearerHeaderWasPresent = false
  let browserHeaderWasPresent = false
  let refreshRequests = 0
  // This suite uses a fictitious login token. Unmocked dashboard reads must
  // not reach the real Core running for the live suites in the same runner.
  // A page-level route set by an individual test still takes precedence.
  await page.context().route('**/api/v1/**', (route) =>
    route.request().headers().authorization === `Bearer ${fixtureToken}`
      ? route.fulfill({
          status: 503,
          json: {
            error: { code: 'fixture_not_available', message: 'Not available in this fixture.' },
          },
        })
      : route.fallback(),
  )
  await page.route('**/api/v1/public/display-profile', (route) =>
    route.fulfill({ json: { deployment_profile: profile } }),
  )
  await page.route('**/api/v1/sessions?**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )

  await page.route('**/api/v1/auth/refresh', async (route) => {
    refreshRequests += 1
    const cookie = route.request().headers().cookie ?? ''
    if (cookie.includes('presensi_session=e2e-browser-session')) {
      await route.fulfill({
        status: 200,
        json: {
          access_token: fixtureToken,
          token_type: 'bearer',
          expires_in_seconds: 900,
          password_change_required: false,
        },
      })
      return
    }
    await route.fulfill({
      status: 401,
      json: { error: { code: 'unauthorized', message: 'Authentication is required.' } },
    })
  })

  await page.route('**/api/v1/auth/login', async (route) => {
    const request = route.request()
    const contentType = request.headers()['content-type'] ?? ''
    const body = request.postData() ?? ''
    loginWasFormEncoded =
      contentType.startsWith('application/x-www-form-urlencoded') &&
      body.includes('username=') &&
      body.includes('password=')
    browserHeaderWasPresent = request.headers()['x-presensi-session'] === 'browser'

    await route.fulfill({
      status: 200,
      headers: {
        'set-cookie':
          'presensi_session=e2e-browser-session; Max-Age=86400; Path=/api/v1/auth; HttpOnly; SameSite=Lax',
      },
      json: {
        access_token: fixtureToken,
        token_type: 'bearer',
        expires_in_seconds: 900,
      },
    })
  })

  await page.route('**/api/v1/auth/me', async (route) => {
    const authorization = route.request().headers().authorization ?? ''
    bearerHeaderWasPresent = authorization.startsWith('Bearer ') && authorization.length > 7
    await route.fulfill({
      status: 200,
      json: {
        id: '9c6c68d0-9b70-4c80-a9bd-15c2a55ecb27',
        email: 'teacher@example.test',
        full_name: 'Test Teacher',
        roles: [role],
        permissions:
          role === 'LABORANT'
            ? laborantDeviceAccess
              ? ['device_operate', 'laboratory_read']
              : []
            : [
                'roster_read',
                'laboratory_read',
                'schedule_read',
                'schedule_manage',
                'session_operate',
                'attendance_read',
                'attendance_correct',
                'reports_read',
              ],
      },
    })
  })

  return {
    loginWasFormEncoded: () => loginWasFormEncoded,
    bearerHeaderWasPresent: () => bearerHeaderWasPresent,
    browserHeaderWasPresent: () => browserHeaderWasPresent,
    refreshRequests: () => refreshRequests,
  }
}

async function submitTestLogin(page: Page): Promise<void> {
  await page.goto('/auth/login')
  await page.getByLabel('Email sekolah').fill('teacher@example.test')
  await page.getByLabel('Kata sandi').fill(fixturePassword)
  await page.getByRole('button', { name: 'Masuk' }).click()
}

test('login success opens the authenticated shell using the generated API contract', async ({
  page,
}) => {
  let sensitiveValueWasLogged = false
  page.on('console', (message) => {
    if ([fixtureToken, fixturePassword].some((value) => message.text().includes(value))) {
      sensitiveValueWasLogged = true
    }
  })
  const requests = await stubSuccessfulLogin(page)

  await submitTestLogin(page)

  await expect(page).toHaveURL(/\/app\/dashboard$/)
  await expect(page.getByTestId('app-shell')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Selamat datang, Test' })).toBeVisible()
  expect(requests.loginWasFormEncoded()).toBe(true)
  expect(requests.browserHeaderWasPresent()).toBe(true)
  expect(requests.bearerHeaderWasPresent()).toBe(true)
  expect(sensitiveValueWasLogged).toBe(false)
})

test('browser session is restored after a full page reload without storing bearer tokens', async ({
  page,
}) => {
  const requests = await stubSuccessfulLogin(page)
  await submitTestLogin(page)

  await page.reload()

  await expect(page).toHaveURL(/\/app\/dashboard$/)
  await expect(page.getByRole('heading', { name: 'Selamat datang, Test' })).toBeVisible()
  expect(requests.refreshRequests()).toBeGreaterThanOrEqual(2)
  expect(await page.evaluate(() => Object.values(localStorage))).not.toContain(fixtureToken)
  expect(await page.evaluate(() => sessionStorage.length)).toBe(0)
})

test('login failure shows a safe message and stays on the login page', async ({ page }) => {
  let sensitiveValueWasLogged = false
  page.on('console', (message) => {
    if (message.text().includes(fixturePassword)) sensitiveValueWasLogged = true
  })
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/auth/login', async (route) => {
    await route.fulfill({
      status: 401,
      json: { error: { code: 'unauthorized', message: 'Authentication is required.' } },
    })
  })

  await submitTestLogin(page)

  await expect(page).toHaveURL(/\/auth\/login$/)
  await expect(page.getByRole('alert')).toHaveText('Email atau kata sandi tidak valid.')
  expect(sensitiveValueWasLogged).toBe(false)
})

test('authenticated shell responds to mobile navigation controls', async ({ page }) => {
  await stubSuccessfulLogin(page)
  await submitTestLogin(page)

  await expect(page.getByRole('navigation', { name: 'Navigasi utama' })).toBeVisible()
  await expect(page.getByTestId('theme-toggle')).toHaveCount(0)

  await page.setViewportSize({ width: 768, height: 900 })
  await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).click()
  await expect(page.getByTestId('dashboard-link')).toBeVisible()
  await page.getByRole('button', { name: 'Tutup navigasi' }).click()
  await expect(page.getByRole('button', { name: 'Buka atau ciutkan navigasi' })).toHaveAttribute(
    'aria-expanded',
    'false',
  )
})

test('app stays light with dark system and saved preferences, without a heading toggle', async ({
  page,
}) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.addInitScript(() => localStorage.setItem('presensi.theme', 'dark'))
  await stubSuccessfulLogin(page, 'ADMIN')
  await submitTestLogin(page)

  const header = page.locator('.app-topbar')
  const card = page.getByTestId('dashboard-attendance-summary')
  const date = page.getByLabel('Filter tanggal')
  const select = page.getByLabel('Filter laboratorium')
  await expect(header).toHaveCSS('background-color', 'rgb(255, 255, 255)')
  await expect(card).toHaveCSS('background-color', 'rgb(255, 255, 255)')
  await expect(date).toHaveCSS('background-color', 'rgb(255, 255, 255)')
  await expect(date).toHaveCSS('height', '44px')
  await expect(select).toHaveCSS('height', '44px')
  await expect(page.getByTestId('theme-toggle')).toHaveCount(0)
  await expect(page.locator('html')).not.toHaveAttribute('data-theme', 'dark')
  expect(await page.locator('html').evaluate((html) => getComputedStyle(html).colorScheme)).toMatch(
    /light/,
  )
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await expect(header).toHaveCSS('background-color', 'rgb(255, 255, 255)')
  await expect(page.getByTestId('theme-toggle')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Keluar dari aplikasi' })).toBeVisible()
})

test('local icon font and keyboard navigation work on a narrow screen without a CDN', async ({
  page,
  context,
}) => {
  await page.setViewportSize({ width: 320, height: 720 })
  const fonts = new Set<string>()
  page.on('response', (response) => {
    if (response.ok() && response.request().resourceType() === 'font') {
      fonts.add(new URL(response.url()).pathname)
    }
  })
  await context.route('**/*', (route) => {
    const url = new URL(route.request().url())
    return url.hostname === '127.0.0.1' ? route.continue() : route.abort()
  })
  await stubSuccessfulLogin(page)
  await submitTestLogin(page)

  const toggle = page.getByRole('button', { name: 'Buka atau ciutkan navigasi' })
  await expect(toggle).toBeVisible()
  await expect(page.locator('#app-sidebar')).toHaveJSProperty('inert', true)
  const fontsAndControls = await page.locator('.app-topbar').evaluate(async (header) => {
    await document.fonts.ready
    const icon = header.querySelector<HTMLElement>('.st-material-icon')!
    const range = document.createRange()
    range.selectNodeContents(icon)
    return {
      iconFontLoaded: [...document.fonts].some(
        (face) => face.family.includes('Material Symbols Outlined') && face.status === 'loaded',
      ),
      iconWidth: range.getBoundingClientRect().width,
      fontSize: Number.parseFloat(getComputedStyle(icon).fontSize),
      allControlsFit: [...header.querySelectorAll('a, button')]
        .filter((item) => item.getClientRects().length > 0)
        .every((item) => {
          const { left, right } = item.getBoundingClientRect()
          return left >= 0 && right <= window.innerWidth
        }),
    }
  })
  expect(fonts.has('/fonts/material-symbols-outlined.woff2')).toBe(true)
  expect(fonts.has('/fonts/inter-latin.woff2')).toBe(true)
  expect(fontsAndControls.iconFontLoaded).toBe(true)
  expect(fontsAndControls.iconWidth).toBeGreaterThan(0)
  expect(fontsAndControls.iconWidth).toBeLessThanOrEqual(fontsAndControls.fontSize + 1)
  expect(fontsAndControls.allControlsFit).toBe(true)

  await toggle.press('Enter')
  await expect(page.locator('#app-sidebar')).toHaveJSProperty('inert', false)
  await expect(page.locator('.app-sidebar__brand')).toBeFocused()
  await expect(page.getByRole('dialog', { name: 'Menu navigasi' })).toBeVisible()
  await expect(page.locator('.app-shell__workspace')).toHaveJSProperty('inert', true)
  // Reverse from the first link to the last; then forward should wrap again.
  await page.keyboard.press('Shift+Tab')
  await expect(page.getByRole('link', { name: 'Peringatan Dini' })).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(page.locator('.app-sidebar__brand')).toBeFocused()
  for (let index = 0; index < 12; index += 1) {
    await page.keyboard.press('Tab')
    expect(
      await page
        .locator('#app-sidebar')
        .evaluate((drawer) => drawer.contains(document.activeElement)),
    ).toBe(true)
  }
  await page.keyboard.press('Escape')
  await expect(page.locator('#app-sidebar')).toHaveJSProperty('inert', true)
  await expect(page.locator('.app-shell__workspace')).toHaveJSProperty('inert', false)
  await expect(toggle).toBeFocused()

  await toggle.press('Enter')
  await page.getByTestId('reports-link').press('Enter')
  await expect(page).toHaveURL(/\/app\/reports$/)
  await expect(page.locator('#main-content')).toBeFocused()
})

test('collapsed admin navigation can expand and retains meaningful breadcrumbs', async ({
  page,
}) => {
  await stubSuccessfulLogin(page, 'ADMIN')
  await submitTestLogin(page)
  await expect(page.getByTestId('dashboard-link')).toBeVisible()

  const toggle = page.getByRole('button', { name: 'Buka atau ciutkan navigasi' })
  const group = page.getByRole('button', { name: 'Data Master', exact: true })
  await toggle.click()
  await expect(group).toHaveAttribute('aria-expanded', 'false')
  await group.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(group).toHaveAttribute('aria-expanded', 'true')
  await page.getByRole('link', { name: 'Siswa', exact: true }).click()
  await expect(page).toHaveURL(/\/app\/master-data\/students$/)
  await expect(
    page.getByRole('navigation', { name: 'Jejak halaman' }).locator('[aria-current="page"]'),
  ).toHaveText('Siswa')

  await page.goto('/app/master-data')
  await expect(page).toHaveURL(/\/app\/master-data\/students$/)
  await expect(page.getByRole('link', { name: 'Siswa', exact: true })).toHaveClass(
    /app-sidebar__link--active/,
  )
})

test('laborant finds the scoped kiosk directory without admin controls', async ({ page }) => {
  const list = (items: unknown[]) => ({
    items,
    pagination: { total: items.length, limit: 100, offset: 0 },
  })
  await page.route('**/api/v1/kiosks?**', (route) =>
    route.fulfill({
      json: list([
        {
          id: 'synthetic-kiosk',
          device_id: 'synthetic-device',
          laboratory_id: 'synthetic-lab',
          display_name: 'Kiosk UAT',
          camera_label: 'Kamera UAT',
          has_pin: true,
          is_active: true,
        },
      ]),
    }),
  )
  await page.route(/\/api\/v1\/(devices|laboratories)\?/, (route) =>
    route.fulfill({ json: list([]) }),
  )
  await stubSuccessfulLogin(page, 'LABORANT')
  await submitTestLogin(page)
  await page.getByTestId('kiosks-link').click()
  await expect(page).toHaveURL(/\/app\/kiosks$/)
  await expect(page.getByTestId('kiosk-row').getByText('Kiosk UAT')).toBeVisible()
  await expect(page.getByTestId('open-kiosk-registration')).toHaveCount(0)
  await expect(page.getByTestId('edit-kiosk-synthetic-kiosk')).toHaveCount(0)
  await expect(page.getByTestId('kiosk-pin-action-synthetic-kiosk')).toHaveCount(0)
})

test('laborant without device access has no kiosk navigation', async ({ page }) => {
  await stubSuccessfulLogin(page, 'LABORANT', false)
  await submitTestLogin(page)
  await expect(page.getByTestId('dashboard-link')).toBeVisible()
  await expect(page.getByTestId('kiosks-link')).toHaveCount(0)
})

test('admin can recover camera totals when the second inventory page fails', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await stubSuccessfulLogin(page, 'ADMIN')
  const offsets: string[] = []
  let secondPageFailed = false
  await page.route('**/api/v1/devices?**', (route) => {
    expect(route.request().method()).toBe('GET')
    const offset = new URL(route.request().url()).searchParams.get('offset') ?? ''
    offsets.push(offset)
    if (offset === '100' && !secondPageFailed) {
      secondPageFailed = true
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_unavailable', message: 'Coba ulang kamera' } },
      })
    }
    const item = (index: number) => ({
      device_id: `syn-camera-${index}`,
      name: `Sintetis ${index}`,
      laboratory_id: 'synthetic-lab',
      laboratory_name: 'Lab sintetis',
      health_status: index === 100 ? 'online' : 'offline',
    })
    return route.fulfill({
      json: {
        items: offset === '100' ? [item(100)] : Array.from({ length: 100 }, (_, i) => item(i)),
        pagination: { total: 101, limit: 100, offset: Number(offset) },
      },
    })
  })

  await submitTestLogin(page)
  const kpi = page.getByTestId('dashboard-device-kpi')
  await expect(kpi).toHaveText('Belum diketahui')
  await page.getByRole('button', { name: 'Muat ulang', exact: true }).press('Enter')
  await expect(kpi).toContainText('1 / 101')
  expect(offsets).toEqual(['0', '100', '0', '100'])
})

for (const profile of ['AI_EDGE', 'AI_CENTRAL', 'AI_WEB_CENTRAL'] as const) {
  test('profile-specific infrastructure and laboratory access: ' + profile, async ({ page }) => {
    const lab = { id: 'synthetic-lab', code: 'LAB', name: 'Lab UAT', has_display_pin: true }
    let nativeRequests = 0
    await stubSuccessfulLogin(page, 'LABORANT', true, profile)
    await page.route('**/api/v1/laboratories?**', (route) =>
      route.fulfill({ json: { items: [lab], pagination: { total: 1 } } }),
    )
    await page.route('**/api/v1/kiosks?**', (route) => {
      nativeRequests++
      return route.fulfill({ json: { items: [], pagination: { total: 0 } } })
    })
    await page.route('**/api/v1/devices?**', (route) =>
      route.fulfill({ json: { items: [], pagination: { total: 0 } } }),
    )
    await submitTestLogin(page)
    if (profile === 'AI_WEB_CENTRAL') await expect(page.getByTestId('devices-link')).toHaveCount(0)
    else await expect(page.getByTestId('devices-link')).toBeVisible()
    await page.getByTestId('kiosks-link').click()
    await expect(page.getByRole('heading', { name: 'Layar Presensi' })).toBeVisible()
    if (profile === 'AI_WEB_CENTRAL') {
      await expect(page.getByTestId('laboratory-display-pin-table')).toContainText('Lab UAT')
      expect(nativeRequests).toBe(0)
      await expect(page.getByTestId('edit-public-pin-synthetic-lab')).toHaveCount(0)
    } else {
      await expect(page.getByText('Belum ada layar terdaftar', { exact: true })).toBeVisible()
      expect(nativeRequests).toBe(1)
    }
    await expect(page.getByTestId('open-kiosk-registration')).toHaveCount(0)
  })
}
