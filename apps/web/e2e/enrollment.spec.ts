import { createServer } from 'node:http'
import {
  devices,
  expect,
  test,
  type Page,
  type Request as PlaywrightRequest,
} from '@playwright/test'
import { stubNoActiveBrowserSession } from './session-fixture'

const classId = 'class-enrollment-1'
const roster = [
  {
    id: 'student-enrollment-1',
    student_number: 'S-101',
    full_name: 'Synthetic Student One',
  },
  {
    id: 'student-enrollment-2',
    student_number: 'S-102',
    full_name: 'Synthetic Student Two',
  },
  {
    id: 'student-enrollment-3',
    student_number: 'S-103',
    full_name: 'Synthetic Student Three',
  },
]

async function stubFallbackFirst(page: Page): Promise<void> {
  // Fallback generik DULU agar request yang belum di-stub tidak jatuh ke API dev lokal (401 -> logout).
  await page.route('**/api/v1/**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
  await page.route('**/api/v1/browser-capture/capabilities', (route) =>
    route.fulfill({ status: 200, json: { deployment_profile: 'AI_EDGE', enabled: false } }),
  )
}

async function stubLocalAgentPreview(
  page: Page,
  baseURL: string | undefined,
  options: { failFirstStream?: boolean } = {},
): Promise<void> {
  let sessionNumber = 0
  let streamRequestNumber = 0
  let frameSequence = 0
  if (!baseURL) throw new Error('Enrollment preview fixture requires a Playwright baseURL')
  const origin = new URL(baseURL).origin
  const headers = {
    'access-control-allow-origin': origin,
    'access-control-allow-methods': 'GET, POST, DELETE, OPTIONS',
    'access-control-allow-headers': 'Authorization, Content-Type, X-Presensi-Preview-Token',
    'access-control-expose-headers': 'X-Presensi-Frame-Sequence',
    'access-control-allow-private-network': 'true',
  }
  const pixel = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO2lA3sAAAAASUVORK5CYII=',
    'base64',
  )
  // A solid-color JPEG with no face; the suffix distinguishes the capture order.
  const capturePixel = Buffer.from(
    '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAT/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFAEBAAAAAAAAAAAAAAAAAAAABP/EABQRAQAAAAAAAAAAAAAAAAAAAAD/2gAMAwEAAhEDEQA/AIwDg3//2Q==',
    'base64',
  )
  await page.route('http://127.0.0.1:8765/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (request.method() === 'OPTIONS') {
      return route.fulfill({ status: 204, headers })
    }
    if (url.pathname === '/v1/session' && request.method() === 'POST') {
      return route.fulfill({
        status: 201,
        headers,
        json: { preview_token: `synthetic-agent-token-${++sessionNumber}` },
      })
    }
    if (url.pathname === '/v1/session' && request.method() === 'DELETE') {
      return route.fulfill({ status: 200, headers, json: { closed: true } })
    }
    if (url.pathname === '/v1/status') {
      return route.fulfill({
        status: 200,
        headers,
        json: {
          camera_open: true,
          camera_observation: {
            state: 'ready',
            message: 'Satu wajah siap diperiksa.',
            frame_width: 640,
            frame_height: 480,
            face_count: 1,
            faces: [
              {
                x: 0.25,
                y: 0.12,
                width: 0.5,
                height: 0.7,
                acceptable: true,
                landmarks: [
                  [0.4, 0.35],
                  [0.6, 0.35],
                  [0.5, 0.48],
                  [0.42, 0.6],
                  [0.58, 0.6],
                ],
              },
            ],
          },
        },
      })
    }
    if (url.pathname === '/v1/frame.jpg' || url.pathname === '/v1/stream') {
      if (options.failFirstStream && url.pathname === '/v1/stream' && streamRequestNumber++ === 0) {
        return route.fulfill({ status: 401, headers, json: { error: 'unauthorized' } })
      }
      const isFrame = url.pathname === '/v1/frame.jpg'
      if (isFrame) frameSequence += 1
      return route.fulfill({
        status: 200,
        headers: {
          ...headers,
          'content-type': isFrame ? 'image/jpeg' : 'image/png',
          ...(isFrame ? { 'X-Presensi-Frame-Sequence': String(frameSequence) } : {}),
        },
        body: isFrame ? Buffer.concat([capturePixel, Buffer.from(String(frameSequence))]) : pixel,
      })
    }
    return route.fulfill({ status: 404, headers, json: { error: 'not_found' } })
  })
}

async function loginAsLaborant(page: Page, loginPath = '/auth/login'): Promise<void> {
  await stubNoActiveBrowserSession(page)
  await page.route('**/api/v1/sessions?**', (route) =>
    route.fulfill({
      status: 200,
      json: { items: [], pagination: { total: 0, limit: 100, offset: 0 } },
    }),
  )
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
        id: 'laborant-1',
        email: 'laborant@example.test',
        full_name: 'Laboran Praktikum',
        roles: ['LABORANT'],
        permissions: ['roster_read', 'laboratory_read', 'device_operate', 'enrollment_manage'],
      },
    }),
  )
  await page.goto(loginPath)
  await page.getByLabel('Email sekolah').fill('laborant@example.test')
  await page.getByLabel('Kata sandi').fill('synthetic-password')
  await page.getByRole('button', { name: 'Masuk' }).click()
  await expect(page).toHaveURL(/\/app\/dashboard$/)
}

async function stubEnrollmentRoster(page: Page): Promise<void> {
  await page.route('**/api/v1/classes?**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: classId,
            code: 'X-A',
            name: 'Kelas X A',
            grade: 10,
            academic_year: '2026-2027',
            homeroom_teacher_id: null,
            is_active: true,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/enrollments/class-status?**', (route) =>
    route.fulfill({
      status: 200,
      json: roster.map((student, index) => ({
        ...student,
        template_status: index === 2 ? 'enrolled' : 'not_enrolled',
      })),
    }),
  )
}

