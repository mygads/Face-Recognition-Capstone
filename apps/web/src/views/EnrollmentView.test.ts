import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import FaceOverlay from '../components/FaceOverlay.vue'
import EnrollmentView from './EnrollmentView.vue'

const api = vi.hoisted(() => ({
  listClasses: vi.fn(),
  listClassEnrollmentStatus: vi.fn(),
  listFaceTemplates: vi.fn(),
  revokeFaceTemplate: vi.fn(),
  reviewEnrollmentCaptures: vi.fn(),
  confirmEnrollmentCaptures: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class extends Error {
    code?: string
    details?: { field: string; message: string }[]
    constructor(
      readonly status?: number,
      code?: string,
      message?: string,
    ) {
      super(message)
      if (code !== undefined) this.code = code
    }
  },
  ...api,
}))

const enrolledStudent = {
  id: 'student-enrolled',
  student_number: '2403',
  full_name: 'Tio Mahendra',
  template_status: 'enrolled',
}
const pendingStudent = {
  id: 'student-pending',
  student_number: '2407',
  full_name: 'Sinta Aulia',
  template_status: 'not_enrolled',
}

const reviewResult = {
  student_id: pendingStudent.id,
  review_token: 'synthetic-review-token',
  expires_at: '2026-12-01T00:10:00Z',
  accepted_frames: 3,
  rejected_frames: 1,
  template_count: 3,
  duplicate_warnings: [],
}

const savedResult = {
  student_id: pendingStudent.id,
  enrollment_batch_id: 'batch-1',
  template_status: 'enrolled',
  accepted_frames: 3,
  rejected_frames: 1,
  template_count: 3,
  duplicate_warnings: [],
  confirmation_required: false,
}

async function takeCaptures(wrapper: ReturnType<typeof mountView>): Promise<void> {
  await flushPromises()
  await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
  await wrapper.get('[data-testid="start-enrollment-capture"]').trigger('click')
  await vi.advanceTimersByTimeAsync(7000)
  await flushPromises()
}

function mountView(frameSequences?: (string | null)[]) {
  let previewSessionCounter = 0
  let frameRequestCounter = 0
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/v1/session') && init?.method === 'POST') {
        return {
          ok: true,
          status: 201,
          json: async () => ({
            preview_token: `synthetic-preview-token-${++previewSessionCounter}`,
          }),
        } as Response
      }
      if (url.endsWith('/v1/session') && init?.method === 'DELETE') {
        return { ok: true, status: 200, json: async () => ({ closed: true }) } as Response
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            camera_open: true,
            camera_observation: {
              state: 'ready',
              message: 'Frame siap diperiksa.',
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
          }),
        } as Response
      }
      if (url.endsWith('/v1/frame.jpg')) {
        const frameIndex = frameRequestCounter++
        const header = frameSequences ? frameSequences[frameIndex] : String(frameIndex + 1)
        return {
          ok: true,
          status: 200,
          headers: new Headers(header ? { 'X-Presensi-Frame-Sequence': header } : undefined),
          blob: async () => new Blob(['synthetic-frame'], { type: 'image/jpeg' }),
        } as Response
      }
      return { ok: false, status: 404 } as Response
    }),
  )
  const pinia = createPinia()
  useAuthStore(pinia).$patch({ accessToken: 'synthetic-token', expiresAt: Date.now() + 60_000 })
  return mount(EnrollmentView, {
    global: {
      plugins: [pinia],
      stubs: { UiPageHeader: { template: '<div><slot name="actions" /><slot /></div>' } },
    },
  })
}

