/// <reference types="vitest/jsdom" />

import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { markRaw } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { useAuthStore } from '../stores/auth'
import FaceOverlay from '../components/FaceOverlay.vue'
import EnrollmentView from './EnrollmentView.vue'

const profileApi = vi.hoisted(() => ({
  getCaptureCapabilities: vi.fn(async () => ({ deployment_profile: 'AI_EDGE', enabled: false })),
}))
vi.mock('../api/browserCapture', () => profileApi)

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
      _details?: unknown,
      readonly retryAfterSeconds?: number,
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

function mountView(frameSequences?: (string | null)[], frameUnavailableAt?: number) {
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
        if (frameIndex === frameUnavailableAt) return { ok: false, status: 503 } as Response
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

it('releases the lab preview once on ordinary pagehide without restarting', async () => {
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
    expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(true)
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false }))
    window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false }))
    await flushPromises()
    expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(false)
    const requests = vi
      .mocked(fetch)
      .mock.calls.filter(([url]) => String(url).endsWith('/v1/session'))
    expect(requests.map(([, init]) => init?.method)).toEqual(['POST', 'DELETE'])
    expect(requests[1][1]?.keepalive).toBe(true)
    expect(new Headers(requests[1][1]?.headers).get('X-Presensi-Preview-Token')).toBe(
      'synthetic-preview-token-1',
    )
    expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
  } finally {
    wrapper.unmount()
    vi.unstubAllGlobals()
  }
})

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

  it('loads the next page of active classes and lets the operator choose it', async () => {
    const firstPage = Array.from({ length: 100 }, (_, i) => ({
      id: `class-${i + 1}`,
      code: `C${i + 1}`,
      name: `Kelas ${i + 1}`,
    }))
    api.listClasses
      .mockResolvedValueOnce({
        items: firstPage,
        pagination: { total: 101, limit: 100, offset: 0 },
      })
      .mockResolvedValueOnce({
        items: [{ id: 'class-101', code: 'C101', name: 'Kelas 101' }],
        pagination: { total: 101, limit: 100, offset: 100 },
      })
    const wrapper = mountView()
    try {
      await flushPromises()
      expect(api.listClasses).toHaveBeenNthCalledWith(2, {
        limit: 100,
        offset: 100,
        is_active: true,
      })
      await wrapper.get('select[aria-label="Pilih kelas"]').setValue('class-101')
      await flushPromises()
      expect(api.listClassEnrollmentStatus).toHaveBeenLastCalledWith('class-101')
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('refreshes the current roster instead of silently switching class', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        { id: 'class-1', code: 'A', name: 'Kelas A' },
        { id: 'class-2', code: 'B', name: 'Kelas B' },
      ],
    })
    const wrapper = mountView()
    try {
      await flushPromises()
      const select = wrapper.get<HTMLSelectElement>('select[aria-label="Pilih kelas"]')
      await select.setValue('class-2')
      await flushPromises()
      api.listClassEnrollmentStatus.mockResolvedValueOnce([
        { ...pendingStudent, template_status: 'enrolled' },
      ])
      await wrapper.get('[data-testid="sync-enrollment-master"]').trigger('click')
      await flushPromises()
      expect(select.element.value).toBe('class-2')
      expect(api.listClassEnrollmentStatus.mock.calls.map(([id]) => id)).toEqual([
        'class-1',
        'class-2',
        'class-2',
      ])
      expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
        'Terdaftar',
      )
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('clears an unavailable class and does not select a student from another class', async () => {
    const other = { id: 'class-2', code: 'B', name: 'Kelas B' }
    api.listClasses.mockResolvedValueOnce({
      items: [{ id: 'class-1', code: 'A', name: 'Kelas A' }, other],
    })
    api.listClasses.mockResolvedValueOnce({ items: [other] })
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="sync-enrollment-master"]').trigger('click')
      await flushPromises()
      expect(wrapper.get<HTMLSelectElement>('select[aria-label="Pilih kelas"]').element.value).toBe(
        '',
      )
      expect(wrapper.text()).toContain('Kelas sebelumnya tidak tersedia')
      expect(wrapper.find('[data-testid="enrollment-identity-confirmation"]').exists()).toBe(false)
      expect(api.listClassEnrollmentStatus).toHaveBeenCalledTimes(1)
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
    }
  })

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

  it.each([true, false])(
    'backs off template reads and respects a student change (%s)',
    async (change) => {
      vi.useFakeTimers()
      api.listFaceTemplates.mockRejectedValueOnce(
        new ApiError(429, 'enrollment_rate_limit_exceeded', 'Wait', undefined, 2),
      )
      const wrapper = mountView()
      try {
        await flushPromises()
        const select = wrapper.get('[data-testid="enrollment-select-student-enrolled"]')
        await select.trigger('click')
        await flushPromises()
        expect(wrapper.text()).toContain('otomatis dalam 2 detik')
        await select.trigger('click')
        if (change)
          await wrapper.get('[data-testid="enrollment-select-student-pending"]').trigger('click')
        await vi.advanceTimersByTimeAsync(1999)
        expect(api.listFaceTemplates).toHaveBeenCalledTimes(1)
        await vi.advanceTimersByTimeAsync(1001)
        await flushPromises()
        expect(api.listFaceTemplates).toHaveBeenCalledTimes(change ? 1 : 2)
        expect(wrapper.find('[data-testid="add-reference"]').exists()).toBe(!change)
        expect(api.revokeFaceTemplate).not.toHaveBeenCalled()
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
      }
    },
  )

  it('can retry an interrupted active-template read for the same student without writing', async () => {
    api.listFaceTemplates.mockRejectedValueOnce(
      new ApiError(503, 'temporary_unavailable', 'Core API sedang tidak tersedia.'),
    )
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
      await flushPromises()

      expect(wrapper.text()).toContain('Acuan wajah aktif: belum tersedia')
      expect(wrapper.text()).not.toContain('Acuan wajah aktif: 0')
      expect(
        wrapper.get('[data-testid="revoke-enrollment-template"]').attributes('disabled'),
      ).toBeDefined()
      await wrapper.get('[data-testid="retry-enrollment-templates"]').trigger('click')
      await flushPromises()

      expect(wrapper.text()).toContain('Acuan wajah aktif: 4')
      expect(wrapper.find('[data-testid="retry-enrollment-templates"]').exists()).toBe(false)
      expect(
        wrapper.get('[data-testid="revoke-enrollment-template"]').attributes('disabled'),
      ).toBeUndefined()
      expect(api.listFaceTemplates.mock.calls.map(([studentId]) => studentId)).toEqual([
        enrolledStudent.id,
        enrolledStudent.id,
      ])
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
      expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
      expect(api.revokeFaceTemplate).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('ignores an older active-template result after reopening the same student', async () => {
    const oldTemplates = [
      { id: 'old-1', enrollment_batch_id: 'old-batch' },
      { id: 'old-2', enrollment_batch_id: 'old-batch' },
    ]
    let releaseOldRead!: (value: typeof oldTemplates) => void
    api.listFaceTemplates
      .mockImplementationOnce(() => new Promise((resolve) => (releaseOldRead = resolve)))
      .mockResolvedValueOnce([{ id: 'fresh-1', enrollment_batch_id: 'fresh-batch' }])
    const wrapper = mountView()
    try {
      await flushPromises()
      const enrolled = wrapper.get('[data-testid="enrollment-select-student-enrolled"]')
      await enrolled.trigger('click')
      await flushPromises()
      const oldSignal = api.listFaceTemplates.mock.calls[0]?.[1] as AbortSignal | undefined
      await wrapper.get('[data-testid="enrollment-select-student-pending"]').trigger('click')
      await enrolled.trigger('click')
      await flushPromises()

      expect(wrapper.text()).toContain('Acuan wajah aktif: 1')
      releaseOldRead(oldTemplates)
      await flushPromises()
      expect(wrapper.text()).toContain('Acuan wajah aktif: 1')
      expect(wrapper.text()).not.toContain('Acuan wajah aktif: 2')
      expect(oldSignal?.aborted).toBe(true)
      expect(api.listFaceTemplates).toHaveBeenCalledTimes(2)
      expect(api.revokeFaceTemplate).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('membuka dialog konfirmasi kritis dan memvalidasi alasan', async ({ onTestFinished }) => {
    const wrapper = mountView()
    onTestFinished(() => wrapper.unmount())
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

  it('rechecks status without repeating a confirmed revocation after the read fails', async () => {
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="revoke-enrollment-template"]').trigger('click')
      await wrapper.get('[data-testid="revoke-reason-input"]').setValue('Acuan lama perlu diganti.')
      api.listClassEnrollmentStatus
        .mockRejectedValueOnce(new ApiError(503, 'unavailable', 'Status sementara gagal.'))
        .mockResolvedValueOnce([enrolledStudent, pendingStudent])
        .mockResolvedValueOnce([
          { ...enrolledStudent, template_status: 'needs_reenrollment' },
          pendingStudent,
        ])
      api.listFaceTemplates
        .mockResolvedValueOnce([])
        .mockResolvedValueOnce([{ id: 'template-1', enrollment_batch_id: 'batch-1' }])
        .mockResolvedValueOnce([])

      await wrapper.get('[data-testid="confirm-revoke-template"]').trigger('click')
      await flushPromises()
      expect(api.revokeFaceTemplate).toHaveBeenCalledOnce()
      expect(wrapper.find('[data-testid="confirm-revoke-template"]').exists()).toBe(false)
      expect(wrapper.text()).toContain('Pencabutan diterima')
      expect(wrapper.text()).toContain('Acuan wajah aktif: menunggu verifikasi')
      expect(
        wrapper.get('[data-testid="revoke-enrollment-template"]').attributes('disabled'),
      ).toBeDefined()

      await wrapper.get('[data-testid="retry-revoked-enrollment-status"]').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('Daftar acuan dan status siswa belum konsisten.')
      expect(
        wrapper.get('[data-testid="revoke-enrollment-template"]').attributes('disabled'),
      ).toBeDefined()
      expect(wrapper.find('[data-testid="start-enrollment-capture"]').exists()).toBe(false)

      await wrapper.get('[data-testid="retry-revoked-enrollment-status"]').trigger('click')
      await flushPromises()
      expect(api.revokeFaceTemplate).toHaveBeenCalledOnce()
      expect(api.listFaceTemplates.mock.calls.map(([id]) => id)).toEqual(
        Array(4).fill(enrolledStudent.id),
      )
      expect(api.listClassEnrollmentStatus.mock.calls.map(([id]) => id)).toEqual(
        Array(4).fill('class-1'),
      )
      expect(wrapper.text()).toContain('Perlu daftar ulang')
      expect(wrapper.find('[data-testid="retry-revoked-enrollment-status"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('keeps the write error when only some revoke batches are acknowledged', async () => {
    api.listFaceTemplates.mockResolvedValueOnce([
      { id: 'template-1', enrollment_batch_id: 'batch-1' },
      { id: 'template-2', enrollment_batch_id: 'batch-2' },
    ])
    api.revokeFaceTemplate.mockResolvedValueOnce({ id: 'template-1' })
    api.revokeFaceTemplate.mockRejectedValueOnce(
      new ApiError(503, 'unavailable', 'Konfirmasi pencabutan kedua belum didapat.'),
    )
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
      await flushPromises()
      await wrapper.get('[data-testid="revoke-enrollment-template"]').trigger('click')
      await wrapper.get('[data-testid="revoke-reason-input"]').setValue('Acuan lama perlu diganti.')
      await wrapper.get('[data-testid="confirm-revoke-template"]').trigger('click')
      await flushPromises()

      expect(api.revokeFaceTemplate).toHaveBeenCalledTimes(2)
      expect(wrapper.find('[data-testid="confirm-revoke-template"]').exists()).toBe(true)
      expect(wrapper.text()).toContain('Konfirmasi pencabutan kedua belum didapat.')
      expect(wrapper.text()).not.toContain('Pencabutan diterima')
      expect(wrapper.find('[data-testid="retry-revoked-enrollment-status"]').exists()).toBe(false)
      expect(api.listFaceTemplates).toHaveBeenCalledOnce()
      expect(api.listClassEnrollmentStatus).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
    }
  })

  it('menyegarkan status dan menutup dialog jika acuan sudah dicabut di server', async ({
    onTestFinished,
  }) => {
    const wrapper = mountView()
    onTestFinished(() => wrapper.unmount())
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

      expect(wrapper.get('[data-testid="enrollment-face-guidance"]').text()).toContain(
        'Wajah siap ditangkap',
      )
      // The worker starts only after the lazy WASM URL modules resolve.
      await vi.waitFor(() => {
        expect(wrapper.get('[data-testid="enrollment-lab-mesh-status"]').text()).toContain(
          'Tahan posisi sejenak',
        )
      })
      await vi.waitFor(() => {
        expect(wrapper.find('.enrollment-view__face-overlay').exists()).toBe(true)
      })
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

  it.each(['paused', 'error', 'expired'])(
    'qualifies lab status by the lease that dispatched it (%s)',
    async (outcome) => {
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
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await flushPromises()
        const original = vi.mocked(fetch).getMockImplementation()!
        let settleOld!: () => void
        vi.mocked(fetch).mockImplementation((input, init) => {
          const token = new Headers(init?.headers).get('X-Presensi-Preview-Token')
          if (String(input).endsWith('/v1/status') && token === 'synthetic-preview-token-1') {
            return new Promise<Response>((resolve, reject) => {
              settleOld = () => {
                if (outcome === 'paused') {
                  resolve(
                    new Response(
                      JSON.stringify({
                        camera_open: false,
                        recognition_state: 'camera_disabled',
                      }),
                    ),
                  )
                } else if (outcome === 'expired') {
                  resolve(new Response(null, { status: 401 }))
                } else {
                  reject(new TypeError('Offline'))
                }
              }
            })
          }
          if (outcome === 'expired' && String(input).endsWith('/v1/status')) {
            return Promise.resolve(
              new Response(
                JSON.stringify({
                  camera_open: true,
                  camera_observation: { state: 'ready', message: 'Status dari sewa baru.' },
                }),
              ),
            )
          }
          return original(input, init)
        })
        await vi.advanceTimersByTimeAsync(500)
        expect(settleOld).toBeTypeOf('function')
        if (outcome === 'expired') {
          settleOld()
          await flushPromises()
          expect(wrapper.get('[data-testid="enrollment-lab-stream"]').attributes('src')).toContain(
            'synthetic-preview-token-2',
          )
          expect(wrapper.text()).toContain('Status dari sewa baru.')
          return
        }
        await wrapper.get('[data-testid="enrollment-lab-stream"]').trigger('error')
        await wrapper.get('[data-testid="retry-lab-stream"]').trigger('click')
        await flushPromises()
        expect(wrapper.get('[data-testid="enrollment-lab-stream"]').attributes('src')).toContain(
          'synthetic-preview-token-2',
        )
        settleOld()
        await flushPromises()
        expect(wrapper.get('[data-testid="enrollment-lab-stream"]').attributes('src')).toContain(
          'synthetic-preview-token-2',
        )
        expect(wrapper.text()).not.toContain('Kamera dijeda dari halaman Perangkat')
        await vi.advanceTimersByTimeAsync(500)
        expect(wrapper.text()).toContain('Frame siap diperiksa.')
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
      }
    },
  )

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
    const track = { readyState: 'live', enabled: true, muted: false, stop: stopTrack }
    const fakeStream = markRaw({
      getTracks: () => [track],
      getVideoTracks: () => [track],
    }) as unknown as MediaStream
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
      await vi.waitFor(() => {
        expect(wrapper.find('.enrollment-view__face-overlay').exists()).toBe(true)
      })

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

  it('mempertahankan tombol retry kamera yang sama selama permintaan izin berulang', async () => {
    api.listClasses.mockResolvedValue({
      items: [
        {
          id: 'class-1',
          code: 'X-RPL',
          name: 'Kelas X RPL',
          academic_year: '2026-2027',
          grade: 10,
          homeroom_teacher_id: null,
          is_active: true,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])
    const mediaDescriptor = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const secureDescriptor = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
    let denyRetry!: (error: DOMException) => void
    const denied = () => new DOMException('Denied', 'NotAllowedError')
    const getUserMedia = vi
      .fn()
      .mockRejectedValueOnce(denied())
      .mockReturnValueOnce(new Promise((_resolve, reject) => (denyRetry = reject)))
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true })
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      const retry = wrapper
        .findAll('button')
        .find((button) => button.text() === 'Muat ulang preview')!
      const originalButton = retry.element
      await retry.trigger('click')
      await flushPromises()
      expect(wrapper.findAll('button').map((button) => button.element)).toContain(originalButton)
      expect(originalButton.getAttribute('aria-disabled')).toBe('true')
      await retry.trigger('click')
      expect(getUserMedia).toHaveBeenCalledTimes(2)
      denyRetry(denied())
      await flushPromises()
      expect(
        wrapper.findAll('button').find((button) => button.text() === 'Muat ulang preview')?.element,
      ).toBe(originalButton)
      expect(originalButton.getAttribute('aria-disabled')).toBeNull()
      expect(wrapper.get('[data-testid="enrollment-device-guidance"]').text()).toContain(
        'Akses kamera belum diizinkan',
      )
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
      if (mediaDescriptor) Object.defineProperty(navigator, 'mediaDevices', mediaDescriptor)
      else Reflect.deleteProperty(navigator, 'mediaDevices')
      if (secureDescriptor) Object.defineProperty(window, 'isSecureContext', secureDescriptor)
      else Reflect.deleteProperty(window, 'isSecureContext')
    }
  })

  it.each([
    { origin: 'http://localhost/', canUseLab: true },
    { origin: 'https://presensi.example.test/', canUseLab: false },
  ])(
    'memberi panduan kamera sibuk yang dapat dijalankan di $origin',
    async ({ origin, canUseLab }) => {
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

      const previousUrl = window.location.href
      jsdom.reconfigure({ url: origin })
      const wrapper = mountView()
      try {
        await flushPromises()
        const device = wrapper.get<HTMLInputElement>('[data-testid="enrollment-source-device"]')
        if (!device.element.checked) await device.setValue(true)
        await flushPromises()

        expect(getUserMedia).toHaveBeenCalledOnce()
        expect(wrapper.find('[data-testid="enrollment-source-lab"]').exists()).toBe(canUseLab)
        if (canUseLab)
          expect(
            wrapper.get<HTMLInputElement>('[data-testid="enrollment-source-lab"]').element.disabled,
          ).toBe(false)
        const guidance = wrapper.get('[data-testid="enrollment-device-guidance"]').text()
        expect(guidance).toContain(
          'Tutup aplikasi atau tab yang memakai kamera, lalu muat ulang preview.',
        )
        if (canUseLab)
          expect(guidance).toContain('Jika ini kamera lab, pilih Kamera lab via AI_EDGE.')
        else expect(guidance).not.toContain('Kamera lab via AI_EDGE')

        const retry = wrapper
          .findAll('button')
          .find((button) => button.text() === 'Muat ulang preview')
        expect(retry).toBeDefined()
        await retry?.trigger('click')
        await flushPromises()
        expect(getUserMedia).toHaveBeenCalledTimes(2)
        expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
        expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
        if (!canUseLab) expect(fetch).not.toHaveBeenCalled()
      } finally {
        wrapper.unmount()
        jsdom.reconfigure({ url: previousUrl })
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
    },
  )
})

it('uses the device camera for Web Central even when served on loopback', async () => {
  profileApi.getCaptureCapabilities.mockResolvedValueOnce({
    deployment_profile: 'AI_WEB_CENTRAL',
    enabled: false,
  })
  api.listClasses.mockResolvedValue({ items: [{ id: 'class-1', code: 'A', name: 'Kelas A' }] })
  api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent])
  const wrapper = mountView()
  try {
    await flushPromises()
    expect(wrapper.get('[data-testid="enrollment-ai-profile"]').text()).toBe('AI Web Central')
    expect(wrapper.find('[data-testid="enrollment-source-lab"]').exists()).toBe(false)
    expect(
      wrapper.get<HTMLInputElement>('[data-testid="enrollment-source-device"]').element.checked,
    ).toBe(true)
    expect(fetch).not.toHaveBeenCalled()
  } finally {
    wrapper.unmount()
    vi.unstubAllGlobals()
  }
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

  it('retains the review during 429 without automatically resubmitting photos', async () => {
    vi.useFakeTimers()
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    api.confirmEnrollmentCaptures
      .mockRejectedValueOnce(
        new ApiError(429, 'enrollment_rate_limit_exceeded', 'Wait', undefined, 2),
      )
      .mockResolvedValueOnce(savedResult)
    const wrapper = mountView()
    try {
      await takeCaptures(wrapper)
      const button = wrapper.get('[data-testid="confirm-enrollment-captures"]')
      await button.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('simpan kembali dalam 2 detik')
      expect(
        wrapper.get('[data-testid="confirm-enrollment-captures"]').attributes('disabled'),
      ).toBeDefined()
      await vi.advanceTimersByTimeAsync(2100)
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
      await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
      await flushPromises()
      expect(api.confirmEnrollmentCaptures.mock.calls[0]).toEqual(
        api.confirmEnrollmentCaptures.mock.calls[1],
      )
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('discards a lab capture interrupted by a confirmed camera pause on the same lease', async () => {
    vi.useFakeTimers()
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    const wrapper = mountView()
    try {
      await flushPromises()
      const original = vi.mocked(fetch).getMockImplementation()!
      let cameraPaused = false
      vi.mocked(fetch).mockImplementation((input, init) => {
        if (cameraPaused && String(input).endsWith('/v1/status')) {
          return Promise.resolve(
            new Response(
              JSON.stringify({
                camera_open: false,
                recognition_state: 'camera_disabled',
              }),
            ),
          )
        }
        return original(input, init)
      })
      await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
      await wrapper.get('[data-testid="start-enrollment-capture"]').trigger('click')
      await vi.advanceTimersByTimeAsync(3601)
      const frameReads = () =>
        vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith('/v1/frame.jpg'))
      expect(frameReads()).toHaveLength(1)
      cameraPaused = true
      await vi.advanceTimersByTimeAsync(500)
      cameraPaused = false
      await vi.advanceTimersByTimeAsync(4000)
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
      expect(frameReads()).toHaveLength(1)
      expect(
        wrapper.get<HTMLInputElement>('[data-testid="enrollment-identity-confirmation"]').element
          .checked,
      ).toBe(false)
      expect(wrapper.text()).toContain('Pengambilan dibatalkan')
      await takeCaptures(wrapper)
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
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
        false,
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

  it('recovers a missing lab mesh on the next student without saving or reopening the camera', async () => {
    const nextStudent = {
      ...pendingStudent,
      id: 'student-next',
      student_number: '2408',
      full_name: 'Siswa Uji Kedua',
    }
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent, nextStudent])
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    api.confirmEnrollmentCaptures.mockResolvedValue(savedResult)
    vi.useFakeTimers()
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    vi.stubGlobal(
      'createImageBitmap',
      vi.fn(async () => ({ width: 640, height: 480, close: vi.fn() })),
    )

    let meshBlocked = false
    class FakeWorker {
      private handlers: ((event: MessageEvent) => void)[] = []

      addEventListener(type: string, handler: (event: MessageEvent) => void): void {
        if (type === 'message') this.handlers.push(handler)
      }

      postMessage(message: { type: string }): void {
        const data =
          message.type === 'initialize'
            ? meshBlocked
              ? { type: 'error', message: 'Synthetic mesh initialization failure' }
              : { type: 'ready', delegate: 'CPU' }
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
          for (const handler of this.handlers) handler({ data } as MessageEvent)
        })
      }

      terminate(): void {}
    }

    vi.stubGlobal('Worker', FakeWorker)
    const wrapper = mountView()
    const stream = () => wrapper.get<HTMLImageElement>('[data-testid="enrollment-lab-stream"]')
    const markFrameReady = () => {
      Object.defineProperties(stream().element, {
        naturalWidth: { configurable: true, value: 640 },
        naturalHeight: { configurable: true, value: 480 },
      })
    }
    const mesh = () => wrapper.findComponent(FaceOverlay)
    const sessions = (method: string) =>
      vi
        .mocked(fetch)
        .mock.calls.filter(
          ([input, init]) => String(input).endsWith('/v1/session') && init?.method === method,
        )

    try {
      await flushPromises()
      await vi.dynamicImportSettled()
      const firstImage = stream().element
      markFrameReady()
      await vi.advanceTimersByTimeAsync(250)
      expect(mesh().exists()).toBe(true)

      await takeCaptures(wrapper)
      expect(mesh().exists()).toBe(false)
      expect(sessions('DELETE')).toHaveLength(1)
      await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
      await flushPromises()
      meshBlocked = true
      await wrapper.get('[data-testid="continue-enrollment"]').trigger('click')
      await flushPromises()

      await vi.dynamicImportSettled()
      expect(wrapper.text()).toContain('Siswa Uji Kedua dipilih')
      expect(stream().element).not.toBe(firstImage)
      expect(stream().attributes('src')).toContain('synthetic-preview-token-2')
      expect(sessions('POST')).toHaveLength(2)
      markFrameReady()
      await vi.advanceTimersByTimeAsync(10_000)
      expect(mesh().exists()).toBe(false)
      const recoveryButton = wrapper.get('[data-testid="retry-enrollment-mesh"]')
      meshBlocked = false
      await recoveryButton.trigger('click')
      await vi.dynamicImportSettled()
      await vi.advanceTimersByTimeAsync(250)

      expect(mesh().exists()).toBe(true)
      expect(sessions('POST')).toHaveLength(2)
      expect(sessions('DELETE')).toHaveLength(1)
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(
        wrapper.get<HTMLInputElement>('[data-testid="enrollment-identity-confirmation"]').element
          .checked,
      ).toBe(false)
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

  it.each([true, false])(
    'resumes the lab preview after an acknowledged revoke only for an eligible pupil (%s)',
    async (eligible) => {
      api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
      api.confirmEnrollmentCaptures.mockResolvedValue({
        ...savedResult,
        enrollment_batch_id: 'batch-saved',
      })
      api.listFaceTemplates.mockResolvedValueOnce([
        { id: 'template-saved', enrollment_batch_id: 'batch-saved' },
      ])
      api.revokeFaceTemplate.mockResolvedValueOnce({ enrollment_batch_id: 'batch-saved' })
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
        await flushPromises()
        expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(false)
        await wrapper.get('[data-testid="revoke-enrollment-template"]').trigger('click')
        await wrapper
          .get('[data-testid="revoke-reason-input"]')
          .setValue('Identitas siswa perlu diperiksa.')
        api.listClassEnrollmentStatus.mockResolvedValueOnce(eligible ? [pendingStudent] : [])
        await wrapper.get('[data-testid="confirm-revoke-template"]').trigger('click')
        await flushPromises()
        expect(api.revokeFaceTemplate).toHaveBeenCalledOnce()
        expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
        expect(wrapper.text()).toContain('semua acuan wajah aktif sudah dicabut')
        if (eligible) {
          expect(wrapper.get('[data-testid="enrollment-lab-stream"]').attributes('src')).toContain(
            'synthetic-preview-token-2',
          )
          expect(
            (
              wrapper.get('[data-testid="enrollment-identity-confirmation"]')
                .element as HTMLInputElement
            ).checked,
          ).toBe(false)
        } else {
          expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(false)
          const sessionOpens = vi
            .mocked(fetch)
            .mock.calls.filter(
              ([url, init]) => String(url).endsWith('/v1/session') && init?.method === 'POST',
            )
          expect(sessionOpens).toHaveLength(1)
        }
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.unstubAllGlobals()
      }
    },
  )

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
    [422, 'insufficient_distinct_captures', 'Minimal tiga gambar berbeda diperlukan.'],
    [0, 'request_timeout', 'Permintaan kedaluwarsa.'],
  ] as const)(
    'reports review failures without any write or uncertain-save warning (%s)',
    async (status, code, message) => {
      api.reviewEnrollmentCaptures.mockRejectedValueOnce(new ApiError(status, code, message))
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        const feedback = wrapper.get('[data-testid="enrollment-capture-error"]')
        expect(feedback.text()).toContain(message)
        expect(feedback.text()).not.toContain('Status simpan belum terkonfirmasi')
        if (code === 'insufficient_quality_captures') {
          expect(feedback.text()).toContain('satu wajah')
          expect(feedback.text()).toContain('cahaya dari depan')
          expect(feedback.text()).toContain('Belum ada acuan wajah yang disimpan')
        } else if (code === 'insufficient_distinct_captures') {
          expect(feedback.text()).toContain('posisi stabil')
          expect(feedback.text()).toContain('Belum ada acuan wajah yang disimpan')
        } else expect(feedback.text()).not.toContain('cahaya dari depan')
        expect(wrapper.get('.enrollment-view__capture-info').find('[role="alert"]').exists()).toBe(
          true,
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

  it.each(['review', 'confirm'] as const)(
    'refreshes the same student without another capture when already enrolled at %s',
    async (stage) => {
      const conflict = new ApiError(409, 'templates_already_enrolled', 'Acuan aktif sudah ada.')
      api.listClassEnrollmentStatus
        .mockReset()
        .mockResolvedValueOnce([pendingStudent])
        .mockRejectedValueOnce(new ApiError(503, 'unavailable', 'Sementara gagal.'))
        .mockResolvedValueOnce([{ ...pendingStudent, template_status: 'enrolled' }])
      api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
      if (stage === 'review') api.reviewEnrollmentCaptures.mockRejectedValueOnce(conflict)
      else api.confirmEnrollmentCaptures.mockRejectedValueOnce(conflict)
      vi.useFakeTimers()
      const wrapper = mountView()
      try {
        await takeCaptures(wrapper)
        if (stage === 'confirm') {
          await wrapper.get('[data-testid="confirm-enrollment-captures"]').trigger('click')
          await flushPromises()
        }
        const verify = '[data-testid="verify-enrollment-status"]'
        expect(wrapper.find('[data-testid="start-enrollment-capture"]').exists()).toBe(false)
        expect(wrapper.find('[data-testid="confirm-enrollment-captures"]').exists()).toBe(false)
        expect(wrapper.text()).toContain('Status siswa belum bisa diperiksa')
        await wrapper.get(verify).trigger('click')
        await flushPromises()
        expect(wrapper.get('[data-testid="enrollment-verification-result"]').text()).toContain(
          pendingStudent.full_name,
        )
        expect(wrapper.find('[data-testid="continue-enrollment"]').exists()).toBe(false)
        expect(api.listClassEnrollmentStatus.mock.calls.map(([id]) => id)).toEqual(
          Array(3).fill('class-1'),
        )
        expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
        expect(api.confirmEnrollmentCaptures).toHaveBeenCalledTimes(stage === 'review' ? 0 : 1)
      } finally {
        wrapper.unmount()
        vi.useRealTimers()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
      }
    },
  )

  it('identifies an unavailable lab snapshot before sending any images for review', async () => {
    vi.useFakeTimers()
    const wrapper = mountView(undefined, 1)
    try {
      await takeCaptures(wrapper)
      expect(wrapper.get('[data-testid="enrollment-capture-error"]').text()).toContain(
        'Gambar ke-2 dari kamera AI_EDGE belum tersedia',
      )
      expect(wrapper.find('[data-testid="enrollment-review"]').exists()).toBe(false)
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
      expect(api.confirmEnrollmentCaptures).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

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

  it('offers a read-only status check immediately after an uncertain confirmation', async () => {
    let resolveStatus!: (students: (typeof pendingStudent)[]) => void
    api.listClassEnrollmentStatus
      .mockResolvedValueOnce([pendingStudent])
      .mockImplementationOnce(() => new Promise((resolve) => (resolveStatus = resolve)))
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    api.confirmEnrollmentCaptures.mockRejectedValueOnce(
      new ApiError(0, 'request_timeout', 'Permintaan kedaluwarsa.'),
    )
    vi.useFakeTimers()
    const wrapper = mountView()

    try {
      await takeCaptures(wrapper)
      const confirmation = '[data-testid="confirm-enrollment-captures"]'
      const check = '[data-testid="check-enrollment-confirmation-status"]'
      expect(wrapper.find(check).exists()).toBe(false)
      await wrapper.get(confirmation).trigger('click')
      await flushPromises()
      expect(wrapper.get(confirmation).text()).toContain('konfirmasi yang sama')
      const checkButton = wrapper.get(check)
      await Promise.all([checkButton.trigger('click'), checkButton.trigger('click')])
      await flushPromises()

      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.listClassEnrollmentStatus).toHaveBeenCalledTimes(2)
      expect(api.listClassEnrollmentStatus).toHaveBeenLastCalledWith(
        'class-1',
        expect.any(AbortSignal),
      )
      expect(wrapper.find(confirmation).exists()).toBe(false)
      expect(wrapper.find('[data-testid="enrollment-lab-stream"]').exists()).toBe(false)
      expect(wrapper.get('[data-testid="verify-enrollment-status"]').attributes('aria-busy')).toBe(
        'true',
      )

      resolveStatus([{ ...pendingStudent, template_status: 'enrolled' }])
      await flushPromises()
      expect(wrapper.get('[data-testid="enrollment-verification-result"]').text()).toContain(
        pendingStudent.full_name,
      )
      expect(wrapper.find('[data-testid="continue-enrollment"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it('verifies an uncertain result in the selected class without recapturing or writing', async () => {
    api.listClasses.mockResolvedValueOnce({
      items: [
        { id: 'class-1', code: 'A', name: 'Kelas A' },
        { id: 'class-2', code: 'B', name: 'Kelas B' },
      ],
    })
    let resolveStatus!: (students: (typeof pendingStudent)[]) => void
    api.listClassEnrollmentStatus
      .mockResolvedValueOnce([enrolledStudent])
      .mockResolvedValueOnce([pendingStudent])
      .mockImplementationOnce(() => new Promise((resolve) => (resolveStatus = resolve)))
      .mockResolvedValueOnce([{ ...pendingStudent, template_status: 'enrolled' }])
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    api.confirmEnrollmentCaptures
      .mockRejectedValueOnce(new ApiError(0, 'request_timeout', 'Permintaan kedaluwarsa.'))
      .mockRejectedValueOnce(
        new ApiError(409, 'enrollment_review_expired', 'Pemeriksaan kedaluwarsa.'),
      )
    vi.useFakeTimers()
    const wrapper = mountView()
    try {
      await flushPromises()
      const select = wrapper.get<HTMLSelectElement>('select[aria-label="Pilih kelas"]')
      await select.setValue('class-2')
      await takeCaptures(wrapper)
      const confirm = '[data-testid="confirm-enrollment-captures"]'
      await wrapper.get(confirm).trigger('click')
      await flushPromises()
      await wrapper.get(confirm).trigger('click')
      await flushPromises()

      const fetchCount = vi.mocked(fetch).mock.calls.length
      const verify = '[data-testid="verify-enrollment-status"]'
      const outcome = '[data-testid="enrollment-verification-result"]'
      await wrapper.get(verify).trigger('click')
      await flushPromises()
      expect(api.listClassEnrollmentStatus.mock.calls.map(([id]) => id)).toEqual([
        'class-1',
        'class-2',
        'class-2',
      ])
      expect(wrapper.get(verify).attributes('disabled')).toBeDefined()
      await wrapper.get(verify).trigger('click')
      expect(api.listClassEnrollmentStatus).toHaveBeenCalledTimes(3)

      resolveStatus([pendingStudent])
      await flushPromises()
      expect(wrapper.get(outcome).text()).toContain('Belum terlihat acuan wajah aktif')
      expect(wrapper.get(outcome).text()).toContain('Hasil kiriman sebelumnya belum dipastikan')
      expect(wrapper.find('[data-testid="start-enrollment-capture"]').exists()).toBe(false)

      await wrapper.get(verify).trigger('click')
      await flushPromises()
      expect(wrapper.get(outcome).text()).toContain('Acuan wajah aktif ditemukan')
      expect(wrapper.get(outcome).text()).toContain(pendingStudent.full_name)
      expect(select.element.value).toBe('class-2')
      expect(wrapper.get('[data-testid="enrollment-student-student-pending"]').text()).toContain(
        'Terdaftar',
      )
      expect(wrapper.find('[data-testid="enrollment-student-student-enrolled"]').exists()).toBe(
        false,
      )
      expect(vi.mocked(fetch).mock.calls.length).toBe(fetchCount)
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledOnce()
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledTimes(2)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

  it('lets staff leave a pending status check and ignores a late read result', async () => {
    let resolveStatus!: (students: (typeof pendingStudent)[]) => void
    api.listClassEnrollmentStatus
      .mockResolvedValueOnce([pendingStudent])
      .mockImplementationOnce(() => new Promise((resolve) => (resolveStatus = resolve)))
    api.reviewEnrollmentCaptures.mockResolvedValue(reviewResult)
    api.confirmEnrollmentCaptures
      .mockRejectedValueOnce(new ApiError(0, 'request_timeout', 'Permintaan kedaluwarsa.'))
      .mockRejectedValueOnce(
        new ApiError(409, 'enrollment_review_expired', 'Pemeriksaan kedaluwarsa.'),
      )
    vi.useFakeTimers()
    const wrapper = mountView()
    try {
      await flushPromises()
      await takeCaptures(wrapper)
      const confirm = '[data-testid="confirm-enrollment-captures"]'
      await wrapper.get(confirm).trigger('click')
      await flushPromises()
      await wrapper.get(confirm).trigger('click')
      await flushPromises()
      const fetchCount = vi.mocked(fetch).mock.calls.length
      await wrapper.get('[data-testid="verify-enrollment-status"]').trigger('click')
      await flushPromises()
      const back = wrapper
        .findAll('button')
        .find((button) => button.text() === 'Kembali ke daftar siswa')
      expect(back?.attributes('disabled')).toBeUndefined()
      await back?.trigger('click')
      const statusRequest = api.listClassEnrollmentStatus.mock.lastCall
      expect(statusRequest?.[1]?.aborted).toBe(true)
      resolveStatus([{ ...pendingStudent, template_status: 'enrolled' }])
      await flushPromises()
      expect(wrapper.find('[data-testid="enrollment-verification-result"]').exists()).toBe(false)
      expect(
        wrapper.get('[data-testid="enrollment-student-student-pending"]').text(),
      ).not.toContain('Terdaftar')
      expect(vi.mocked(fetch).mock.calls.length).toBe(fetchCount)
      expect(api.confirmEnrollmentCaptures).toHaveBeenCalledTimes(2)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
    }
  })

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

  it('stops a late camera permission result while hidden and reopens only once visible', async () => {
    let hidden = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
    let grantCamera!: (stream: MediaStream) => void
    const stopLate = vi.fn()
    const stopFresh = vi.fn()
    const getUserMedia = vi
      .fn()
      .mockImplementationOnce(() => new Promise((resolve) => (grantCamera = resolve)))
      .mockResolvedValue({
        getTracks: () => [{ stop: stopFresh }],
        getVideoTracks: () => [],
      })
    vi.stubGlobal('isSecureContext', true)
    const original = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledOnce()
      hidden = true
      document.dispatchEvent(new Event('visibilitychange'))
      grantCamera({ getTracks: () => [{ stop: stopLate }] } as unknown as MediaStream)
      await flushPromises()
      expect(stopLate).toHaveBeenCalledOnce()
      expect(getUserMedia).toHaveBeenCalledOnce()
      hidden = false
      document.dispatchEvent(new Event('visibilitychange'))
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledTimes(2)
      expect(stopFresh).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
      if (original) Object.defineProperty(navigator, 'mediaDevices', original)
      else Reflect.deleteProperty(navigator, 'mediaDevices')
    }
  })

  it.each(['visible', 'hidden', 'unmounted'] as const)(
    'defers a pending camera permission request until settlement (%s)',
    async (state) => {
      let hidden = false
      vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
      let grantCamera!: (stream: MediaStream) => void
      const stopLate = vi.fn()
      const stopFresh = vi.fn()
      const getUserMedia = vi
        .fn()
        .mockImplementationOnce(() => new Promise((resolve) => (grantCamera = resolve)))
        .mockResolvedValue({
          getTracks: () => [{ stop: stopFresh }],
          getVideoTracks: () => [],
        })
      vi.stubGlobal('isSecureContext', true)
      const original = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
      Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: { getUserMedia },
      })
      vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
      const wrapper = mountView()
      let mounted = true
      try {
        await flushPromises()
        await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
        await flushPromises()
        expect(getUserMedia).toHaveBeenCalledOnce()
        hidden = true
        document.dispatchEvent(new Event('visibilitychange'))
        hidden = false
        document.dispatchEvent(new Event('visibilitychange'))
        await flushPromises()
        expect(getUserMedia).toHaveBeenCalledOnce()
        if (state === 'hidden') {
          hidden = true
          document.dispatchEvent(new Event('visibilitychange'))
        } else if (state === 'unmounted') {
          wrapper.unmount()
          mounted = false
        }
        grantCamera({ getTracks: () => [{ stop: stopLate }] } as unknown as MediaStream)
        await flushPromises()
        expect(stopLate).toHaveBeenCalledOnce()
        expect(getUserMedia).toHaveBeenCalledTimes(state === 'visible' ? 2 : 1)
        expect(stopFresh).not.toHaveBeenCalled()
      } finally {
        if (mounted) wrapper.unmount()
        vi.restoreAllMocks()
        vi.unstubAllGlobals()
        if (original) Object.defineProperty(navigator, 'mediaDevices', original)
        else Reflect.deleteProperty(navigator, 'mediaDevices')
      }
    },
  )

  it('explains insecure Wi-Fi origin without asking for the device camera', async () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const getUserMedia = vi.fn()
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    vi.stubGlobal('isSecureContext', false)
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
      expect(wrapper.text()).toContain('Di HP, buka alamat HTTPS yang valid.')
      expect(getUserMedia).not.toHaveBeenCalled()
      expect(
        wrapper.get('[data-testid="start-enrollment-capture"]').attributes('disabled'),
      ).toBeDefined()
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.unstubAllGlobals()
      if (original) Object.defineProperty(navigator, 'mediaDevices', original)
      else Reflect.deleteProperty(navigator, 'mediaDevices')
    }
  })

  it('does not open the device camera to inspect an enrolled student, but reopens after revoke', async () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const track = Object.assign(new EventTarget(), {
      readyState: 'live',
      enabled: true,
      muted: false,
      stop: vi.fn(),
    })
    const getUserMedia = vi.fn(async () =>
      markRaw({ getTracks: () => [track], getVideoTracks: () => [track] }),
    )
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    })
    vi.stubGlobal('isSecureContext', true)
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    api.listClassEnrollmentStatus.mockResolvedValue([pendingStudent, enrolledStudent])
    api.listFaceTemplates.mockResolvedValueOnce([
      { id: 'active-template', enrollment_batch_id: 'batch-active' },
    ])
    api.revokeFaceTemplate.mockResolvedValueOnce({ id: 'active-template' })
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledOnce()

      await wrapper.get('[data-testid="enrollment-select-student-enrolled"]').trigger('click')
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledOnce()
      expect(track.stop).toHaveBeenCalledOnce()
      expect(wrapper.find('[data-testid="enrollment-camera"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="start-enrollment-capture"]').exists()).toBe(false)

      api.listClassEnrollmentStatus.mockResolvedValueOnce([
        pendingStudent,
        { ...enrolledStudent, template_status: 'needs_reenrollment' },
      ])
      await wrapper.get('[data-testid="revoke-enrollment-template"]').trigger('click')
      await wrapper.get('[data-testid="revoke-reason-input"]').setValue('Acuan lama perlu diganti.')
      await wrapper.get('[data-testid="confirm-revoke-template"]').trigger('click')
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledTimes(2)
      expect(wrapper.get('[data-testid="start-enrollment-capture"]').text()).toContain(
        'gambar baru',
      )
    } finally {
      wrapper.unmount()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
      if (original) Object.defineProperty(navigator, 'mediaDevices', original)
      else Reflect.deleteProperty(navigator, 'mediaDevices')
    }
  })

  it('cancels capture if the visible device camera is muted despite cached video pixels', async () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const track = Object.assign(new EventTarget(), {
      readyState: 'live',
      enabled: true,
      muted: false,
      stop: vi.fn(),
    })
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn(async () =>
          markRaw({ getTracks: () => [track], getVideoTracks: () => [track] }),
        ),
      },
    })
    vi.stubGlobal('isSecureContext', true)
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue()
    vi.useFakeTimers()
    const wrapper = mountView()
    try {
      await flushPromises()
      await wrapper.get('[data-testid="enrollment-source-device"]').setValue('device')
      await flushPromises()
      const video = wrapper.get('[data-testid="enrollment-camera"]')
      Object.defineProperties(video.element, {
        readyState: { configurable: true, value: 2 },
        videoWidth: { configurable: true, value: 640 },
        videoHeight: { configurable: true, value: 480 },
      })
      await video.trigger('loadeddata')
      const identity = '[data-testid="enrollment-identity-confirmation"]'
      const start = '[data-testid="start-enrollment-capture"]'
      await wrapper.get(identity).setValue(true)
      expect(wrapper.get(start).attributes('disabled')).toBeUndefined()
      await wrapper.get(start).trigger('click')

      track.muted = true
      track.dispatchEvent(new Event('mute'))
      await flushPromises()
      expect(wrapper.find('[data-testid="cancel-enrollment-capture"]').exists()).toBe(false)
      expect(wrapper.get(start).attributes('disabled')).toBeDefined()
      expect((wrapper.get(identity).element as HTMLInputElement).checked).toBe(false)
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()

      track.muted = false
      track.dispatchEvent(new Event('unmute'))
      await vi.advanceTimersByTimeAsync(7000)
      await flushPromises()
      expect(api.reviewEnrollmentCaptures).not.toHaveBeenCalled()
      await wrapper.get(identity).setValue(true)
      expect(wrapper.get(start).attributes('disabled')).toBeUndefined()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      vi.restoreAllMocks()
      vi.unstubAllGlobals()
      if (original) Object.defineProperty(navigator, 'mediaDevices', original)
      else Reflect.deleteProperty(navigator, 'mediaDevices')
    }
  })

  it('still reviews browser camera frames without requiring any agent header', async () => {
    const originalMediaDevices = Object.getOwnPropertyDescriptor(navigator, 'mediaDevices')
    const originalSecureContext = Object.getOwnPropertyDescriptor(window, 'isSecureContext')
    const track = { readyState: 'live', enabled: true, muted: false, stop: vi.fn() }
    const fakeStream = markRaw({ getTracks: () => [track], getVideoTracks: () => [track] })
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
      const video = wrapper.get('[data-testid="enrollment-camera"]')
      await wrapper.get('[data-testid="enrollment-identity-confirmation"]').setValue(true)
      expect(
        wrapper.get('[data-testid="start-enrollment-capture"]').attributes('disabled'),
      ).toBeDefined()
      Object.defineProperties(video.element, {
        readyState: { configurable: true, value: 2 },
        videoWidth: { configurable: true, value: 640 },
        videoHeight: { configurable: true, value: 480 },
      })
      await video.trigger('loadeddata')
      await wrapper.get('[data-testid="start-enrollment-capture"]').trigger('click')
      await vi.advanceTimersByTimeAsync(7000)
      await flushPromises()
      expect(api.reviewEnrollmentCaptures).toHaveBeenCalledWith(
        pendingStudent.id,
        [blob, blob, blob, blob],
        expect.any(AbortSignal),
        false,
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