test('enrollment reconnects AI_EDGE stream after an expired preview token', async ({
  page,
  baseURL,
}) => {
  await stubFallbackFirst(page)
  await stubLocalAgentPreview(page, baseURL, { failFirstStream: true })
  await stubEnrollmentRoster(page)
  await loginAsLaborant(page)
  const expired = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      url.origin === 'http://127.0.0.1:8765' &&
      url.pathname === '/v1/stream' &&
      response.status() === 401
    )
  })
  await page.getByTestId('enrollment-link').click()
  await expired

  const stream = page.getByTestId('enrollment-lab-stream')
  await expect(stream).toHaveAttribute('src', /synthetic-agent-token-2/, { timeout: 10000 })
  await expect(stream).toBeVisible()
  await expect(stream).toHaveAttribute('crossorigin', 'anonymous')
  await expect
    .poll(() => stream.evaluate((image) => (image as HTMLImageElement).naturalWidth))
    .toBeGreaterThan(0)
  const corsFrame = await page.evaluate(async () => {
    const response = await fetch('http://127.0.0.1:8765/v1/frame.jpg', {
      headers: { 'X-Presensi-Preview-Token': 'synthetic-agent-token-2' },
    })
    return {
      ok: response.ok,
      type: response.type,
      frameBytes: (await response.blob()).size,
    }
  })
  expect(corsFrame).toEqual({ ok: true, type: 'cors', frameBytes: expect.any(Number) })
  expect(corsFrame.frameBytes).toBeGreaterThan(0)
})

async function capturedForm(request: PlaywrightRequest): Promise<{
  form: FormData
  bytes: string[]
}> {
  expect(request.method()).toBe('POST')
  const contentType = request.headers()['content-type'] ?? ''
  expect(contentType).toContain('multipart/form-data')
  const body = request.postDataBuffer()
  expect(body).not.toBeNull()
  const form = await new Request('http://localhost/fixture', {
    method: 'POST',
    headers: { 'content-type': contentType },
    body: Uint8Array.from(body!),
  }).formData()
  const captures = form.getAll('captures') as File[]
  expect(captures.map((capture) => capture.type)).toEqual(Array(4).fill('image/jpeg'))
  expect(captures.map((capture) => capture.name)).toEqual([
    'capture-1.jpg',
    'capture-2.jpg',
    'capture-3.jpg',
    'capture-4.jpg',
  ])
  return {
    form,
    bytes: await Promise.all(
      captures.map(async (capture) => Buffer.from(await capture.arrayBuffer()).toString('hex')),
    ),
  }
}