describe('enrollment revoke dialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([enrolledStudent, pendingStudent])
    api.listFaceTemplates.mockResolvedValue(
      ['template-1', 'template-2', 'template-3', 'template-4'].map((id) => ({
        id,
        enrollment_batch_id: 'batch-1',
      })),
    )
    api.revokeFaceTemplate.mockResolvedValue({ id: 'template-1' })
  })

  it.each(['success', 'failure'] as const)(
    'keeps the selected class when a previous roster resolves with %s out of order',
    async (lateOutcome) => {
      api.listClasses.mockResolvedValueOnce({
        items: [
          { id: 'class-1', code: 'A', name: 'Kelas A' },
          { id: 'class-2', code: 'B', name: 'Kelas B' },
        ],
      })
      let resolvePrevious!: (students: (typeof pendingStudent)[]) => void
      let rejectPrevious!: (error: Error) => void
      api.listClassEnrollmentStatus.mockImplementation((classId: string) =>
        classId === 'class-1'
          ? new Promise<(typeof pendingStudent)[]>((resolve, reject) => {
              resolvePrevious = resolve
              rejectPrevious = reject
            })
          : Promise.resolve([pendingStudent]),
      )
      const wrapper = mountView()
      try {
        await flushPromises()
        expect(api.listClassEnrollmentStatus).toHaveBeenCalledWith('class-1')
        // Drive the change event directly to exercise overlapping loads even
        // while the ordinary class selector is disabled by its loading guard.
        const select = wrapper.get<HTMLSelectElement>('select[aria-label="Pilih kelas"]')
        select.element.value = 'class-2'
        select.element.dispatchEvent(new Event('change', { bubbles: true }))
        await flushPromises()
        expect(api.listClassEnrollmentStatus).toHaveBeenCalledWith('class-2')
        expect(wrapper.find('[data-testid="enrollment-student-student-pending"]').exists()).toBe(
          true,
        )
        if (lateOutcome === 'success') resolvePrevious([enrolledStudent])
        else rejectPrevious(new Error('Kelas A tidak tersedia'))
        await flushPromises()
        expect(select.element.value).toBe('class-2')
        expect(wrapper.find('[data-testid="enrollment-student-student-pending"]').exists()).toBe(
          true,
        )
        expect(wrapper.find('[data-testid="enrollment-student-student-enrolled"]').exists()).toBe(
          false,
        )
        expect(wrapper.text()).not.toContain('Kelas A tidak tersedia')
      } finally {
        wrapper.unmount()
        api.listClassEnrollmentStatus.mockReset()
      }
    },
  )

  it('distinguishes an empty class from a search without matches', async () => {
    api.listClassEnrollmentStatus.mockResolvedValueOnce([])
    const wrapper = mountView()
    await flushPromises()
    expect(wrapper.text()).toContain('Belum ada siswa dalam kelas ini.')
    await wrapper.get('input[aria-label="Cari siswa"]').setValue('nama tidak ada')
    await flushPromises()
    expect(wrapper.text()).toContain('Tidak ada siswa yang cocok.')
    wrapper.unmount()
  })

  it('membuka dialog konfirmasi kritis dan memvalidasi alasan', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.find('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
    await flushPromises()

    const opener = wrapper.find('[data-testid="revoke-enrollment-template"]')
    expect(opener.exists()).toBe(true)
    await opener.trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="revoke-identity"]').text()).toContain('Tio Mahendra')
    const confirm = wrapper.find('[data-testid="confirm-revoke-template"]')
    expect(confirm.attributes('disabled')).toBeDefined()

    await wrapper.find('[data-testid="revoke-reason-input"]').setValue('kurang')
    expect(
      wrapper.find('[data-testid="confirm-revoke-template"]').attributes('disabled'),
    ).toBeDefined()

    await wrapper
      .find('[data-testid="revoke-reason-input"]')
      .setValue('  Kualitas tangkapan lama buruk dan sering galat  ')
    expect(
      wrapper.find('[data-testid="confirm-revoke-template"]').attributes('disabled'),
    ).toBeUndefined()

    api.listFaceTemplates.mockResolvedValueOnce([])
    api.listClassEnrollmentStatus.mockResolvedValueOnce([
      { ...enrolledStudent, template_status: 'needs_reenrollment' },
      pendingStudent,
    ])
    await wrapper.find('[data-testid="confirm-revoke-template"]').trigger('click')
    await flushPromises()

    expect(api.revokeFaceTemplate).toHaveBeenCalledTimes(1)
    expect(api.revokeFaceTemplate).toHaveBeenCalledWith(
      'template-1',
      'Kualitas tangkapan lama buruk dan sering galat',
    )
    expect(wrapper.find('[data-testid="revoke-identity"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('semua acuan wajah aktif sudah dicabut')
  })

  it('menyegarkan status dan menutup dialog jika acuan sudah dicabut di server', async () => {
    const wrapper = mountView()
    await flushPromises()

    await wrapper.find('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="revoke-enrollment-template"]').trigger('click')
    await wrapper
      .find('[data-testid="revoke-reason-input"]')
      .setValue('Acuan lama perlu disegarkan')

    api.revokeFaceTemplate.mockRejectedValueOnce(
      new ApiError(409, 'face_template_already_revoked', 'Template sudah dicabut.'),
    )
    api.listClassEnrollmentStatus.mockResolvedValueOnce([
      { ...enrolledStudent, template_status: 'needs_reenrollment' },
      pendingStudent,
    ])
    api.listFaceTemplates.mockResolvedValueOnce([])
    await wrapper.find('[data-testid="confirm-revoke-template"]').trigger('click')
    await flushPromises()

    expect(api.revokeFaceTemplate).toHaveBeenCalledTimes(1)
    expect(api.listFaceTemplates).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[data-testid="revoke-identity"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="confirm-revoke-template"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('acuan wajah sudah dicabut sebelumnya. Status diperbarui.')
    expect(wrapper.text()).toContain('Perlu daftar ulang')
  })
})