test('laborant reviews before saving, recovers an uncertain confirmation, and advances without another write', async ({
  page,
  baseURL,
}) => {
  await stubFallbackFirst(page)
  await stubLocalAgentPreview(page, baseURL)
  const templateStatus: Record<string, 'not_enrolled' | 'enrolled' | 'needs_reenrollment'> = {
    [roster[0].id]: 'not_enrolled',
    [roster[1].id]: 'needs_reenrollment',
    [roster[2].id]: 'enrolled',
  }
  let reviewRequests = 0
  let confirmRequests = 0
  let legacyRequests = 0
  let persistedBatches = 0
  let reviewedBytes: string[] = []
  const reviewToken = 'synthetic-staged-review-a1'

  await page.route('**/api/v1/classes?**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: classId,
            code: 'X-A',
            name: 'Kelas X A',
            grade: 10,
            academic_year: '2026-2027',
            homeroom_teacher_id: null,
            is_active: true,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/enrollments/class-status?**', (route) =>
    route.fulfill({
      status: 200,
      json: roster.map((student) => ({ ...student, template_status: templateStatus[student.id] })),
    }),
  )
  await page.route('**/api/v1/enrollments/captures', async (route) => {
    legacyRequests += 1
    await route.abort()
  })
  await page.route('**/api/v1/enrollments/captures/review', async (route) => {
    reviewRequests += 1
    const { form, bytes } = await capturedForm(route.request())
    reviewedBytes = bytes
    expect(new Set(reviewedBytes).size).toBe(4)
    expect(form.get('student_id')).toBe(roster[0].id)
    expect(form.has('review_token')).toBe(false)
    expect(form.has('confirmed')).toBe(false)
    await route.fulfill({
      status: 200,
      json: {
        student_id: roster[0].id,
        review_token: reviewToken,
        expires_at: '2026-12-01T00:10:00Z',
        accepted_frames: 4,
        rejected_frames: 0,
        template_count: 4,
        duplicate_warnings: [{ code: 'potential_duplicate' }],
      },
    })
  })
  await page.route('**/api/v1/enrollments/captures/confirm', async (route) => {
    confirmRequests += 1
    const { form, bytes } = await capturedForm(route.request())
    expect(bytes).toEqual(reviewedBytes)
    expect(form.get('student_id')).toBe(roster[0].id)
    expect(form.get('review_token')).toBe(reviewToken)
    expect(form.get('confirmed')).toBe('true')
    if (confirmRequests === 1) {
      persistedBatches += 1
      templateStatus[roster[0].id] = 'enrolled'
      return route.abort('connectionreset')
    }
    await route.fulfill({
      status: 201,
      json: {
        student_id: roster[0].id,
        enrollment_batch_id: 'batch-enrollment-1',
        template_status: 'enrolled',
        accepted_frames: 4,
        rejected_frames: 0,
        template_count: 4,
        duplicate_warnings: [{ code: 'potential_duplicate' }],
        confirmation_required: false,
      },
    })
  })

  await loginAsLaborant(page)
  await page.getByTestId('enrollment-link').click()
  await expect(page.getByRole('heading', { name: 'Pilih kelas dan siswa' })).toBeVisible()
  await expect(
    page.getByTestId(`enrollment-student-${roster[0].id}`).getByText('Belum terdaftar'),
  ).toBeVisible()
  await expect(
    page.getByTestId(`enrollment-student-${roster[1].id}`).getByText('Perlu daftar ulang'),
  ).toBeVisible()
  await expect(
    page.getByTestId(`enrollment-student-${roster[2].id}`).getByText('Terdaftar'),
  ).toBeVisible()

  await expect(page.getByTestId('enrollment-lab-stream')).toBeVisible()
  const toggle = page.locator('.enrollment-view__source-toggle')
  const labCamera = page.locator('.enrollment-view__camera-frame')
  const readCameraBox = () =>
    labCamera.evaluate((element) => {
      const box = element.getBoundingClientRect()
      return {
        x: box.x + window.scrollX,
        y: box.y + window.scrollY,
        width: box.width,
        height: box.height,
      }
    })
  const labBox = await readCameraBox()
  await expect(toggle).toHaveCSS('grid-column-end', '-1')
  await page.getByTestId('enrollment-source-device').check()
  const deviceBox = await readCameraBox()
  expect(deviceBox.x).toBeCloseTo(labBox.x, 0)
  expect(deviceBox.y).toBeCloseTo(labBox.y, 0)
  expect(deviceBox.width).toBeCloseTo(labBox.width, 0)
  expect(deviceBox.height).toBeCloseTo(labBox.height, 0)
  await page.getByTestId('enrollment-source-lab').check()
  await expect(page.getByTestId('enrollment-face-guidance')).toContainText('Wajah siap ditangkap')
  // Fixture agent only has five diagnostic points and a 1px image; it is not
  // a dense local mesh and should not render a misleading face skeleton.
  await expect(page.locator('.face-overlay__skeleton')).toHaveCount(0)
  await expect(page.getByTestId('start-enrollment-capture')).toBeDisabled()
  await expect(page.getByTestId('enrollment-save-notice')).toContainText(
    'Pemeriksaan tidak menyimpan acuan',
  )
  expect(reviewRequests).toBe(0)
  expect(confirmRequests).toBe(0)
  await page.getByTestId('enrollment-identity-confirmation').check()
  const observedCapturePoses = page.evaluate(
    () =>
      new Promise<string[]>((resolve) => {
        const observed = new Set<string>()
        const collect = () => {
          const text = document.querySelector(
            '[data-testid="enrollment-capture-pose"]',
          )?.textContent
          if (!text) return
          observed.add(text.trim())
          if (text.includes('Kembali menghadap lurus')) {
            observer.disconnect()
            clearTimeout(timeout)
            resolve([...observed])
          }
        }
        const observer = new MutationObserver(collect)
        observer.observe(document.body, { childList: true, subtree: true, characterData: true })
        const timeout = window.setTimeout(() => {
          observer.disconnect()
          resolve([...observed])
        }, 12_000)
        collect()
      }),
  )
  await page.getByTestId('start-enrollment-capture').click()
  await expect(page.getByText(/Pengambilan gambar dimulai dalam 3 detik/i)).toBeVisible()
  const capturePoses = (await observedCapturePoses).join(' ')
  expect(capturePoses).toContain('Lihat lurus ke kamera')
  expect(capturePoses).toContain('Putar sedikit ke kiri')
  expect(capturePoses).toContain('Putar sedikit ke kanan')
  expect(capturePoses).toContain('Kembali menghadap lurus')
  await expect(page.getByText(/4 dari 4 gambar diterima, 0 tidak digunakan/i)).toBeVisible({
    timeout: 10_000,
  })
  const review = page.getByTestId('enrollment-review')
  const warning = page.getByTestId('enrollment-lookalike-warning')
  const confirm = page.getByTestId('confirm-enrollment-captures')
  const target = page.getByTestId(`enrollment-student-${roster[0].id}`)
  await expect(review).toBeFocused()
  await expect(review).toContainText('Pemeriksaan ini belum menyimpan acuan')
  await expect(warning).toContainText('sebelum menyimpan')
  await expect(warning).not.toContainText('Synthetic Student Three')
  await expect(target).toContainText('Belum terdaftar')
  await expect(page.getByTestId('enrollment-lab-stream')).toHaveCount(0)
  expect(reviewRequests).toBe(1)
  expect(confirmRequests).toBe(0)
  expect(persistedBatches).toBe(0)
  expect(
    await page.evaluate((token) => {
      return [localStorage, sessionStorage].some((storage) =>
        Object.values(storage).some((value) => String(value).includes(token)),
      )
    }, reviewToken),
  ).toBe(false)

  await confirm.click()
  await expect(
    page.getByRole('alert').filter({ hasText: 'Status simpan belum terkonfirmasi' }),
  ).toBeVisible()
  await expect(target).toContainText('Belum terdaftar')
  await expect(page.getByTestId('cancel-enrollment-review')).toHaveCount(0)
  await expect(confirm).toHaveText('Coba lagi konfirmasi yang sama')
  expect(confirmRequests).toBe(1)
  await confirm.click()
  await expect(warning).toContainText('Acuan siswa ini sudah aktif')
  await expect(target).toContainText('Terdaftar')
  await expect(page.getByText('0.91')).toHaveCount(0)
  await expect(page.getByText(/embedding|similarity|threshold/i)).toHaveCount(0)

  await expect(confirm).toHaveCount(0)
  await expect(page.getByTestId('continue-enrollment')).toHaveText('Ke siswa berikutnya')
  await page.getByTestId('continue-enrollment').focus()
  await page.keyboard.press('Enter')
  const nextIdentity = page.getByTestId('enrollment-identity-confirmation')
  await expect(nextIdentity).toBeFocused({ timeout: 2000 })
  await expect(nextIdentity).not.toBeChecked()

  await expect(page.getByTestId(`enrollment-student-${roster[1].id}`)).toHaveClass(
    /st-list__item--active/,
  )
  await expect(page.locator('p.st-alert--success')).toContainText('Synthetic Student Two dipilih')
  expect(reviewRequests).toBe(1)
  expect(confirmRequests).toBe(2)
  expect(legacyRequests).toBe(0)
  expect(persistedBatches).toBe(1)
})

for (const { cancelPending, readOnly } of [
  { cancelPending: false, readOnly: false },
  { cancelPending: true, readOnly: false },
  { cancelPending: false, readOnly: true },
]) {
  test(`locks verification to selected student after lost confirmation (cancel pending=${cancelPending}, read only=${readOnly})`, async ({
    page,
    baseURL,
  }) => {
    await stubFallbackFirst(page)
    await stubLocalAgentPreview(page, baseURL)
    const otherClassId = 'class-enrollment-2'
    const classReads: string[] = []
    let reviewPosts = 0
    let confirmPosts = 0
    let releasePending = () => {}
    const pending = new Promise<void>((resolve) => (releasePending = resolve))
    const expectedConfirmPosts = readOnly ? 1 : 2
    await page.route('**/api/v1/classes?**', (route) =>
      route.fulfill({
        status: 200,
        json: {
          items: [
            { id: classId, code: 'X-A', name: 'X A' },
            { id: otherClassId, code: 'X-B', name: 'X B' },
          ],
          pagination: { total: 2, limit: 100, offset: 0 },
        },
      }),
    )
    await page.route('**/api/v1/enrollments/class-status?**', async (route) => {
      const chosen = new URL(route.request().url()).searchParams.get('class_id')!
      classReads.push(chosen)
      if (cancelPending && confirmPosts === expectedConfirmPosts) {
        await pending
        return route.abort().catch(() => undefined)
      }
      const student = chosen === classId ? roster[0] : roster[1]
      return route.fulfill({
        status: 200,
        json: [
          {
            ...student,
            template_status:
              chosen === otherClassId && confirmPosts > 0 ? 'enrolled' : 'not_enrolled',
          },
        ],
      })
    })
    await page.route('**/api/v1/enrollments/captures/review', (route) => {
      reviewPosts += 1
      return route.fulfill({
        status: 200,
        json: {
          student_id: roster[1].id,
          review_token: 'synthetic-review',
          expires_at: '2026-12-01T00:10:00Z',
          accepted_frames: 4,
          rejected_frames: 0,
          template_count: 4,
          duplicate_warnings: [],
        },
      })
    })
    await page.route('**/api/v1/enrollments/captures/confirm', (route) => {
      confirmPosts += 1
      if (confirmPosts === 1) return route.abort('connectionreset')
      return route.fulfill({
        status: 409,
        json: {
          error: {
            code: 'enrollment_review_expired',
            message: 'Pemeriksaan kedaluwarsa.',
            details: [],
          },
        },
      })
    })

    await loginAsLaborant(page)
    await page.getByTestId('enrollment-link').click()
    await expect(page.getByTestId('enrollment-student-' + roster[0].id)).toBeVisible()
    const selector = page.getByLabel('Pilih kelas')
    await selector.selectOption(otherClassId)
    const selectedRow = page.getByTestId('enrollment-student-' + roster[1].id)
    await expect(selectedRow).toContainText('Belum terdaftar')
    await expect(page.getByTestId('enrollment-face-guidance')).toContainText('Wajah siap ditangkap')
    await page.getByTestId('enrollment-identity-confirmation').check()
    await page.getByTestId('start-enrollment-capture').click()
    const confirm = page.getByTestId('confirm-enrollment-captures')
    await expect(confirm).toBeVisible({ timeout: 12000 })
    await confirm.click()
    await expect(confirm).toHaveText('Coba lagi konfirmasi yang sama')
    const frameNavigations: string[] = []
    page.on('framenavigated', (frame) => {
      if (frame === page.mainFrame()) frameNavigations.push(frame.url())
    })
    const verify = page.getByTestId('verify-enrollment-status')
    if (readOnly) {
      await page.getByTestId('check-enrollment-confirmation-status').click()
      await expect(confirm).toHaveCount(0)
      await expect(verify).toBeVisible()
    } else {
      await confirm.click()
      await expect(verify).toBeVisible()
      await verify.click()
    }
    try {
      if (cancelPending) {
        await expect(verify).toHaveText('Memeriksa status…')
        await expect.poll(() => classReads.length).toBe(3)
      } else {
        await expect(page.getByTestId('enrollment-verification-result')).toContainText(
          'Acuan wajah aktif ditemukan untuk Synthetic Student Two',
        )
        await expect(selectedRow).toContainText('Terdaftar')
      }
      await expect(selector).toHaveValue(otherClassId)
      await expect(page.getByTestId('start-enrollment-capture')).toHaveCount(0)
      await page.getByRole('button', { name: 'Kembali ke daftar siswa' }).click()
    } finally {
      releasePending()
    }
    await expect(selectedRow).not.toHaveClass(/st-list__item--active/)
    await expect(page.getByTestId('start-enrollment-capture')).toHaveCount(0)
    expect(classReads).toEqual([classId, otherClassId, otherClassId])
    expect(frameNavigations).toEqual([])
    expect(reviewPosts).toBe(1)
    expect(confirmPosts).toBe(expectedConfirmPosts)
  })
}

test('laborant can cancel staged review without submitting activation', async ({
  page,
  baseURL,
}) => {
  await stubFallbackFirst(page)
  await stubLocalAgentPreview(page, baseURL)
  await stubEnrollmentRoster(page)
  let confirmRequests = 0
  await page.route('**/api/v1/enrollments/captures/review', (route) =>
    route.fulfill({
      status: 200,
      json: {
        student_id: roster[0].id,
        review_token: 'discarded-review-token',
        expires_at: '2026-12-01T00:10:00Z',
        accepted_frames: 3,
        rejected_frames: 1,
        template_count: 3,
        duplicate_warnings: [],
      },
    }),
  )
  await page.route('**/api/v1/enrollments/captures/confirm', async (route) => {
    confirmRequests += 1
    await route.abort()
  })

  await loginAsLaborant(page)
  await page.getByTestId('enrollment-link').click()
  await expect(page.getByTestId('enrollment-face-guidance')).toContainText('Wajah siap ditangkap')
  await page.getByTestId('enrollment-identity-confirmation').check()
  await page.getByTestId('start-enrollment-capture').click()
  await page.getByTestId('cancel-enrollment-review').click({ timeout: 12_000 })
  await expect(
    page.getByRole('status').filter({ hasText: 'Pemeriksaan dibatalkan.' }),
  ).toBeVisible()
  await expect(page.getByTestId(`enrollment-student-${roster[0].id}`)).toContainText(
    'Belum terdaftar',
  )
  await expect(page.getByTestId('confirm-enrollment-captures')).toHaveCount(0)
  await expect(page.getByTestId('start-enrollment-capture')).toBeDisabled()
  expect(confirmRequests).toBe(0)
})