describe('enrollment camera source', () => {
  it('menyiapkan preview lab saat siswa terdaftar dipilih', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([enrolledStudent])
    const wrapper = mountView()
    try {
      await flushPromises()

      await wrapper.find('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
      await flushPromises()

      expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="enrollment-lab-stream"]').attributes('src')).toContain(
        'localhost:8765/v1/stream',
      )
    } finally {
      wrapper.unmount()
    }
  })

  it('memproses stream MJPEG AI_EDGE dengan mesh lokal meski img belum complete', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])

    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    vi.stubGlobal(
      'createImageBitmap',
      vi.fn(async () => ({ width: 640, height: 480, close: vi.fn() })),
    )
    class FakeWorker {
      private handlers = new Map<string, ((event: MessageEvent) => void)[]>()
      addEventListener(type: string, handler: (event: MessageEvent) => void): void {
        this.handlers.set(type, [...(this.handlers.get(type) ?? []), handler])
      }
      postMessage(message: { type: string }): void {
        const data =
          message.type === 'initialize'
            ? { type: 'ready', delegate: 'CPU' }
            : {
                type: 'result',
                delegate: 'CPU',
                width: 640,
                height: 480,
                inferenceMs: 4,
                faces: [
                  {
                    x: 0.2,
                    y: 0.1,
                    width: 0.6,
                    height: 0.75,
                    landmarks: Array.from({ length: 478 }, () => [0.5, 0.5]),
                  },
                ],
              }
        queueMicrotask(() => {
          for (const handler of this.handlers.get('message') ?? []) {
            handler({ data } as MessageEvent)
          }
        })
      }
      terminate(): void {}
    }
    vi.stubGlobal('Worker', FakeWorker)
    const wrapper = mountView()
    try {
      await flushPromises()
      expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(true)
      expect(wrapper.get('[data-testid="enrollment-lab-stream"]').classes()).toContain(
        'enrollment-view__camera--mirror',
      )
      const image = wrapper.get('[data-testid="enrollment-lab-stream"]').element as HTMLImageElement
      expect(image.crossOrigin).toBe('anonymous')
      Object.defineProperties(image, {
        complete: { configurable: true, value: false },
        naturalWidth: { configurable: true, value: 640 },
        naturalHeight: { configurable: true, value: 480 },
      })
      await wrapper.get('[data-testid="enrollment-lab-stream"]').trigger('load')
      await new Promise((resolve) => setTimeout(resolve, 80))
      await flushPromises()

      expect(wrapper.get('[data-testid="enrollment-face-guidance"]').text()).toContain(
        'Wajah siap ditangkap',
      )
      expect(wrapper.get('[data-testid="enrollment-lab-mesh-status"]').text()).toContain(
        'Mesh aktif · 478 titik',
      )
      expect(wrapper.find('.enrollment-view__face-overlay').exists()).toBe(true)
      expect(wrapper.findComponent(FaceOverlay).props('fit')).toBe('cover')
      expect(wrapper.findComponent(FaceOverlay).props('mirrored')).toBe(true)
      expect(wrapper.findComponent(FaceOverlay).props('label')).toBe('Wajah yang dipindai')
      expect(wrapper.get('.enrollment-view__camera-frame').attributes('style')).toBeUndefined()
      expect(wrapper.findAll('.face-overlay__skeleton')).toHaveLength(0)
      expect(wrapper.findAll('.face-overlay__point')).toHaveLength(0)
      expect(wrapper.findAll('.enrollment-view__face-overlay rect')).toHaveLength(0)
      expect(wrapper.text()).not.toContain('Sejajarkan wajah')
      expect(wrapper.find('[data-testid="enrollment-identity-check"]').exists()).toBe(true)
      expect(
        (wrapper.get('[data-testid="start-enrollment-capture"]').element as HTMLButtonElement)
          .disabled,
      ).toBe(true)
      await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
      expect(
        (wrapper.get('[data-testid="start-enrollment-capture"]').element as HTMLButtonElement)
          .disabled,
      ).toBe(false)
    } finally {
      wrapper.unmount()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it('opsi kamera lab menampilkan stream agent tanpa teks bantuan yang mengubah layout', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])
    const wrapper = mountView()
    await flushPromises()
    await wrapper.find('[data-testid="enrollment-select-student-pending"]').trigger('click')
    await flushPromises()
    await wrapper.find('[data-testid="enrollment-source-lab"]').setValue('lab')
    expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('Satu kamera satu pemilik')
    expect(wrapper.get('.enrollment-view__source-toggle').classes()).toContain(
      'enrollment-view__source-toggle',
    )
    wrapper.unmount()
  })

  it('memperbarui sesi AI_EDGE saat stream gagal lalu menyambungkannya kembali', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])
    const wrapper = mountView()
    try {
      await flushPromises()
      const firstStream = wrapper.get('[data-testid="enrollment-lab-stream"]')
      const firstUrl = firstStream.attributes('src')

      await firstStream.trigger('error')
      expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(false)

      await wrapper.get('[data-testid="retry-lab-stream"]').trigger('click')
      await flushPromises()

      const reconnectedStream = wrapper.get('[data-testid="enrollment-lab-stream"]')
      expect(reconnectedStream.attributes('src')).not.toBe(firstUrl)
      expect(reconnectedStream.attributes('src')).toContain('synthetic-preview-token-2')
    } finally {
      wrapper.unmount()
    }
  })

  it('terus menyambungkan ulang stream AI_EDGE setelah lebih dari tiga kegagalan', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])
    const wrapper = mountView()
    try {
      await flushPromises()
      vi.useFakeTimers()

      const retryDelays = [500, 1000, 2000, 4000]
      for (const retryDelay of retryDelays) {
        await wrapper.get('[data-testid="enrollment-lab-stream"]').trigger('error')
        expect(wrapper.find('[data-testid="enrollment-lab-retry-status"]').exists()).toBe(true)
        await vi.advanceTimersByTimeAsync(retryDelay)
        await flushPromises()
      }

      expect(wrapper.get('[data-testid="enrollment-lab-stream"]').attributes('src')).toContain(
        'synthetic-preview-token-5',
      )
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('membuka webcam browser sendiri dan menggambar mesh tanpa kotak wajah', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])

    const originalMediaDevices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const originalSecureContext = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
    const stopTrack = vi.fn()
    const fakeStream = {
      getTracks: () => [{ stop: stopTrack }],
    } as unknown as MediaStream
    const getUserMedia = vi.fn(async () => fakeStream)
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    vi.stubGlobal(
      'createImageBitmap',
      vi.fn(async () => ({ close: vi.fn() })),
    )

    class FakeWorker {
      private handlers = new Map<string, ((event: MessageEvent) => void)[]>()
      addEventListener(type: string, handler: (event: MessageEvent) => void): void {
        this.handlers.set(type, [...(this.handlers.get(type) ?? []), handler])
      }
      postMessage(message: { type: string }): void {
        const data =
          message.type === 'initialize'
            ? { type: 'ready', delegate: 'CPU' }
            : {
                type: 'result',
                delegate: 'CPU',
                width: 640,
                height: 480,
                inferenceMs: 4,
                faces: [
                  {
                    x: 0.2,
                    y: 0.1,
                    width: 0.6,
                    height: 0.75,
                    landmarks: Array.from({ length: 478 }, () => [0.5, 0.5]),
                  },
                ],
              }
        queueMicrotask(() => {
          for (const handler of this.handlers.get('message') ?? []) {
            handler({ data } as MessageEvent)
          }
        })
      }
      terminate(): void {}
    }
    vi.stubGlobal('Worker', FakeWorker)

    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.find('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      const video = wrapper.get('[data-testid="enrollment-camera"]').element as HTMLVideoElement
      expect(wrapper.get('[data-testid="enrollment-camera"]').classes()).toContain(
        'enrollment-view__camera--mirror',
      )
      Object.defineProperties(video, {
        readyState: { configurable: true, value: 2 },
        videoWidth: { configurable: true, value: 640 },
        videoHeight: { configurable: true, value: 480 },
      })
      await new Promise((resolve) => setTimeout(resolve, 80))
      await flushPromises()

      expect(getUserMedia).toHaveBeenCalledOnce()
      expect(getUserMedia).toHaveBeenCalledWith(
        expect.objectContaining({
          video: expect.objectContaining({
            width: { ideal: 640 },
            height: { ideal: 480 },
            aspectRatio: { ideal: 4 / 3 },
          }),
        }),
      )
      expect((video.srcObject as MediaStream).getTracks()).toHaveLength(1)
      expect(wrapper.get('[data-testid="enrollment-device-guidance"]').text()).toContain(
        'Wajah terdeteksi',
      )
      expect(wrapper.find('.enrollment-view__face-overlay').exists()).toBe(true)
      expect(wrapper.findComponent(FaceOverlay).props('mirrored')).toBe(true)
      expect(wrapper.findComponent(FaceOverlay).props('label')).toBe('Wajah yang dipindai')
      expect(wrapper.findAll('.enrollment-view__face-overlay rect')).toHaveLength(0)
    } finally {
      wrapper.unmount()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
      if (originalMediaDevices) {
        Object.defineProperty(navigator, 'mediaDevices', originalMediaDevices)
      } else {
        Reflect.deleteProperty(navigator, 'mediaDevices')
      }
      if (originalSecureContext) {
        Object.defineProperty(window, 'isSecureContext', originalSecureContext)
      } else {
        Reflect.deleteProperty(window, 'isSecureContext')
      }
    }
  })

  it('menjelaskan saat webcam perangkat sedang dipakai AI_EDGE atau aplikasi lain', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])

    const originalMediaDevices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const originalSecureContext = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
    const getUserMedia = vi.fn(async () => {
      throw new DOMException('Camera is busy', 'NotReadableError')
    })
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })

    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.find('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()

      expect(getUserMedia).toHaveBeenCalledOnce()
      expect(wrapper.get('[data-testid="enrollment-device-guidance"]').text()).toContain(
        'Kamera sedang dipakai aplikasi lain',
      )
      expect(wrapper.get('[data-testid="enrollment-device-guidance"]').text()).toContain(
        'Kamera lab via AI_EDGE',
      )
    } finally {
      wrapper.unmount()
      if (originalMediaDevices) {
        Object.defineProperty(navigator, 'mediaDevices', originalMediaDevices)
      } else {
        Reflect.deleteProperty(navigator, 'mediaDevices')
      }
      if (originalSecureContext) {
        Object.defineProperty(window, 'isSecureContext', originalSecureContext)
      } else {
        Reflect.deleteProperty(window, 'isSecureContext')
      }
    }
  })
})