test('laborant sees actionable quality feedback at the capture controls and can safely retry', async ({
  page,
  baseURL,
}) => {
  await stubFallbackFirst(page)
  await stubLocalAgentPreview(page, baseURL)
  await stubEnrollmentRoster(page)
  let confirmRequests = 0
  await page.route('**/api/v1/enrollments/captures/review', (route) =>
    route.fulfill({
      status: 422,
      json: {
        error: {
          code: 'insufficient_quality_captures',
          message:
            'Minimal tiga capture harus lolos pemeriksaan kualitas dan deteksi wajah. 2 dari 4 foto lolos.',
          details: [
            {
              field: 'Foto 2',
              code: 'lighting_too_dark',
              message: 'Wajah terlalu gelap. Tambah cahaya dari depan.',
            },
            {
              field: 'Foto 4',
              code: 'frame_blurry',
              message: 'Gambar kurang tajam. Tahan posisi dan periksa fokus.',
            },
          ],
        },
      },
    }),
  )
  await page.route('**/api/v1/enrollments/captures/confirm', async (route) => {
    confirmRequests += 1
    await route.abort()
  })

  await loginAsLaborant(page)
  await page.getByTestId('enrollment-link').click()
  await page.setViewportSize({ width: 390, height: 844 })
  const checkbox = page.getByTestId('enrollment-identity-confirmation')
  const start = page.getByTestId('start-enrollment-capture')
  const targetRow = page.getByTestId(`enrollment-student-${roster[0].id}`)
  await expect(page.getByTestId('enrollment-face-guidance')).toContainText('Wajah siap ditangkap')
  await checkbox.check()
  await start.click()

  const feedback = page
    .locator('.enrollment-view__capture-info')
    .getByTestId('enrollment-capture-error')
  await expect(feedback).toContainText('Minimal tiga capture', { timeout: 12_000 })
  await expect(feedback).toContainText('Belum ada acuan wajah yang disimpan')
  await expect(feedback).toContainText('Foto 2: Wajah terlalu gelap')
  await expect(feedback).toContainText('Foto 4: Gambar kurang tajam')
  await expect(feedback).toContainText('cahaya dari depan')
  await expect(feedback).toBeFocused()
  await expect(feedback).toBeInViewport()
  await expect(targetRow).toContainText('Belum terdaftar')
  await expect(page.getByTestId('confirm-enrollment-captures')).toHaveCount(0)
  expect(confirmRequests).toBe(0)
  await expect(start).toBeDisabled()
  await checkbox.check()
  await expect(start).toBeEnabled()
})

test('laborant can recover a failed active-template lookup without re-enrollment', async ({
  page,
}) => {
  await stubFallbackFirst(page)
  await stubEnrollmentRoster(page)
  await page.route('http://127.0.0.1:8765/**', (route) => route.abort())
  const studentId = roster[2].id
  const lookups: (string | null)[] = []
  const writes: string[] = []
  page.on('request', (request) => {
    if (request.method() === 'POST' && /captures|face-templates/.test(request.url())) {
      writes.push(request.url())
    }
  })
  await page.route('**/api/v1/face-templates?**', (route) => {
    lookups.push(new URL(route.request().url()).searchParams.get('student_id'))
    if (lookups.length === 1) return route.abort('connectionreset')
    return route.fulfill({
      json: {
        items: [{ id: 'synthetic-active-template', enrollment_batch_id: 'synthetic-batch' }],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    })
  })

  await loginAsLaborant(page)
  await page.getByTestId('enrollment-link').click()
  const student = page.getByTestId(`enrollment-student-${studentId}`)
  await student.getByRole('button', { name: 'Kelola Acuan' }).click()
  const revoke = page.getByTestId('revoke-enrollment-template')
  await expect(page.getByText('Acuan wajah aktif: belum tersedia')).toBeVisible()
  await expect(revoke).toBeDisabled()
  await page.getByTestId('retry-enrollment-templates').click()
  await expect(page.getByText('Acuan wajah aktif: 1')).toBeVisible()
  await expect(student.getByRole('button', { name: 'Dipilih ✓' })).toBeVisible()
  await expect(revoke).toBeEnabled()
  await page.getByTestId('add-reference').click()
  await expect(page.getByTestId('enrollment-identity-confirmation')).toBeVisible()
  await expect(revoke).toHaveCount(0)
  await page.getByTestId('add-reference').click()
  await expect(revoke).toBeEnabled()
  expect(lookups).toEqual([studentId, studentId])
  expect(writes).toEqual([])
})

test('laborant can revoke an active template before re-enrollment', async ({ page }) => {
  await stubFallbackFirst(page)
  const enrolledId = roster[2].id
  let status: 'enrolled' | 'needs_reenrollment' = 'enrolled'
  let revoked = false
  await page.route('**/api/v1/classes?**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: [
          {
            id: classId,
            code: 'X-A',
            name: 'Kelas X A',
            grade: 10,
            academic_year: '2026-2027',
            homeroom_teacher_id: null,
            is_active: true,
            created_at: '2026-10-01T00:00:00Z',
            updated_at: '2026-10-01T00:00:00Z',
          },
        ],
        pagination: { total: 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/enrollments/class-status?**', (route) =>
    route.fulfill({
      status: 200,
      json: roster.map((student) => ({
        ...student,
        template_status: student.id === enrolledId ? status : 'not_enrolled',
      })),
    }),
  )
  await page.route('**/api/v1/face-templates?**', (route) =>
    route.fulfill({
      status: 200,
      json: {
        items: revoked
          ? []
          : [
              {
                id: 'template-active-1',
                student_id: enrolledId,
                enrollment_batch_id: 'batch-enrollment-1',
                model_name: 'opencv-zoo-sface',
                model_version: 'model-v1',
                quality_metadata: {},
                created_at: '2026-10-01T00:00:00Z',
                revoked_at: null,
              },
            ],
        pagination: { total: revoked ? 0 : 1, limit: 100, offset: 0 },
      },
    }),
  )
  await page.route('**/api/v1/face-templates/template-active-1/revoke', async (route) => {
    status = 'needs_reenrollment'
    revoked = true
    await route.fulfill({
      status: 200,
      json: {
        student_id: enrolledId,
        enrollment_batch_id: 'batch-enrollment-1',
        revoked_templates: 4,
        revoked_at: '2026-10-01T00:00:00Z',
      },
    })
  })

  await loginAsLaborant(page)
  await page.getByTestId('enrollment-link').click()
  const enrolledStudent = page.getByTestId(`enrollment-student-${enrolledId}`)
  await enrolledStudent.getByRole('button', { name: 'Kelola Acuan' }).click()
  const revokeButton = page.getByTestId('revoke-enrollment-template')
  await expect(revokeButton).toBeEnabled()
  await revokeButton.click()
  await page.getByTestId('revoke-reason-input').fill('Kualitas tangkapan lama kurang baik')
  await page.getByTestId('confirm-revoke-template').click()
  await expect(enrolledStudent).toContainText('Perlu daftar ulang')
  await expect(page.locator('p.st-alert--success')).toContainText(
    'semua acuan wajah aktif sudah dicabut',
  )
  await expect(page.getByTestId('start-enrollment-capture')).toHaveText(
    'Ambil & periksa gambar baru',
  )
})

test('laborant can recover a failed roster load without switching classes', async ({ page }) => {
  await stubFallbackFirst(page)
  await page.route('http://127.0.0.1:8765/**', (route) => route.abort())
  const firstPage = Array.from({ length: 100 }, (_, index) => ({
    id: `fixture-class-${index + 1}`,
    code: `C${index + 1}`,
    name: `Kelas sintetis ${index + 1}`,
    academic_year: '2026-2027',
  }))
  const lastId = 'fixture-class-101'
  const offsets: number[] = []
  await page.route('**/api/v1/classes?**', (route) => {
    const offset = Number(new URL(route.request().url()).searchParams.get('offset'))
    offsets.push(offset)
    return route.fulfill({
      json: {
        items:
          offset === 0
            ? firstPage
            : [
                {
                  id: lastId,
                  code: 'C101',
                  name: 'Kelas sintetis 101',
                  academic_year: '2026-2027',
                },
              ],
        pagination: { total: 101, limit: 100, offset },
      },
    })
  })
  let lastClassReads = 0
  let writes = 0
  await page.route('**/api/v1/enrollments/captures/**', (route) => {
    writes += 1
    return route.abort()
  })
  await page.route('**/api/v1/enrollments/class-status?**', (route) => {
    const selected = new URL(route.request().url()).searchParams.get('class_id')
    if (selected !== lastId) return route.fulfill({ json: [] })
    if (++lastClassReads === 1) {
      return route.fulfill({
        status: 503,
        json: { error: { code: 'fixture_roster_unavailable', message: 'Gangguan sementara.' } },
      })
    }
    return route.fulfill({ json: [{ ...roster[0], template_status: 'not_enrolled' }] })
  })

  await loginAsLaborant(page)
  await page.getByTestId('enrollment-link').click()
  const classSelect = page.getByLabel('Pilih kelas', { exact: true })
  await expect(classSelect).toBeEnabled()
  await classSelect.selectOption(lastId)
  await expect(
    page.getByText('Gagal memuat siswa. Pilih Sinkron Master untuk mencoba lagi.'),
  ).toBeVisible()
  await expect(page.getByText('Belum ada siswa dalam kelas ini.')).toHaveCount(0)
  await page.getByTestId('sync-enrollment-master').click()
  await expect(classSelect).toHaveValue(lastId)
  await expect(page.getByTestId(`enrollment-student-${roster[0]!.id}`)).toBeVisible()
  await expect(page.getByTestId('enrollment-identity-confirmation')).not.toBeChecked()
  expect(offsets).toEqual([0, 100, 0, 100])
  expect(lastClassReads).toBe(2)
  expect(writes).toBe(0)
})

test.describe('enrollment from a phone-sized browser', () => {
  const phone = devices['Pixel 7']!
  test.use({
    viewport: phone.viewport,
    userAgent: phone.userAgent,
    isMobile: phone.isMobile,
    hasTouch: phone.hasTouch,
    deviceScaleFactor: phone.deviceScaleFactor,
  })

  test('camera permission retry stays keyboard-focused if permission is still denied', async ({
    page,
    baseURL,
  }) => {
    if (!baseURL) throw new Error('Missing local test app URL')
    const origin = 'https://presensi-phone-retry.test'
    await page.setViewportSize({ width: 390, height: 844 })
    await page.route(`${origin}/**`, async (route) => {
      const url = new URL(route.request().url())
      return route.fulfill({
        response: await route.fetch({ url: new URL(url.pathname + url.search, baseURL).href }),
      })
    })
    await page.addInitScript(() => {
      const state = { calls: 0, rejectRetry: () => {} }
      Object.defineProperty(window, 'syntheticCameraRetry', { value: state })
      Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
        configurable: true,
        value: () => {
          const denied = () => new DOMException('Synthetic permission denial', 'NotAllowedError')
          state.calls += 1
          if (state.calls === 1) return Promise.reject(denied())
          return new Promise((_resolve, reject) => {
            state.rejectRetry = () => reject(denied())
          })
        },
      })
    })
    await stubFallbackFirst(page)
    await stubEnrollmentRoster(page)
    const writes: string[] = []
    page.on('request', (request) => {
      if (request.method() === 'POST' && request.url().includes('/enrollments/captures/')) {
        writes.push(request.method())
      }
    })
    await loginAsLaborant(page, `${origin}/auth/login`)
    await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).press('Enter')
    await page.getByTestId('enrollment-link').press('Enter')
    await expect(page.getByTestId('enrollment-source-device')).toBeChecked()
    const guidance = page.getByTestId('enrollment-device-guidance')
    await expect(guidance).toContainText('Akses kamera belum diizinkan')
    await page.getByRole('button', { name: 'Muat ulang preview', exact: true }).press('Enter')
    const pending = page.getByRole('button', { name: 'Memuat ulang preview…' })
    await expect(pending).toBeFocused()
    await expect(pending).toHaveAttribute('aria-disabled', 'true')
    await expect(guidance).toContainText('Jika browser meminta izin kamera')
    await page.keyboard.press('Enter')
    expect(
      await page.evaluate(
        () =>
          (window as unknown as { syntheticCameraRetry: { calls: number } }).syntheticCameraRetry
            .calls,
      ),
    ).toBe(2)
    await page.evaluate(() =>
      (
        window as unknown as { syntheticCameraRetry: { rejectRetry: () => void } }
      ).syntheticCameraRetry.rejectRetry(),
    )
    await expect(
      page.getByRole('button', { name: 'Muat ulang preview', exact: true }),
    ).toBeFocused()
    await expect(guidance).toContainText('Akses kamera belum diizinkan')
    await expect(page.getByTestId('start-enrollment-capture')).toBeDisabled()
    expect(writes).toEqual([])
  })

  test('a busy phone camera can restart preview without writing enrollment', async ({
    page,
    baseURL,
  }) => {
    if (!baseURL) throw new Error('Missing local test app URL')
    const origin = 'https://presensi-phone-busy.test'
    await page.route(`${origin}/**`, async (route) => {
      const url = new URL(route.request().url())
      return route.fulfill({
        response: await route.fetch({ url: new URL(url.pathname + url.search, baseURL).href }),
      })
    })
    await page.addInitScript(() => {
      let requests = 0
      Object.defineProperty(navigator.mediaDevices, 'getUserMedia', {
        configurable: true,
        value: async () => {
          if (++requests === 1) throw new DOMException('Synthetic busy camera', 'NotReadableError')
          const canvas = document.createElement('canvas')
          canvas.width = 320
          canvas.height = 240
          const context = canvas.getContext('2d')!
          const stream = canvas.captureStream(8)
          let tick = 0
          const timer = setInterval(() => {
            if (stream.getTracks().every((track) => track.readyState === 'ended')) {
              clearInterval(timer)
              return
            }
            context.fillStyle = `rgb(${(++tick * 13) % 255}, 80, 150)`
            context.fillRect(0, 0, canvas.width, canvas.height)
          }, 100)
          return stream
        },
      })
    })
    await stubFallbackFirst(page)
    await stubEnrollmentRoster(page)
    const forbiddenRequests: string[] = []
    page.on('request', (request) => {
      const url = new URL(request.url())
      if (
        url.origin === 'http://127.0.0.1:8765' ||
        (url.pathname.startsWith('/api/v1/enrollments/') &&
          !['GET', 'HEAD', 'OPTIONS'].includes(request.method()))
      ) {
        forbiddenRequests.push(`${request.method()} ${url.pathname}`)
      }
    })
    await loginAsLaborant(page, `${origin}/auth/login`)
    await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).click()
    await page.getByTestId('enrollment-link').click()
    const guidance = page.getByTestId('enrollment-device-guidance')
    await expect(page.getByTestId('enrollment-source-lab')).toHaveCount(0)
    await expect(page.getByTestId('enrollment-source-device')).toBeChecked()
    await expect(guidance).toContainText(
      'Tutup aplikasi atau tab yang memakai kamera, lalu muat ulang preview.',
    )
    await expect(guidance).not.toContainText('Jika ini kamera lab')
    await expect(page.getByTestId('start-enrollment-capture')).toBeDisabled()
    const retry = page.getByRole('button', { name: 'Muat ulang preview', exact: true })
    await retry.click()
    await expect(retry).toHaveCount(0)
    await expect(page.getByTestId('enrollment-camera')).toHaveJSProperty('videoWidth', 320)
    await expect(guidance).not.toContainText('Kamera sedang dipakai')
    await expect(page.getByTestId('enrollment-identity-confirmation')).not.toBeChecked()
    expect(forbiddenRequests).toEqual([])
    // Drain late WASM asset proxy requests before Playwright tears down the page.
    await page.unrouteAll({ behavior: 'wait' })
  })

  test('uses a device stream on an HTTPS origin with no loopback agent request', async ({
    page,
    baseURL,
  }) => {
    if (!baseURL) throw new Error('Missing local test app URL')
    await page.setViewportSize({ width: 390, height: 844 })
    const origin = 'https://presensi-phone.test'
    // Serve exact app resources through Playwright under a secure,
    // non-loopback URL. This deliberately does not certify deployment TLS.
    await page.route(`${origin}/**`, async (route) => {
      const path = new URL(route.request().url())
      const response = await route.fetch({
        url: new URL(path.pathname + path.search, baseURL).href,
      })
      return route.fulfill({ response })
    })
    const agentRequests: string[] = []
    await page.route('http://127.0.0.1:8765/**', (route) => {
      agentRequests.push(new URL(route.request().url()).pathname)
      return route.abort()
    })
    await page.addInitScript(() => {
      const devices = navigator.mediaDevices
      if (!devices) return
      Object.defineProperty(devices, 'getUserMedia', {
        configurable: true,
        value: async (constraints: MediaStreamConstraints) => {
          if (
            constraints.audio !== false ||
            typeof constraints.video !== 'object' ||
            constraints.video.facingMode !== 'user'
          ) {
            throw new Error('Enrollment should request a front-facing camera without audio')
          }
          const canvas = document.createElement('canvas')
          canvas.width = 320
          canvas.height = 480
          const context = canvas.getContext('2d')!
          const stream = canvas.captureStream(8)
          let tick = 0
          const draw = () => {
            context.fillStyle = `rgb(${(++tick * 13) % 255}, 80, 150)`
            context.fillRect(0, 0, canvas.width, canvas.height)
          }
          draw()
          const timer = setInterval(() => {
            if (stream.getTracks().every((track) => track.readyState === 'ended')) {
              clearInterval(timer)
            } else draw()
          }, 100)
          return stream
        },
      })
    })
    await stubFallbackFirst(page)
    await stubEnrollmentRoster(page)
    let reviews = 0
    let saves = 0
    await page.route('**/api/v1/enrollments/captures/review', async (route) => {
      const { form, bytes } = await capturedForm(route.request())
      expect(form.get('student_id')).toBe(roster[0]!.id)
      expect(new Set(bytes).size).toBe(4)
      reviews += 1
      return route.fulfill({
        json: {
          student_id: roster[0]!.id,
          review_token: 'synthetic-phone-review',
          expires_at: new Date(Date.now() + 60_000).toISOString(),
          accepted_frames: 4,
          rejected_frames: 0,
          template_count: 4,
          duplicate_warnings: [],
        },
      })
    })
    await page.route('**/api/v1/enrollments/captures/confirm', async (route) => {
      const { form, bytes } = await capturedForm(route.request())
      expect(form.get('student_id')).toBe(roster[0]!.id)
      expect(form.get('review_token')).toBe('synthetic-phone-review')
      expect(form.get('confirmed')).toBe('true')
      expect(bytes).toHaveLength(4)
      saves += 1
      return route.fulfill({
        json: {
          student_id: roster[0]!.id,
          enrollment_batch_id: 'batch-phone-fixture',
          template_status: 'enrolled',
          confirmation_required: false,
          accepted_frames: 4,
          rejected_frames: 0,
          template_count: 4,
          duplicate_warnings: [],
        },
      })
    })
    await loginAsLaborant(page, `${origin}/auth/login`)
    expect(await page.evaluate(() => isSecureContext)).toBe(true)
    await page.getByRole('button', { name: 'Buka atau ciutkan navigasi' }).click()
    await page.getByTestId('enrollment-link').click()
    await expect(page.getByTestId('enrollment-source-lab')).toHaveCount(0)
    await expect(page.getByTestId('enrollment-source-device')).toBeChecked()
    const video = page.getByTestId('enrollment-camera')
    await expect(video).toBeVisible()
    await expect(video).toHaveJSProperty('videoWidth', 320)
    await expect(video).toHaveCSS('object-fit', 'contain')
    const bounds = await video.boundingBox()
    expect(bounds!.height / bounds!.width).toBeCloseTo(1.5, 1)
    const guidance = await page.getByTestId('enrollment-device-guidance').boundingBox()
    expect(guidance!.y).toBeGreaterThanOrEqual(bounds!.y + bounds!.height - 1)
    await page.getByTestId('enrollment-identity-confirmation').check()
    await page.getByTestId('start-enrollment-capture').click()
    await expect(page.getByTestId('enrollment-review')).toBeVisible({ timeout: 12_000 })
    expect(reviews).toBe(1)
    expect(saves).toBe(0)
    await page.getByTestId('confirm-enrollment-captures').click()
    await expect(page.getByTestId('continue-enrollment')).toBeVisible()
    expect(saves).toBe(1)
    expect(agentRequests).toEqual([])
  })
})