describe('enrollment capture progress', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'XII-RPL-1',
          name: 'Kelas XII RPL 1',
          academic_year: '2026-2027',
          grade: 12,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])
    api.listFaceTemplates.mockResolvedValue([])
  })

  it('shows an honest indeterminate state while Core API processes the four-frame batch', async () => {
    api.reviewEnrollmentCaptures.mockImplementation(() => new Promise(() => undefined))
    vi.useFakeTimers()
    const wrapper = mountView()

    try {
      await flushPromises()
      expect(
        (wrapper.get('[data-testid="start-enrollment-capture"]').element as HTMLButtonElement)
          .disabled,
      ).toBe(true)
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
      await wrapper.get('[data-testid="start-enrollment-capture"]').trigger('click')
      await vi.advanceTimersByTimeAsync(7000)
      await flushPromises()

      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(wrapper.get('[data-testid="enrollment-processing-status"]').text()).toContain(
        'Mengirim dan memeriksa 4 gambar',
      )
      const progress = wrapper.get('[role="progressbar"]')
      expect(progress.attributes('aria-busy')).toBe('true')
      expect(progress.attributes('aria-valuenow')).toBeUndefined()
      expect(progress.find('span').classes()).toContain('enrollment-view__progress--indeterminate')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it('reviews without saving, freezes the target, and confirms exactly once before advancing', async () => {
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    let resolveConfirm!: (value: typeof savedResult) => void
    api.confirmEnrollmentCaptures.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveConfirm = resolve
        }),
    )
    vi.useFakeTimers()
    const wrapper = mountView()

    try {
      await flushPromises()
      const notice = wrapper.get('[data-testid="enrollment-save-notice"]')
      expect(notice.text()).toContain('Pemeriksaan tidak menyimpan acuan')
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
      await takeCaptures(wrapper)

      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
      expect(wrapper.get('[data-testid="enrollment-review"]').text()).toContain(
        '3 dari 4 gambar diterima, 1 tidak digunakan',
      )
      expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
        'Belum terdaftar',
      )
      expect(wrapper.get('select[aria-label="Pilih kelas"]').attributes('disabled')).toBeDefined()
      expect(
        wrapper.get('[data-testid="enrollment-select-student-pending"]').attributes('disabled'),
      ).toBeDefined()
      expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="continue-enrollment"]').exists()).toBe(false)
      const confirmButton = wrapper.get('[data-testid="confirm-enrollment-captures"]')
      await Promise.all([confirmButton.trigger('click'), confirmButton.trigger('click')])
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledWith(
        pendingStudent.id,
        api.reviewEnrollmentCaptures.mock.calls[0]?.[1],
        reviewResult.review_token,
      )
      expect(wrapper.find('[data-testid="cancel-enrollment-review"]').exists()).toBe(false)
      expect(wrapper.get('[data-testid="enrollment-processing-status"]').text()).toContain(
        'Menyimpan',
      )
      expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
        'Belum terdaftar',
      )

      resolveConfirm(savedResult)
      await flushPromises()
      expect(wrapper.text()).toContain('3 acuan wajah berhasil disimpan untuk siswa ini')
      expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
        'Terdaftar',
      )
      expect(wrapper.get('[data-testid="continue-enrollment"]').text()).toBe('Tutup hasil')
      await wrapper.get('[data-testid="continue-enrollment"]').trigger('click')
      expect(wrapper.text()).toContain('Semua siswa yang dipilih untuk kelas ini sudah diproses')
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it('shows the generic lookalike warning before any write, then allows revoking the saved student', async () => {
    const duplicateWarnings = [{ student_number: '99999', full_name: 'Opaque legacy fixture' }]
    api.reviewEnrollmentCaptures.mockResolvedValue({
      ...reviewResult,
      duplicate_warnings: duplicateWarnings,
    })
    api.confirmEnrollmentCaptures.mockResolvedValue({
      ...savedResult,
      enrollment_batch_id: 'batch-saved',
      duplicate_warnings: duplicateWarnings,
    })
    api.listFaceTemplates.mockResolvedValueOnce([
      { id: 'template-saved', enrollment_batch_id: 'batch-saved' },
    ])
    api.revokeFaceTemplate.mockResolvedValueOnce({ enrollment_batch_id: 'batch-saved' })
    vi.useFakeTimers()
    const wrapper = mountView()

    try {
      await takeCaptures(wrapper)
      const warning = '[data-testid="enrollment-lookalike-warning"]'
      expect(wrapper.get(warning).text()).toContain('sebelum menyimpan')
      expect(wrapper.get(warning).text()).not.toContain('Opaque legacy fixture')
      expect(wrapper.get(warning).text()).not.toContain('99999')
      expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
      await flushPromises()
      expect(wrapper.get(warning).text()).toContain('sudah aktif')
      expect(wrapper.get(warning).text()).toContain('Cabut acuan wajah untuk daftar ulang')

      await wrapper.get('[data-testid="revoke-enrollment-template"]').trigger('click')
      expect(wrapper.get('[data-testid="revoke-identity"]').text()).toContain(
        pendingStudent.full_name,
      )
      await wrapper
        .get('[data-testid="revoke-reason-input"]')
        .setValue('Identitas siswa perlu diperiksa.')
      await wrapper.get('[data-testid="confirm-revoke-template"]').trigger('click')
      await flushPromises()
      expect(api.revokeFaceTemplate).toHaveBeenCalledWith(
        'template-saved',
        'Identitas siswa perlu diperiksa.',
      )
      expect(wrapper.find(warning).exists()).toBe(false)
      expect(wrapper.text()).toContain('semua acuan wajah aktif sudah dicabut')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it.each(['checking', 'review'] as const)(
    'discards photos on cancel during %s and does not allow confirmation after a late review',
    async (phase) => {
      let resolveReview!: (value: typeof reviewResult) => void
      if (phase === 'checking') {
        api.reviewEnrollmentCaptures.mockImplementation(
          () =>
            new Promise((resolve) => {
              resolveReview = resolve
            }),
        )
      } else api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        const cancel =
          phase === 'checking' ? 'cancel-enrollment-capture' : 'cancel-enrollment-review'
        await wrapper.get(`[data-testid="${cancel}"]`).trigger('click')
        if (phase === 'checking') {
          const signal = api.reviewEnrollmentCaptures.mock.calls[0]?.[2] as AbortSignal
          expect(signal.aborted).toBe(true)
          resolveReview(reviewResult)
        }
        await flushPromises()
        expect(wrapper.text()).toContain('Pemeriksaan dibatalkan. Acuan wajah tidak disimpan.')
        expect(wrapper.find('[data-testid="confirm-enrollment-captures"]').exists()).toBe(false)
        expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
        expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
          'Belum terdaftar',
        )
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it('discards an unattended review without confirming it', async () => {
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    vi.useFakeTimers()
    const wrapper = mountView()
    try {
      await takeCaptures(wrapper)
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      await flushPromises()
      expect(wrapper.get('[role="alert"]').text()).toContain('Pemeriksaan sudah terlalu lama')
      expect(wrapper.find('[data-testid="confirm-enrollment-captures"]').exists()).toBe(false)
      expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it.each([
    [422, 'insufficient_quality_captures', 'Tiga gambar yang layak dibutuhkan.'],
    [0, 'request_timeout', 'Permintaan kedaluwarsa.'],
  ] as const)(
    'reports review failures without any write or uncertain-save warning (%s)',
    async (status, code, message) => {
      api.reviewEnrollmentCaptures.mockRejectedValueOnce(new ApiError(status, code, message))
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        expect(wrapper.get('[role="alert"]').text()).toContain(message)
        expect(wrapper.get('[role="alert"]').text()).not.toContain(
          'Status simpan belum terkonfirmasi',
        )
        expect(wrapper.find('[data-testid="confirm-enrollment-captures"]').exists()).toBe(false)
        expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it.each([
    [409, 'enrollment_review_changed', 'Hasil berubah, periksa ulang.'],
    [409, 'enrollment_review_expired', 'Pemeriksaan kedaluwarsa.'],
  ] as const)(
    'clears a definitively rejected confirmation (%s %s)',
    async (status, code, message) => {
      api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
      api.confirmEnrollmentCaptures.mockRejectedValueOnce(new ApiError(status, code, message))
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
        await flushPromises()
        expect(wrapper.get('[role="alert"]').text()).toContain(message)
        expect(wrapper.find('[data-testid="confirm-enrollment-captures"]').exists()).toBe(false)
        expect(
          wrapper.get('[data-testid="start-enrollment-capture"]').attributes('disabled'),
        ).toBeDefined()
        expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
          'Belum terdaftar',
        )
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it.each([false, true])(
    'reuses identical token/blob references after unknown outcome, and requests verification if recovery expires (%s)',
    async (expired) => {
      api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
      api.confirmEnrollmentCaptures.mockRejectedValueOnce(
        new ApiError(0, 'request_timeout', 'Permintaan kedaluwarsa.'),
      )
      if (expired) {
        api.confirmEnrollmentCaptures.mockRejectedValueOnce(
          new ApiError(409, 'enrollment_review_expired', 'Pemeriksaan kedaluwarsa.'),
        )
      } else api.confirmEnrollmentCaptures.mockResolvedValueOnce(savedResult)
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        const target = '[data-testid="confirm-enrollment-captures"]'
        await wrapper.get(target).trigger('click')
        await flushPromises()
        expect(wrapper.get('[role="alert"]').text()).toContain('Status simpan belum terkonfirmasi')
        expect(wrapper.find('[data-testid="cancel-enrollment-review"]').exists()).toBe(false)
        expect(wrapper.get(target).text()).toContain('konfirmasi yang sama')
        expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
        await wrapper.get(target).trigger('click')
        await flushPromises()
        expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
        const [first, second] = api.confirmEnrollmentCaptures.mock.calls
        expect(api.confirmEnrollmentCaptures).toHaveBeenCalledTimes(2)
        expect(second?.[0]).toBe(first?.[0])
        expect(second?.[1]).toBe(first?.[1])
        expect(second?.[2]).toBe(first?.[2])
        expect(wrapper.find(target).exists()).toBe(false)
        if (expired) {
          expect(wrapper.find('[data-testid="verify-enrollment-status"]').exists()).toBe(true)
          expect(wrapper.find('[data-testid="start-enrollment-capture"]').exists()).toBe(false)
        } else expect(wrapper.find('[data-testid="continue-enrollment"]').exists()).toBe(true)
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it.each([false, true])(
    'never restores a biometric draft from browser history (%s)',
    async (submitted) => {
      api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
      let resolveConfirm!: (value: typeof savedResult) => void
      api.confirmEnrollmentCaptures.mockImplementation(
        () =>
          new Promise((resolve) => {
            resolveConfirm = resolve
          }),
      )
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        if (submitted)
          await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
        window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))
        window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
        if (submitted) resolveConfirm(savedResult)
        await flushPromises()
        expect(wrapper.find('[data-testid="enrollment-review"]').exists()).toBe(false)
        expect(wrapper.find('[data-testid="continue-enrollment"]').exists()).toBe(false)
        expect(wrapper.find('[data-testid="verify-enrollment-status"]').exists()).toBe(submitted)
        expect(api.confirmEnrollmentCaptures).toHaveBeenCalledTimes(submitted ? 1 : 0)
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it.each([
    [['11', '11', '12', '13'], 'gambar berulang'],
    [['11', '10', '12', '13'], 'gambar berulang'],
    [[null, '11', '12', '13'], 'Perbarui agent'],
    [['invalid', '11', '12', '13'], 'Perbarui agent'],
  ] as const)(
    'rejects unverifiable or repeated agent frames before any upload (%j)',
    async (sequences, message) => {
      vi.useFakeTimers()
      const wrapper = mountView([...sequences])
      try {
        await flushPromises()
        await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
        await wrapper.get('[data-testid="start-enrollment-capture"]').trigger('click')
        await vi.advanceTimersByTimeAsync(7000)
        await flushPromises()
        expect(wrapper.get('[role="alert"]').text()).toContain(message)
        expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
        expect(wrapper.find('[data-testid="continue-enrollment"]').exists()).toBe(false)
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it('still reviews browser camera frames without requiring any agent header', async () => {
    const originalMediaDevices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const originalSecureContext = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
    const fakeStream = { getTracks: () => [{ stop: vi.fn() }] }
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: vi.fn(async () => fakeStream) },
    })
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage: vi.fn(),
    } as unknown as CanvasRenderingContext2D)
    const blob = new Blob(['synthetic-browser-frame'], { type: 'image/jpeg' })
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation((callback) => callback(blob))
    api.reviewEnrollmentCaptures.mockImplementation(() => new Promise(() => undefined))
    vi.useFakeTimers()
    const wrapper = mountView([null, null, null, null])
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      const video = wrapper.get('[data-testid="enrollment-camera"]').element
      Object.defineProperties(video, {
        videoWidth: { configurable: true, value: 640 },
        videoHeight: { configurable: true, value: 480 },
      })
      await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
      await wrapper.get('[data-testid="start-enrollment-capture"]').trigger('click')
      await vi.advanceTimersByTimeAsync(7000)
      await flushPromises()
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledWith(
        pendingStudent.id,
        [blob, blob, blob, blob],
        expect.any(AbortSignal),
      )
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
      if (originalMediaDevices)
        Object.defineProperty(navigator, 'mediaDevices', originalMediaDevices)
      else Reflect.deleteProperty(navigator, 'mediaDevices')
      if (originalSecureContext)
        Object.defineProperty(window, 'isSecureContext', originalSecureContext)
      else Reflect.deleteProperty(window, 'isSecureContext')
    }
  })
})