test('stalled confirmation response body requires an explicit same-batch retry', async ({
  page,
  baseURL,
}) => {
  // This test deliberately imports the dev-only client module to shorten
  // the transport timeout, and uses an ephemeral cross-origin HTTP fixture.
  // CI runs it separately in dev mode; do not relax the production CSP.
  test.skip(
    process.env.PRESENSI_E2E_PRODUCTION_CSP === '1',
    'requires the dev client timeout override and ephemeral HTTP fixture',
  )
  if (!baseURL) throw new Error('Missing local app URL')
  let partialResponses = 0
  let partialCloses = 0
  const server = createServer((request, response) => {
    const headers = {
      'Access-Control-Allow-Origin': new URL(baseURL).origin,
      'Access-Control-Allow-Credentials': 'true',
      'Access-Control-Allow-Headers': 'Authorization, Content-Type',
      'Access-Control-Allow-Methods': 'POST, OPTIONS',
    }
    if (request.method === 'OPTIONS') {
      response.writeHead(204, headers).end()
      return
    }
    request.resume()
    request.on('end', () => {
      partialResponses += 1
      response.on('close', () => {
        partialCloses += 1
      })
      response.writeHead(201, { ...headers, 'Content-Type': 'application/json' })
      response.flushHeaders()
      response.write('{')
      // Keep the real HTTP body open until the browser cancels it.
    })
  })
  await new Promise<void>((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('Test server address unavailable')
  try {
    await stubFallbackFirst(page)
    await stubLocalAgentPreview(page, baseURL)
    await stubEnrollmentRoster(page)
    let reviewBytes: string[] = []
    let confirmPosts = 0
    let persistedBatches = 0
    const receipt = 'synthetic-stalled-response-receipt'
    const student = roster[0]!.id
    await page.route('**/api/v1/enrollments/captures/review', async (route) => {
      const { bytes } = await capturedForm(route.request())
      reviewBytes = bytes
      await route.fulfill({
        json: {
          student_id: student,
          review_token: receipt,
          expires_at: new Date(Date.now() + 600_000).toISOString(),
          accepted_frames: 4,
          rejected_frames: 0,
          template_count: 4,
          duplicate_warnings: [],
        },
      })
    })
    await page.route('**/api/v1/enrollments/captures/confirm', async (route) => {
      const { form, bytes } = await capturedForm(route.request())
      expect(form.get('student_id')).toBe(student)
      expect(form.get('review_token')).toBe(receipt)
      expect(bytes).toEqual(reviewBytes)
      if (++confirmPosts === 1) {
        persistedBatches += 1
        return route.continue({ url: `http://127.0.0.1:${address.port}/synthetic-body` })
      }
      return route.fulfill({
        status: 201,
        json: {
          student_id: student,
          enrollment_batch_id: 'synthetic-stalled-batch',
          template_status: 'enrolled',
          confirmation_required: false,
          accepted_frames: 4,
          rejected_frames: 0,
          template_count: 4,
          duplicate_warnings: [],
        },
      })
    })
    await loginAsLaborant(page)
    await page.getByTestId('enrollment-link').click()
    await expect(page.getByTestId('enrollment-lab-stream')).toBeVisible()
    await page.getByTestId('enrollment-identity-confirmation').check()
    await page.getByTestId('start-enrollment-capture').click()
    await expect(page.getByTestId('enrollment-review')).toBeVisible({ timeout: 12_000 })
    await page.evaluate(async (modulePath) => {
      const client = await import(modulePath)
      client.apiTimeout.milliseconds = 1500
    }, '/src/api/client.ts')
    const confirm = page.getByTestId('confirm-enrollment-captures')
    await confirm.click()
    await expect.poll(() => partialResponses).toBe(1)
    await expect(confirm).toHaveText('Coba lagi konfirmasi yang sama')
    await expect.poll(() => partialCloses).toBe(1)
    expect(confirmPosts).toBe(1)
    await confirm.click()
    await expect(page.getByTestId('continue-enrollment')).toBeVisible()
    expect(confirmPosts).toBe(2)
    expect(persistedBatches).toBe(1)
  } finally {
    server.closeAllConnections()
    await new Promise<void>((resolve) => server.close(() => resolve()))
  }
})
