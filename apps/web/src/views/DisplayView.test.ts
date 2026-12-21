import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Ref } from 'vue'
import type { OverlayFace } from '../components/FaceOverlay.vue'
import DisplayView from './DisplayView.vue'

const api = vi.hoisted(() => ({
  getKioskDisplay: vi.fn(),
  getPublicDisplay: vi.fn(),
  listPublicKioskScreens: vi.fn(
    async (): Promise<
      { device_id: string; display_name: string; camera_label: string | null }[]
    > => [],
  ),
  listPublicLaboratories: vi.fn(async () => [{ id: 'lab-1', code: 'LAB-1', name: 'Lab Kimia 1' }]),
  openKioskDisplaySession: vi.fn(),
  openPublicDisplaySession: vi.fn(),
  rotateKioskDisplaySession: vi.fn(),
  rotatePublicDisplaySession: vi.fn(),
  publicDisplayStreamUrl: (token: string) => `/api/v1/public/display/stream?token=${token}`,
  kioskDisplayStreamUrl: (token: string) => `/api/v1/public/kiosk-display/stream?token=${token}`,
  publicDisplayStreamPath: () => '/api/v1/public/display/stream',
  kioskDisplayStreamPath: () => '/api/v1/public/kiosk-display/stream',
  streamDisplayUpdates: vi.fn(
    async (
      _path: string,
      _token: string,
      _signal: AbortSignal,
      _onEvent: (event: string, data: string, done: () => void) => void,
      _onKeepalive?: () => void,
    ): Promise<void> => {
      void _path
      void _token
      void _signal
      void _onEvent
      void _onKeepalive
      throw new Error('stream off')
    },
  ),
}))

const createVisualWorker = vi.hoisted(() => vi.fn())
const stopVisualWorker = vi.hoisted(() => vi.fn())
const publishVisualFaces = vi.hoisted(() => vi.fn<(faces: OverlayFace[]) => void>())
const failVisualWorker = vi.hoisted(() => vi.fn<() => void>())
const MockApiError = vi.hoisted(
  () =>
    class ApiError extends Error {
      constructor(
        readonly status: number,
        message: string,
      ) {
        super(message)
      }
    },
)

vi.mock('../api/client', () => ({
  ApiError: MockApiError,
  ...api,
}))

vi.mock('../composables/useFaceLandmarks', async () => {
  const { ref, watch } = await import('vue')
  return {
    useFaceLandmarks: (
      _source: unknown,
      enabled: Readonly<Ref<boolean>>,
      options: { frameIntervalMs?: number },
    ) => {
      const faces = ref<OverlayFace[]>([])
      const state = ref<'idle' | 'ready' | 'unavailable'>('idle')
      watch(enabled, (active) => {
        faces.value = []
        if (active) {
          state.value = 'ready'
          createVisualWorker(options)
          publishVisualFaces.mockImplementation((result) => {
            if (enabled.value && state.value === 'ready') faces.value = result
          })
          failVisualWorker.mockImplementation(() => {
            faces.value = []
            state.value = 'unavailable'
          })
        } else {
          state.value = 'idle'
          stopVisualWorker()
        }
      })
      return { faces, state }
    },
  }
})

afterEach(() => {
  window.sessionStorage.removeItem('presensi.display_session.v1')
  api.streamDisplayUpdates.mockReset()
  api.getPublicDisplay.mockReset()
  createVisualWorker.mockClear()
  stopVisualWorker.mockClear()
  publishVisualFaces.mockReset()
  failVisualWorker.mockReset()
})

const snapshot = {
  laboratory_id: 'lab-1',
  laboratory_name: 'Lab Kimia 1',
  session_id: 'session-1',
  subject: 'Uji Larutan',
  class_name: 'Kelas XII MIPA 1',
  status: 'active',
  opened_at: '2026-11-06T06:18:00+00:00',
  present_count: 1,
  late_count: 1,
  total_roster: 3,
  students: [
    {
      student_number: 'S-001',
      full_name: 'Raka Pratama',
      status: 'late',
      recorded_at: '2026-11-06T06:18:00+07:00',
    },
    {
      student_number: 'S-002',
      full_name: 'Sinta Anggraini',
      status: 'present',
      recorded_at: '2026-11-06T06:05:00+07:00',
    },
    { student_number: 'S-003', full_name: 'Budi Santoso', status: 'absent', recorded_at: null },
  ],
}

describe('DisplayView ala Stitch', () => {
  it('membedakan gagal memuat lab dari daftar kosong dan menyediakan percobaan ulang', async () => {
    vi.clearAllMocks()
    api.listPublicLaboratories.mockRejectedValueOnce(new Error('Lab temporarily unavailable'))
    const w = mount(DisplayView)
    try {
      await flushPromises()
      expect(w.text()).toContain('Daftar laboratorium belum dapat dimuat')
      expect(w.text()).not.toContain('Belum ada laboratorium yang tersedia')
      expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()
      await w.get('[data-testid="retry-display-labs"]').trigger('click')
      await flushPromises()
      expect(api.listPublicLaboratories).toHaveBeenCalledTimes(2)
      expect(api.listPublicKioskScreens).toHaveBeenCalledExactlyOnceWith('lab-1')
      expect(w.text()).toContain('Lab Kimia 1')
      expect(w.text()).toContain('Tidak ada layar kiosk terdaftar')
      expect(w.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    } finally {
      w.unmount()
    }
  })

  it('tidak mengganti PIN kiosk dengan PIN lab ketika daftar layar gagal dimuat', async () => {
    vi.clearAllMocks()
    api.listPublicKioskScreens
      .mockRejectedValueOnce(new Error('Screens temporarily unavailable'))
      .mockResolvedValueOnce([
        { device_id: 'device-1', display_name: 'Kiosk Sintetis', camera_label: null },
      ])
    api.openKioskDisplaySession.mockResolvedValueOnce({ display_token: 'tok-kiosk', snapshot })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      expect(w.text()).toContain('Daftar layar belum dapat dimuat')
      expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      expect(api.openPublicDisplaySession).not.toHaveBeenCalled()
      expect(api.openKioskDisplaySession).not.toHaveBeenCalled()
      await w.get('[data-testid="retry-display-kiosks"]').trigger('click')
      await flushPromises()
      expect(api.listPublicKioskScreens.mock.calls).toEqual([['lab-1'], ['lab-1']])
      expect(w.text()).toContain('Gunakan PIN kiosk layar ini')
      expect(w.get<HTMLInputElement>('[data-testid="display-pin-input"]').element.value).toBe('')
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      expect(api.openKioskDisplaySession).toHaveBeenCalledExactlyOnceWith('device-1', '1234')
      expect(api.openPublicDisplaySession).not.toHaveBeenCalled()
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
    } finally {
      w.unmount()
    }
  })

  it('tidak memakai daftar layar yang terlambat dari lab lama setelah ganti lab', async () => {
    vi.clearAllMocks()
    api.listPublicLaboratories.mockResolvedValueOnce([
      { id: 'lab-1', code: 'LAB-1', name: 'Lab A' },
      { id: 'lab-2', code: 'LAB-2', name: 'Lab B' },
    ])
    type Options = { device_id: string; display_name: string; camera_label: string | null }[]
    let finishSecondLab!: (value: Options) => void
    api.listPublicKioskScreens
      .mockResolvedValueOnce([
        { device_id: 'dev-a', display_name: 'Layar Lama Lab A', camera_label: null },
      ])
      .mockReturnValueOnce(new Promise((resolve) => (finishSecondLab = resolve)))
      .mockResolvedValueOnce([
        { device_id: 'dev-a-refresh', display_name: 'Layar Baru Lab A', camera_label: null },
      ])
    const w = mount(DisplayView)
    try {
      await flushPromises()
      // Switch to Lab B, return to Lab A while its lookup is pending, then deliver B last.
      await w.get('input[name="kiosk-lab"][value="lab-2"]').setValue(true)
      await w.get('input[name="kiosk-lab"][value="lab-1"]').setValue(true)
      await flushPromises()
      expect(w.text()).toContain('Layar Baru Lab A')
      finishSecondLab([
        { device_id: 'late-b', display_name: 'Layar Terlambat', camera_label: null },
      ])
      await flushPromises()
      expect(w.text()).toContain('Layar Baru Lab A')
      expect(w.text()).not.toContain('Layar Terlambat')
      expect(
        w.get<HTMLInputElement>('input[name="kiosk-cam"][value="dev-a-refresh"]').element.checked,
      ).toBe(true)
    } finally {
      w.unmount()
    }
  })

  it('memulihkan kiosk yang sudah terpasang meski kedua daftar publik gagal dimuat', async () => {
    vi.clearAllMocks()
    const token = 'tok-restored-kiosk-fixture'
    window.sessionStorage.setItem(
      'presensi.display_session.v1',
      JSON.stringify({
        token,
        laboratoryId: 'lab-1',
        deviceId: 'device-1',
        expiresAt: Date.now() + 3600000,
      }),
    )
    api.listPublicLaboratories.mockRejectedValueOnce(new Error('Network lab catalog'))
    api.listPublicKioskScreens.mockRejectedValueOnce(new Error('Network kiosk catalog'))
    api.getKioskDisplay.mockResolvedValueOnce(snapshot)
    const w = mount(DisplayView)
    try {
      await flushPromises()
      expect(api.getKioskDisplay).toHaveBeenCalledWith(token, true, expect.any(AbortSignal))
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
      expect(w.find('[data-testid="display-pin-input"]').exists()).toBe(false)
      expect(api.openKioskDisplaySession).not.toHaveBeenCalled()
      expect(api.openPublicDisplaySession).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  })

  describe('pemulihan snapshot sesi kiosk', () => {
    const sessionKey = 'presensi.display_session.v1'
    const token = 'tok-restored-display-fixture'

    afterEach(() => {
      api.getKioskDisplay.mockReset()
      api.getPublicDisplay.mockReset()
      api.streamDisplayUpdates.mockReset()
    })

    function saveSession(deviceId = 'device-1', lifetimeMs = 3600000): string {
      const raw = JSON.stringify({
        token,
        laboratoryId: 'lab-1',
        deviceId,
        expiresAt: Date.now() + lifetimeMs,
      })
      window.sessionStorage.setItem(sessionKey, raw)
      return raw
    }

    it.each(['manual', 'moved', 'background'])(
      'preserves restore safeguards and focus (%s)',
      async (mode) => {
        vi.useFakeTimers()
        const elsewhere = document.createElement('button')
        document.body.appendChild(elsewhere)
        vi.clearAllMocks()
        const persisted = saveSession()
        let deliver!: (value: typeof snapshot) => void
        api.getKioskDisplay
          .mockRejectedValueOnce(new MockApiError(503, 'Server sedang tidak tersedia'))
          .mockReturnValueOnce(new Promise((resolve) => (deliver = resolve)))
        api.streamDisplayUpdates.mockReturnValueOnce(new Promise(() => {}))
        const w = mount(DisplayView, { attachTo: document.body })
        try {
          await flushPromises()
          expect(w.get('[role="alert"]').text()).toContain('Koneksi layar belum pulih')
          expect(w.find('[data-testid="display-pin-input"]').exists()).toBe(false)
          expect(window.sessionStorage.getItem(sessionKey)).toBe(persisted)
          const retry = w.get<HTMLButtonElement>('[data-testid="retry-display-restore"]')
          retry.element.focus()
          expect(document.activeElement).toBe(retry.element)
          if (mode === 'background') {
            await vi.advanceTimersByTimeAsync(5000)
          } else {
            await retry.trigger('click')
            await retry.trigger('click')
          }
          if (mode === 'moved') elsewhere.focus()
          expect(api.getKioskDisplay.mock.calls).toEqual([
            [token, true, expect.any(AbortSignal)],
            [token, true, expect.any(AbortSignal)],
          ])
          expect(api.getPublicDisplay).not.toHaveBeenCalled()
          expect(api.streamDisplayUpdates).not.toHaveBeenCalled()
          deliver(snapshot)
          await flushPromises()
          expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
          expect(w.find('[data-testid="retry-display-restore"]').exists()).toBe(false)
          expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(1)
          expect(api.openKioskDisplaySession).not.toHaveBeenCalled()
          expect(api.openPublicDisplaySession).not.toHaveBeenCalled()
          expect(api.rotateKioskDisplaySession).not.toHaveBeenCalled()
          expect(document.activeElement).toBe(
            mode === 'manual'
              ? w.get('[data-testid="display-board"]').element
              : mode === 'moved'
                ? elsewhere
                : document.body,
          )
        } finally {
          w.unmount()
          elsewhere.remove()
          vi.useRealTimers()
        }
      },
    )

    it('mencoba baca ulang otomatis untuk sesi lab tanpa membuka sesi baru', async () => {
      vi.clearAllMocks()
      vi.useFakeTimers()
      saveSession('')
      api.getPublicDisplay
        .mockRejectedValueOnce(new MockApiError(0, 'Network'))
        .mockRejectedValueOnce(new MockApiError(503, 'Unavailable'))
        .mockResolvedValueOnce(snapshot)
      api.streamDisplayUpdates.mockReturnValueOnce(new Promise(() => {}))
      const w = mount(DisplayView)
      try {
        await flushPromises()
        expect(api.getPublicDisplay).toHaveBeenCalledExactlyOnceWith(
          token,
          true,
          expect.any(AbortSignal),
        )
        await vi.advanceTimersByTimeAsync(5000)
        expect(api.getPublicDisplay).toHaveBeenCalledTimes(2)
        await vi.advanceTimersByTimeAsync(9999)
        expect(api.getPublicDisplay).toHaveBeenCalledTimes(2)
        await vi.advanceTimersByTimeAsync(1)
        expect(api.getPublicDisplay).toHaveBeenCalledTimes(3)
        expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
        expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(1)
        expect(api.openPublicDisplaySession).not.toHaveBeenCalled()
      } finally {
        w.unmount()
        vi.useRealTimers()
      }
    })

    it('mengakhiri pemulihan setelah server menolak token dengan 401', async () => {
      vi.clearAllMocks()
      vi.useFakeTimers()
      saveSession()
      api.getKioskDisplay
        .mockRejectedValueOnce(new MockApiError(503, 'Unavailable'))
        .mockRejectedValueOnce(new MockApiError(401, 'Session invalid'))
      const w = mount(DisplayView)
      try {
        await flushPromises()
        await vi.advanceTimersByTimeAsync(5000)
        expect(w.get('[role="alert"]').text()).toContain('Sesi layar perlu diaktifkan kembali')
        expect(w.find('[data-testid="display-pin-input"]').exists()).toBe(true)
        expect(window.sessionStorage.getItem(sessionKey)).toBeNull()
        await vi.advanceTimersByTimeAsync(30_000)
        expect(api.getKioskDisplay).toHaveBeenCalledTimes(2)
        expect(api.streamDisplayUpdates).not.toHaveBeenCalled()
        expect(api.openKioskDisplaySession).not.toHaveBeenCalled()
      } finally {
        w.unmount()
        vi.useRealTimers()
      }
    })

    it('mengabaikan hasil snapshot yang tiba setelah sesi tersimpan benar-benar kedaluwarsa', async () => {
      vi.clearAllMocks()
      vi.useFakeTimers()
      saveSession('device-1', 2000)
      api.listPublicKioskScreens.mockResolvedValueOnce([
        { device_id: 'device-1', display_name: 'Layar Uji', camera_label: null },
      ])
      let deliver!: (value: typeof snapshot) => void
      api.getKioskDisplay.mockReturnValueOnce(new Promise((resolve) => (deliver = resolve)))
      const w = mount(DisplayView)
      try {
        await flushPromises()
        expect(api.getKioskDisplay).toHaveBeenCalledExactlyOnceWith(
          token,
          true,
          expect.any(AbortSignal),
        )
        const signal = api.getKioskDisplay.mock.calls[0][2] as AbortSignal
        expect(signal.aborted).toBe(false)
        await vi.advanceTimersByTimeAsync(2000)
        expect(signal.aborted).toBe(true)
        expect(w.get('[role="alert"]').text()).toContain('Sesi layar perlu diaktifkan kembali')
        expect(w.get('[data-testid="display-pin-input"]').attributes('disabled')).toBeUndefined()
        deliver(snapshot)
        await flushPromises()
        expect(w.find('[data-testid="display-board"]').exists()).toBe(false)
        expect(window.sessionStorage.getItem(sessionKey)).toBeNull()
        expect(api.streamDisplayUpdates).not.toHaveBeenCalled()
      } finally {
        w.unmount()
        vi.useRealTimers()
      }
    })

    it('membatalkan snapshot yang belum selesai ketika halaman ditutup', async () => {
      vi.clearAllMocks()
      vi.useFakeTimers()
      saveSession()
      api.getKioskDisplay.mockReturnValueOnce(new Promise(() => {}))
      const w = mount(DisplayView)
      try {
        await flushPromises()
        const signal = api.getKioskDisplay.mock.calls[0][2] as AbortSignal | undefined
        expect(signal?.aborted).toBe(false)
        w.unmount()
        expect(signal?.aborted).toBe(true)
        await vi.advanceTimersByTimeAsync(60_000)
        expect(api.getKioskDisplay).toHaveBeenCalledTimes(1)
        expect(api.streamDisplayUpdates).not.toHaveBeenCalled()
        expect(window.sessionStorage.getItem(sessionKey)).not.toBeNull()
      } finally {
        if (w.exists()) w.unmount()
        vi.useRealTimers()
      }
    })
  })

  it('menampilkan nama singkat tanpa NIS untuk hasil polling yang masih baru', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok',
      snapshot: {
        ...snapshot,
        students: [
          { ...snapshot.students[0], recorded_at: new Date().toISOString() },
          ...snapshot.students.slice(1),
        ],
      },
    })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      const board = w.find('[data-testid="display-board"]')
      expect(board.exists()).toBe(true)
      // nama singkat ala Stitch, bukan NIS penuh
      expect(board.text()).toContain('Raka P.')
      expect(board.text()).not.toContain('S-001')
      expect(w.get('[data-testid="display-session-state"]').text()).toContain(
        'Sesi aktif · sudah dibuka',
      )
      expect(w.get('[data-testid="display-session-details"]').text()).toContain(
        'Uji Larutan · Kelas XII MIPA 1 · Lab Kimia 1',
      )
      expect(w.get('[data-testid="display-session-opened"]').text()).toContain('Dibuka')
      // sorotan hasil terakhir = Raka (terbaru) dengan badge TERLAMBAT
      const spotlight = w.find('[data-testid="display-spotlight"]')
      expect(spotlight.exists()).toBe(true)
      expect(spotlight.text()).toContain('Raka P.')
      expect(spotlight.text()).toContain('TERLAMBAT')
    } finally {
      w.unmount()
    }
  })

  it('menampilkan status belum dibuka ketika belum ada sesi aktif', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-no-session',
      snapshot: {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: null,
        subject: null,
        class_name: null,
        status: null,
        opened_at: null,
        present_count: 0,
        late_count: 0,
        total_roster: 0,
        students: [],
      },
    })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()

      expect(w.get('[data-testid="display-session-state"]').text()).toContain(
        'Belum ada sesi aktif',
      )
      expect(w.get('[data-testid="display-recognition-status"]').text()).toContain(
        'Menunggu guru atau laboran membuka sesi presensi.',
      )
      expect(w.findAll('[data-testid="display-session-state"]')).toHaveLength(1)
      expect(w.find('[data-testid="display-session-opened"]').exists()).toBe(false)
    } finally {
      w.unmount()
    }
  })

  it('menunggu sesi tanpa menjalankan model visual di kiosk publik', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-face-without-session',
      snapshot: {
        ...snapshot,
        session_id: null,
        subject: null,
        class_name: null,
        status: null,
        opened_at: null,
        total_roster: 0,
        students: [],
      },
    })
    const wrapper = mount(DisplayView)
    try {
      await flushPromises()
      await wrapper.get('[data-testid="display-pin-input"]').setValue('1234')
      await wrapper.get('form').trigger('submit.prevent')
      await flushPromises()
      expect(wrapper.get('[data-testid="display-board"]').text()).toContain('Menunggu sesi')
      expect(wrapper.get('[data-testid="display-recognition-status"]').text()).toContain(
        'Menunggu guru atau laboran membuka sesi presensi.',
      )
      expect(wrapper.find('[data-testid="face-overlay"]').exists()).toBe(false)
      expect(createVisualWorker).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('memulihkan sesi kiosk setelah refresh tanpa meminta PIN lagi', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-refresh-session',
      expires_in_seconds: 3600,
      snapshot,
    })
    const firstPage = mount(DisplayView)
    await flushPromises()
    await firstPage.get('[data-testid="display-pin-input"]').setValue('1234')
    await firstPage.get('form').trigger('submit.prevent')
    await flushPromises()
    firstPage.unmount()

    expect(window.sessionStorage.getItem('presensi.display_session.v1')).toContain(
      'tok-refresh-session',
    )
    expect(window.sessionStorage.getItem('presensi.display_session.v1')).not.toContain('1234')
    api.getPublicDisplay.mockResolvedValueOnce(snapshot)
    const refreshedPage = mount(DisplayView)
    await flushPromises()
    await flushPromises()

    expect(api.getPublicDisplay).toHaveBeenCalledWith(
      'tok-refresh-session',
      true,
      expect.any(AbortSignal),
    )
    expect(refreshedPage.find('[data-testid="display-board"]').exists()).toBe(true)
    expect(refreshedPage.find('[data-testid="display-pin-input"]').exists()).toBe(false)
    refreshedPage.unmount()
  })

  it('menampilkan jadwal dan kelas yang sedang berlangsung sebelum sesi dibuka', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-scheduled-session',
      snapshot: {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: null,
        subject: 'Praktikum Larutan',
        class_name: 'Kelas XI MIPA 2',
        status: 'scheduled',
        opened_at: null,
        present_count: 0,
        late_count: 0,
        total_roster: 0,
        students: [],
      },
    })
    const w = mount(DisplayView)
    await flushPromises()
    await w.find('[data-testid="display-pin-input"]').setValue('1234')
    await w.find('form').trigger('submit.prevent')
    await flushPromises()

    expect(w.get('[data-testid="display-session-state"]').text()).toContain(
      'Jadwal menunggu dibuka',
    )
    expect(w.get('[data-testid="display-session-details"]').text()).toContain(
      'Praktikum Larutan · Kelas XI MIPA 2 · Lab Kimia 1',
    )
    expect(w.get('[data-testid="display-session-opened"]').text()).toContain(
      'Belum dibuka oleh guru atau laboran',
    )
  })
})

describe('DisplayView fullscreen', () => {
  async function mountActiveBoard() {
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-full', snapshot })
    const wrapper = mount(DisplayView)
    await flushPromises()
    await wrapper.find('[data-testid="display-pin-input"]').setValue('1234')
    await wrapper.find('form').trigger('submit.prevent')
    await flushPromises()
    return wrapper
  }

  it('menampilkan tombol fullscreen sejak layar aktivasi', async () => {
    const wrapper = mount(DisplayView)
    await flushPromises()
    const button = wrapper.get('[data-testid="display-activation-fullscreen"]')
    expect(button.attributes('aria-label')).toBe('Masuk layar penuh')
    expect(button.get('.st-material-icon').text()).toBe('fullscreen')
    wrapper.unmount()
  })

  it('meminta fullscreen dari klik aktivasi sebelum menunggu respons PIN', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-gesture', snapshot })
    const wrapper = mount(DisplayView)
    await flushPromises()
    const requestFullscreen = vi.fn(async () => undefined)
    Object.defineProperty(wrapper.element, 'requestFullscreen', {
      configurable: true,
      value: requestFullscreen,
    })
    await wrapper.get('[data-testid="display-pin-input"]').setValue('1234')
    await wrapper.get('form').trigger('submit.prevent')
    await flushPromises()

    expect(requestFullscreen).toHaveBeenCalledWith({ navigationUI: 'hide' })
    wrapper.unmount()
  })

  it('masuk dan keluar fullscreen browser dari tombol kiosk', async () => {
    const originalFullscreenElement = Object.getOwnPropertyDescriptor(document, 'fullscreenElement')
    const originalExitFullscreen = Object.getOwnPropertyDescriptor(document, 'exitFullscreen')
    let fullscreenElement: Element | null = null
    Object.defineProperty(document, 'fullscreenElement', {
      configurable: true,
      get: () => fullscreenElement,
    })
    const exitFullscreen = vi.fn(async () => {
      fullscreenElement = null
    })
    Object.defineProperty(document, 'exitFullscreen', {
      configurable: true,
      value: exitFullscreen,
    })

    const wrapper = await mountActiveBoard()
    const requestFullscreen = vi.fn(async () => {
      fullscreenElement = wrapper.element
    })
    Object.defineProperty(wrapper.element, 'requestFullscreen', {
      configurable: true,
      value: requestFullscreen,
    })
    try {
      const enterButton = wrapper.get('[data-testid="display-fullscreen-toggle"]')
      await enterButton?.trigger('click')
      await flushPromises()
      expect(requestFullscreen).toHaveBeenCalledOnce()
      expect(wrapper.text()).toContain('Keluar layar penuh')
      expect(
        wrapper.get('[data-testid="display-fullscreen-toggle"] .st-material-icon').text(),
      ).toBe('fullscreen_exit')

      const exitButton = wrapper.get('[data-testid="display-fullscreen-toggle"]')
      await exitButton?.trigger('click')
      await flushPromises()
      expect(exitFullscreen).toHaveBeenCalledOnce()
      expect(wrapper.text()).toContain('Masuk layar penuh')
      expect(
        wrapper.get('[data-testid="display-fullscreen-toggle"] .st-material-icon').text(),
      ).toBe('fullscreen')
      const changeScreenButton = wrapper.get('[data-testid="display-change-screen"]')
      expect(changeScreenButton.attributes('aria-label')).toBe('Ganti layar')
      expect(changeScreenButton.get('.st-material-icon').text()).toBe('close')
    } finally {
      wrapper.unmount()
      if (originalFullscreenElement) {
        Object.defineProperty(document, 'fullscreenElement', originalFullscreenElement)
      } else {
        Reflect.deleteProperty(document, 'fullscreenElement')
      }
      if (originalExitFullscreen) {
        Object.defineProperty(document, 'exitFullscreen', originalExitFullscreen)
      } else {
        Reflect.deleteProperty(document, 'exitFullscreen')
      }
    }
  })

  it('menampilkan pesan bila Chrome menolak fullscreen', async () => {
    const originalFullscreenElement = Object.getOwnPropertyDescriptor(document, 'fullscreenElement')
    Object.defineProperty(document, 'fullscreenElement', {
      configurable: true,
      value: null,
    })
    const wrapper = await mountActiveBoard()
    Object.defineProperty(wrapper.element, 'requestFullscreen', {
      configurable: true,
      value: vi.fn(async () => {
        throw new Error('fullscreen denied')
      }),
    })
    try {
      const button = wrapper.get('[data-testid="display-fullscreen-toggle"]')
      await button?.trigger('click')
      await flushPromises()
      expect(wrapper.get('[data-testid="fullscreen-error"]').text()).toContain(
        'jalankan Chrome dalam mode kiosk',
      )
    } finally {
      wrapper.unmount()
      if (originalFullscreenElement) {
        Object.defineProperty(document, 'fullscreenElement', originalFullscreenElement)
      } else {
        Reflect.deleteProperty(document, 'fullscreenElement')
      }
    }
  })
})

type DisplayStreamHandler = Parameters<typeof api.streamDisplayUpdates>[3]

function pushTestSnapshot(handler: DisplayStreamHandler, subject: string): void {
  handler(
    'snapshot',
    JSON.stringify({
      laboratory_id: 'lab-1',
      laboratory_name: 'Lab Kimia 1',
      session_id: 'session-1',
      subject,
      status: 'active',
      total_roster: 3,
      present_count: 1,
      late_count: 1,
      waiting_count: 1,
      spotlight: null,
    }),
    () => undefined,
  )
}

describe('DisplayView realtime (SSE + video lokal)', () => {
  class FakeEventSource {
    static instances: FakeEventSource[] = []
    url: string
    handlers: Record<string, ((ev: { data: string }) => void)[]> = {}
    onmessage: ((ev: { data: string }) => void) | null = null
    onerror: (() => void) | null = null
    closed = false
    constructor(url: string) {
      this.url = url
      FakeEventSource.instances.push(this)
    }
    addEventListener(type: string, cb: (ev: { data: string }) => void): void {
      this.handlers[type] = [...(this.handlers[type] ?? []), cb]
    }
    emit(type: string, data: unknown): void {
      for (const cb of this.handlers[type] ?? []) cb({ data: JSON.stringify(data) })
    }
    fail(): void {
      this.onerror?.()
    }
    close(): void {
      this.closed = true
    }
  }

  it('refreshes the kiosk by polling after the primary SSE stream closes cleanly', async () => {
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-eof', snapshot })
    api.streamDisplayUpdates.mockImplementationOnce(async (_path, _token, _signal, onEvent) => {
      onEvent(
        'snapshot',
        JSON.stringify({
          laboratory_id: 'lab-1',
          laboratory_name: 'Lab Kimia 1',
          session_id: 'session-1',
          subject: 'Snapshot sebelum EOF',
          status: 'active',
          total_roster: 3,
          present_count: 1,
          late_count: 1,
          waiting_count: 1,
          spotlight: null,
        }),
        () => undefined,
      )
      // A reverse proxy can close a valid SSE body without rejecting fetch.
    })
    api.getPublicDisplay.mockResolvedValueOnce({ ...snapshot, subject: 'Snapshot polling baru' })
    vi.useFakeTimers()
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(5000)
      await flushPromises()
      expect(api.getPublicDisplay).toHaveBeenCalledWith('tok-eof')
      expect(w.get('[data-testid="display-board"]').text()).toContain('Snapshot polling baru')
    } finally {
      w.unmount()
      vi.useRealTimers()
    }
  })

  it('reconnects authenticated SSE after clean EOF and ignores a late polling response', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', FakeEventSource)
    FakeEventSource.instances = []
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-recovery', snapshot })
    api.streamDisplayUpdates
      .mockResolvedValueOnce(undefined)
      .mockImplementationOnce(() => new Promise(() => undefined))
    let finishPoll!: (result: typeof snapshot) => void
    api.getPublicDisplay.mockImplementationOnce(
      () => new Promise<typeof snapshot>((resolve) => (finishPoll = resolve)),
    )
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      expect(w.text()).toContain('Pembaruan langsung terputus')

      await vi.advanceTimersByTimeAsync(5000)
      expect(api.getPublicDisplay).toHaveBeenCalledTimes(1)
      expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(2)
      const [path, token, , onEvent] = api.streamDisplayUpdates.mock.calls[1]
      expect(path).toBe('/api/v1/public/display/stream')
      expect(token).toBe('tok-recovery')
      expect(FakeEventSource.instances).toHaveLength(0)
      onEvent('snapshot', '{}', () => undefined)
      await flushPromises()
      expect(w.text()).toContain('Pembaruan langsung terputus')

      pushTestSnapshot(onEvent, 'Snapshot SSE kembali')
      await flushPromises()
      expect(w.text()).not.toContain('Pembaruan langsung terputus')
      finishPoll({ ...snapshot, subject: 'Polling yang sudah basi' })
      await vi.advanceTimersByTimeAsync(10000)
      expect(api.getPublicDisplay).toHaveBeenCalledTimes(1)
      expect(w.get('[data-testid="display-board"]').text()).toContain('Snapshot SSE kembali')
      expect(w.text()).not.toContain('Polling yang sudah basi')
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })

  it('keeps established SSE alive on Core ping, then recovers from silence', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', FakeEventSource)
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-stalled', snapshot })
    api.streamDisplayUpdates.mockImplementationOnce(() => new Promise(() => undefined))
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      const [, , signal, handler, ping] = api.streamDisplayUpdates.mock.calls[0]
      pushTestSnapshot(handler, 'Snapshot pertama')
      await vi.advanceTimersByTimeAsync(15_000)
      if (!ping) throw new Error('Missing keepalive callback')
      ping()
      await vi.advanceTimersByTimeAsync(39_999)
      expect(signal.aborted).toBe(false)
      expect(api.getPublicDisplay).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      expect(signal.aborted).toBe(true)
      expect(w.text()).toContain('Pembaruan langsung terputus')
      pushTestSnapshot(handler, 'Snapshot usang')
      expect(w.text()).not.toContain('Snapshot usang')
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })

  it('starts snapshot polling when the initial authenticated SSE stalls silently', async () => {
    vi.useFakeTimers()
    vi.stubGlobal('EventSource', FakeEventSource)
    FakeEventSource.instances = []
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-initial', snapshot })
    api.streamDisplayUpdates
      .mockImplementationOnce(() => new Promise(() => undefined))
      .mockImplementationOnce(() => new Promise(() => undefined))
    api.getPublicDisplay.mockResolvedValueOnce({
      ...snapshot,
      subject: 'Pembaruan dari polling',
      total_roster: 4,
      present_count: 2,
      late_count: 1,
      students: [],
    })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      const [, , pendingSignal, pendingHandler] = api.streamDisplayUpdates.mock.calls[0]
      await vi.advanceTimersByTimeAsync(7999)
      expect(pendingSignal.aborted).toBe(false)
      expect(api.getPublicDisplay).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1)
      expect(pendingSignal.aborted).toBe(true)
      expect(w.text()).toContain('Pembaruan langsung terputus')
      pushTestSnapshot(pendingHandler, 'Snapshot awal yang terlambat')
      await vi.advanceTimersByTimeAsync(5000)
      expect(w.text()).not.toContain('Snapshot awal yang terlambat')
      expect(w.text()).toContain('Pembaruan dari polling')
      expect(w.text()).toContain('Hadir 2 · Terlambat 1 · Menunggu 1 dari 4')
      expect(api.getPublicDisplay).toHaveBeenCalledExactlyOnceWith('tok-initial')
      expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(2)
      expect(FakeEventSource.instances).toHaveLength(0)
      const [, , , retryHandler] = api.streamDisplayUpdates.mock.calls[1]
      retryHandler(
        'snapshot',
        JSON.stringify({
          laboratory_id: snapshot.laboratory_id,
          laboratory_name: snapshot.laboratory_name,
          session_id: snapshot.session_id,
          subject: 'Snapshot setelah tersambung lagi',
          status: 'active',
          total_roster: 4,
          present_count: 2,
          late_count: 1,
          waiting_count: 1,
          spotlight: null,
        }),
        () => undefined,
      )
      await vi.advanceTimersByTimeAsync(10000)
      expect(w.text()).toContain('Snapshot setelah tersambung lagi')
      expect(w.text()).toContain('Hadir 2 · Terlambat 1 · Menunggu 1 dari 4')
      expect(w.text()).not.toContain('Pembaruan langsung terputus')
      expect(api.getPublicDisplay).toHaveBeenCalledTimes(1)
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
      vi.useRealTimers()
    }
  })

  it('times out a hanging SSE retry and does not accept its callbacks or overlap polls', async () => {
    vi.useFakeTimers()
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-timeout', snapshot })
    api.streamDisplayUpdates
      .mockResolvedValueOnce(undefined)
      .mockImplementationOnce(() => new Promise(() => undefined))
      .mockImplementationOnce(() => new Promise(() => undefined))
    api.getPublicDisplay.mockImplementationOnce(() => new Promise(() => undefined))
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()

      await vi.advanceTimersByTimeAsync(5000)
      const [, , firstRetrySignal, abandonedHandler] = api.streamDisplayUpdates.mock.calls[1]
      expect(firstRetrySignal.aborted).toBe(false)
      await vi.advanceTimersByTimeAsync(8000)
      expect(firstRetrySignal.aborted).toBe(true)
      pushTestSnapshot(abandonedHandler, 'Snapshot koneksi yang ditinggalkan')
      await vi.advanceTimersByTimeAsync(9999)
      expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(2)
      expect(api.getPublicDisplay).toHaveBeenCalledTimes(1)
      expect(w.text()).not.toContain('Snapshot koneksi yang ditinggalkan')
      await vi.advanceTimersByTimeAsync(1)
      expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(3)
      expect(api.streamDisplayUpdates.mock.calls[2][2].aborted).toBe(false)
    } finally {
      w.unmount()
      vi.useRealTimers()
    }
    expect(api.streamDisplayUpdates.mock.calls[2][2].aborted).toBe(true)
  })

  it('memakai stream SSE tanpa daftar roster dan menampilkan hasil push', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    let streamHandler: ((event: string, data: string, done: () => void) => void) | null = null
    api.streamDisplayUpdates.mockImplementationOnce(
      async (
        _path: string,
        _token: string,
        _signal: AbortSignal,
        onEvent: (event: string, data: string, done: () => void) => void,
      ) => {
        streamHandler = onEvent
        await new Promise(() => undefined)
      },
    )
    try {
      api.openPublicDisplaySession.mockResolvedValueOnce({
        display_token: 'tok-live',
        snapshot,
      })
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      // Jalur utama: fetch + header Authorization, bukan EventSource query-token.
      expect(api.streamDisplayUpdates).toHaveBeenCalled()
      const call = api.streamDisplayUpdates.mock.calls[0] as unknown[]
      expect(String(call[0])).toContain('/display/stream')
      expect(call[1]).toBe('tok-live')
      expect(FakeEventSource.instances).toHaveLength(0)
      // roster tidak lagi dirender di layar kiosk
      expect(w.find('[data-testid="display-board"]').text()).not.toContain('S-001')
      // push snapshot ringan lewat SSE
      expect(streamHandler).not.toBeNull()
      streamHandler!(
        'snapshot',
        JSON.stringify({
          laboratory_id: 'lab-1',
          laboratory_name: 'Lab Kimia 1',
          session_id: 'ses-1',
          subject: 'Uji Larutan',
          status: 'active',
          opened_at: null,
          present_count: 2,
          late_count: 0,
          waiting_count: 1,
          total_roster: 3,
          spotlight: {
            full_name: 'Sinta Anggraini',
            status: 'present',
            recorded_at: new Date().toISOString(),
          },
          server_time: new Date().toISOString(),
        }),
        () => undefined,
      )
      await flushPromises()
      const board = w.find('[data-testid="display-board"]')
      expect(board.text()).toContain('Sinta A.')
      expect(board.text()).toContain('HADIR')
      expect(board.text()).not.toContain('S-002')
    } finally {
      g['EventSource'] = realES
    }
  })

  it('jatuh kembali ke polling saat SSE gagal', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    try {
      api.openPublicDisplaySession.mockResolvedValueOnce({
        display_token: 'tok-fallback',
        snapshot,
      })
      api.getPublicDisplay.mockResolvedValueOnce(snapshot)
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      FakeEventSource.instances[0].fail()
      await flushPromises()
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
      expect(w.find('[data-testid="display-board"]').text()).not.toContain('Raka P.')
      expect(w.get('[data-testid="display-session-stats"]').text()).toContain('Terlambat 1')
    } finally {
      g['EventSource'] = realES
    }
  })
})

describe('DisplayView rotasi token', () => {
  const healthyStream: typeof api.streamDisplayUpdates = vi.fn(
    (_path, _token, _signal, handler) => {
      pushTestSnapshot(handler, snapshot.subject)
      return new Promise(() => undefined)
    },
  )

  class FakeES2 {
    static instances: FakeES2[] = []
    url: string
    handlers: Record<string, ((ev: { data: string }) => void)[]> = {}
    onerror: (() => void) | null = null
    constructor(url: string) {
      this.url = url
      FakeES2.instances.push(this)
    }
    addEventListener(type: string, cb: (ev: { data: string }) => void): void {
      this.handlers[type] = [...(this.handlers[type] ?? []), cb]
    }
    close(): void {}
  }

  it('retries a transient token rotation failure without resetting the active kiosk', async () => {
    vi.useFakeTimers()
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-before-retry',
      expires_in_seconds: 40,
      snapshot,
    })
    api.rotatePublicDisplaySession
      .mockRejectedValueOnce(new Error('offline temporarily'))
      .mockResolvedValueOnce({
        display_token: 'tok-after-retry',
        expires_in_seconds: 40,
        snapshot: { ...snapshot, subject: 'Sesi setelah rotasi' },
      })
    api.streamDisplayUpdates
      .mockImplementationOnce(healthyStream)
      .mockImplementationOnce(() => new Promise(() => undefined))
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()

      await vi.advanceTimersByTimeAsync(20000)
      expect(api.rotatePublicDisplaySession).toHaveBeenCalledExactlyOnceWith(
        'tok-before-retry',
        expect.any(AbortSignal),
      )
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
      expect(api.streamDisplayUpdates.mock.calls[0][2].aborted).toBe(false)
      await vi.advanceTimersByTimeAsync(5000)
      expect(api.rotatePublicDisplaySession).toHaveBeenCalledTimes(2)
      expect(api.streamDisplayUpdates.mock.calls[0][2].aborted).toBe(true)
      expect(api.streamDisplayUpdates.mock.calls[1][1]).toBe('tok-after-retry')
      pushTestSnapshot(api.streamDisplayUpdates.mock.calls[0][3], 'Snapshot token lama')
      await flushPromises()
      expect(w.get('[data-testid="display-board"]').text()).toContain('Sesi setelah rotasi')
      expect(w.text()).not.toContain('Snapshot token lama')
    } finally {
      w.unmount()
      vi.useRealTimers()
    }
  })

  it('stops transient token rotation retries at expiration and asks for a new PIN', async () => {
    vi.useFakeTimers()
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-expiring',
      expires_in_seconds: 12,
      snapshot,
    })
    api.rotatePublicDisplaySession
      .mockRejectedValueOnce(new Error('offline'))
      .mockRejectedValueOnce(new Error('still offline'))
    api.streamDisplayUpdates.mockImplementationOnce(healthyStream)
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(12000)
      expect(api.rotatePublicDisplaySession).toHaveBeenCalledTimes(2)
      expect(w.find('[data-testid="display-board"]').exists()).toBe(false)
      expect(w.text()).toContain('Minta petugas memasukkan PIN')
      await vi.advanceTimersByTimeAsync(60000)
      expect(api.rotatePublicDisplaySession).toHaveBeenCalledTimes(2)
    } finally {
      w.unmount()
      vi.useRealTimers()
    }
  })

  it('expires the board and ignores a late rotation if the response remains pending', async () => {
    vi.useFakeTimers()
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-expiring-pending',
      expires_in_seconds: 12,
      snapshot,
    })
    let finishRotation!: (value: unknown) => void
    api.rotatePublicDisplaySession.mockReturnValueOnce(
      new Promise((resolve) => (finishRotation = resolve)),
    )
    api.streamDisplayUpdates.mockImplementationOnce(healthyStream)
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.get('[data-testid="display-pin-input"]').setValue('1234')
      await w.get('form').trigger('submit.prevent')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(6000)
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
      expect(api.rotatePublicDisplaySession).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(6000)
      expect(w.find('[data-testid="display-board"]').exists()).toBe(false)
      expect(w.text()).toContain('Minta petugas memasukkan PIN')
      expect(api.rotatePublicDisplaySession.mock.calls[0][1].aborted).toBe(true)
      finishRotation({
        display_token: 'tok-too-late',
        expires_in_seconds: 12,
        snapshot: { ...snapshot, subject: 'Tidak boleh tampil' },
      })
      await flushPromises()
      expect(w.find('[data-testid="display-board"]').exists()).toBe(false)
      expect(w.text()).not.toContain('Tidak boleh tampil')
      expect(api.streamDisplayUpdates).toHaveBeenCalledTimes(1)
    } finally {
      w.unmount()
      vi.useRealTimers()
    }
  })

  it('memutar token sebelum kedaluwarsa dan menyambung ulang stream', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeES2
    FakeES2.instances = []
    vi.useFakeTimers()
    // The kiosk also polls the agent hint and updates its clock every second.
    // Keep this test focused on token rotation instead of advancing 1,800
    // unrelated interval callbacks when moving the clock forward 30 minutes.
    const setIntervalSpy = vi
      .spyOn(globalThis, 'setInterval')
      .mockReturnValue(0 as unknown as ReturnType<typeof setInterval>)
    try {
      api.openPublicDisplaySession.mockResolvedValueOnce({
        display_token: 'tok-lama',
        expires_in_seconds: 3600,
        snapshot,
      })
      api.rotatePublicDisplaySession.mockResolvedValueOnce({
        display_token: 'tok-baru',
        expires_in_seconds: 3600,
        snapshot,
      })
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      expect(FakeES2.instances).toHaveLength(1)
      expect(FakeES2.instances[0].url).toContain('tok-lama')
      await vi.advanceTimersByTimeAsync(30 * 60 * 1000)
      await flushPromises()
      expect(api.rotatePublicDisplaySession).toHaveBeenCalledWith(
        'tok-lama',
        expect.any(AbortSignal),
      )
      expect(FakeES2.instances).toHaveLength(2)
      expect(FakeES2.instances[1].url).toContain('tok-baru')
    } finally {
      setIntervalSpy.mockRestore()
      vi.useRealTimers()
      g['EventSource'] = realES
    }
  }, 15000)
})

describe('DisplayView sinyal agent lokal', () => {
  class FakeEventSource {
    static instances: FakeEventSource[] = []
    url: string
    private handlers: Record<string, Array<(ev: unknown) => void>> = {}
    constructor(url: string) {
      this.url = url
      FakeEventSource.instances.push(this)
    }
    addEventListener(type: string, cb: (ev: unknown) => void): void {
      this.handlers[type] = [...(this.handlers[type] ?? []), cb]
    }
    emit(type: string, data: unknown): void {
      for (const cb of this.handlers[type] ?? []) cb({ data: JSON.stringify(data) })
    }
    close(): void {}
  }

  async function mountLiveBoard(
    hint: unknown,
    pairedDeviceId?: string,
  ): Promise<ReturnType<typeof mount>> {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({
        ok: true,
        json: async () => hint,
      })),
    )
    if (pairedDeviceId) {
      api.listPublicKioskScreens.mockResolvedValueOnce([
        { device_id: pairedDeviceId, display_name: 'Kios uji', camera_label: null },
      ])
      api.openKioskDisplaySession.mockResolvedValueOnce({ display_token: 'tok-hint', snapshot })
    } else {
      api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-hint', snapshot })
    }
    const w = mount(DisplayView)
    await flushPromises()
    await w.find('[data-testid="display-pin-input"]').setValue('1234')
    await w.find('form').trigger('submit.prevent')
    await flushPromises()
    FakeEventSource.instances[0].emit('snapshot', {
      laboratory_id: 'lab-1',
      laboratory_name: 'Lab Kimia 1',
      session_id: 'ses-1',
      subject: 'Uji Larutan',
      status: 'active',
      opened_at: null,
      present_count: 1,
      late_count: 0,
      waiting_count: 2,
      total_roster: 3,
      spotlight: null,
      server_time: new Date().toISOString(),
    })
    await flushPromises()
    await flushPromises()
    g['EventSource'] = realES
    return w
  }

  it('memakai satu kotak dari agent dan menyisihkannya saat dua wajah terlihat', async () => {
    const box = { x: 0.2, y: 0.1, width: 0.6, height: 0.75, acceptable: true, role: 'primary' }
    const hint = {
      session_active: true,
      camera_open: true,
      frame_fresh: true,
      face_present: true,
      face_count: 1,
      faces: [{ ...box, landmarks: Array.from({ length: 478 }, () => [0.5, 0.5]) }],
    }
    const w = await mountLiveBoard(hint)
    try {
      expect(w.text()).toContain('1 wajah')
      expect(w.get('[data-testid="display-face-guide"]').text()).toContain(
        'Bingkai dan titik panduan bukan hasil presensi.',
      )
      expect(w.findAll('[data-testid^="face-mark-"]')).toHaveLength(1)
      expect(w.find('canvas').exists()).toBe(false)
      expect(createVisualWorker).not.toHaveBeenCalled()
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
    }
    const multiple = await mountLiveBoard({
      ...hint,
      face_count: 2,
      faces: [box, { ...box, role: 'background' }],
    })
    try {
      expect(multiple.text()).toContain('2 wajah')
      expect(multiple.text()).toContain('Satu siswa di depan kamera.')
      expect(multiple.find('[data-testid="face-overlay"]').exists()).toBe(false)
      expect(createVisualWorker).not.toHaveBeenCalled()
    } finally {
      multiple.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('starts all 478 guide points by default only over a matching live face', async () => {
    vi.useFakeTimers()
    const box = { x: 0.2, y: 0.1, width: 0.6, height: 0.75, acceptable: true, role: 'primary' }
    const hint = {
      device_id: 'dev-guide',
      session_active: true,
      camera_open: true,
      frame_fresh: true,
      observation_fresh: true,
      face_count: 1,
      faces: [box],
    }
    const w = await mountLiveBoard(hint, 'dev-guide')
    const toggle = '[data-testid="display-guide-toggle"]'
    const dots = '[data-testid="display-guide-dots"]'
    const video = '[data-testid="display-agent-video"]'
    const visualFace = { ...box, landmarks: Array.from({ length: 478 }, () => [0.5, 0.5]) }
    try {
      expect(w.get('[data-testid="display-guide-status"]').text()).toContain('Menunggu video')
      expect(createVisualWorker).not.toHaveBeenCalled()
      await w.get(video).trigger('load')
      expect(w.get(toggle).attributes('aria-pressed')).toBe('true')
      expect(createVisualWorker).toHaveBeenCalledExactlyOnceWith({ frameIntervalMs: 250 })
      expect(w.get('[data-testid="display-guide-status"]').text()).toContain('tengah bingkai')
      publishVisualFaces([visualFace])
      await flushPromises()
      expect(w.get(dots).findAll('circle')).toHaveLength(478)
      expect(w.find('canvas').exists()).toBe(false)
      expect(w.get(dots).get('path').attributes('d')).not.toBe('')
      publishVisualFaces([{ ...visualFace, landmarks: visualFace.landmarks.slice(0, 5) }])
      await flushPromises()
      expect(w.find(dots).exists()).toBe(false)
      publishVisualFaces([
        { ...visualFace, landmarks: [[NaN, 0.5], ...visualFace.landmarks.slice(1)] },
      ])
      await flushPromises()
      expect(w.find(dots).exists()).toBe(false)

      publishVisualFaces([{ ...visualFace, x: 0, width: 0.1 }])
      await flushPromises()
      expect(w.find(dots).exists()).toBe(false)
      publishVisualFaces([visualFace, visualFace])
      await flushPromises()
      expect(w.find(dots).exists()).toBe(false)

      publishVisualFaces([visualFace])
      await flushPromises()
      expect(w.get(dots).findAll('circle')).toHaveLength(478)
      hint.face_count = 2
      hint.faces = [box, box]
      await vi.advanceTimersByTimeAsync(1_000)
      expect(stopVisualWorker).toHaveBeenCalledTimes(1)
      expect(w.find(dots).exists()).toBe(false)
      expect(w.find('[data-testid="face-overlay"]').exists()).toBe(false)
      expect(w.get('[data-testid="display-guide-status"]').text()).toContain('Berdiri sendiri')

      hint.face_count = 1
      hint.faces = [box]
      await vi.advanceTimersByTimeAsync(1_000)
      expect(createVisualWorker).toHaveBeenCalledTimes(2)
      expect(w.find(dots).exists()).toBe(false)
      publishVisualFaces([visualFace])
      await flushPromises()
      expect(w.get(dots).findAll('circle')).toHaveLength(478)
      failVisualWorker()
      await flushPromises()
      expect(w.text()).toContain('Titik tidak tersedia. Bingkai kamera tetap digunakan.')
      expect(w.findAll('[data-testid^="face-mark-"]')).toHaveLength(1)
      expect(w.find(dots).exists()).toBe(false)
      await w.get(toggle).trigger('click')
      expect(stopVisualWorker).toHaveBeenCalledTimes(2)
      expect(w.get(toggle).attributes('aria-pressed')).toBe('false')
      expect(w.get('[data-testid="display-guide-status"]').text()).toContain('dimatikan')
      expect(w.find(dots).exists()).toBe(false)

      FakeEventSource.instances[0].emit('snapshot', {
        ...snapshot,
        session_id: 'next-session',
      })
      await flushPromises()
      expect(w.get(toggle).attributes('aria-pressed')).toBe('true')
      expect(createVisualWorker).toHaveBeenCalledTimes(3)
    } finally {
      w.unmount()
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
  })

  it('only shows a recent repeated scan as already present on the paired kiosk', async () => {
    vi.useFakeTimers()
    let w: ReturnType<typeof mount> | undefined
    try {
      w = await mountLiveBoard({}, 'device-test')
      const recorded = new Date(Date.now() - 60_000).toISOString()
      const observed = new Date().toISOString()
      const update = {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        status: 'active',
        present_count: 1,
        late_count: 0,
        waiting_count: 2,
        total_roster: 3,
        server_time: observed,
        spotlight: {
          full_name: 'Siswa Sintetis',
          status: 'present',
          recorded_at: recorded,
          observed_at: observed,
          already_recorded: true,
          recognition_event_id: 'repeat-event-1',
          source: 'face_recognition',
        },
      }
      const es = FakeEventSource.instances[0]!
      es.emit('snapshot', update)
      await w.vm.$nextTick()
      expect(w.get('[data-testid="display-spotlight"]').text()).toContain('Siswa S.')
      expect(w.get('[data-testid="display-spotlight"]').text()).toContain('SUDAH TERCATAT')
      expect(w.get('[data-testid="display-live-status"]').text()).toBe(
        'Terdeteksi kembali. Sudah tercatat.',
      )
      await vi.advanceTimersByTimeAsync(3000)
      es.emit('snapshot', { ...update, server_time: new Date().toISOString() })
      await w.vm.$nextTick()
      expect(w.find('[data-testid="display-spotlight"]').exists()).toBe(true)
      await vi.advanceTimersByTimeAsync(1001)
      expect(w.find('[data-testid="display-spotlight"]').exists()).toBe(false)
      es.emit('snapshot', { ...update, server_time: new Date().toISOString() })
      await w.vm.$nextTick()
      expect(w.find('[data-testid="display-spotlight"]').exists()).toBe(false)
    } finally {
      w?.unmount()
      vi.useRealTimers()
    }
  })

  it('does not render a repeat identity on an unpaired lab display', async () => {
    const w = await mountLiveBoard({})
    try {
      const now = new Date().toISOString()
      FakeEventSource.instances[0]!.emit('snapshot', {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        status: 'active',
        server_time: now,
        spotlight: {
          full_name: 'Siswa Sintetis',
          status: 'present',
          recorded_at: now,
          observed_at: now,
          already_recorded: true,
          recognition_event_id: 'repeat-event-1',
          source: 'face_recognition',
        },
      })
      await w.vm.$nextTick()
      expect(w.find('[data-testid="display-spotlight"]').exists()).toBe(false)
      expect(w.text()).not.toContain('Siswa S.')
    } finally {
      w.unmount()
    }
  })

  it('menampilkan Memverifikasi saat wajah terdeteksi tanpa membocorkan nama', async () => {
    const w = await mountLiveBoard({
      session_active: true,
      camera_open: true,
      recognition_state: 'collecting',
      face_present: true,
      face_count: 1,
      attendance_result: null,
    })
    try {
      const chip = w.find('[data-testid="display-verifying"]')
      expect(chip.exists()).toBe(true)
      expect(chip.text()).toContain('Memverifikasi')
      const announcement = w.get('[data-testid="display-live-status"]')
      expect(announcement.attributes('role')).toBe('status')
      expect(announcement.text()).toBe('Memeriksa kehadiran')
      expect(w.get('[data-testid="display-recognition-policy"]').text()).toContain(
        'Nama siswa hanya ditampilkan setelah presensi dikonfirmasi',
      )
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('tidak menampilkan progres verifikasi saat AI menunggu kalibrasi', async () => {
    const w = await mountLiveBoard({
      session_active: true,
      camera_open: true,
      recognition_state: 'waiting_for_calibration',
      face_present: true,
      face_count: 1,
      attendance_result: null,
    })
    try {
      expect(w.get('[data-testid="display-recognition-title"]').text()).toBe(
        'Pengenalan belum siap',
      )
      expect(w.get('[data-testid="display-recognition-status"]').text()).toContain(
        'Hubungi petugas untuk menyelesaikan kalibrasi',
      )
      expect(w.find('[data-testid="display-verifying"]').exists()).toBe(false)
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('menjelaskan bila sesi hanya punya satu identitas pembanding', async () => {
    const w = await mountLiveBoard({
      session_active: true,
      camera_open: true,
      recognition_state: 'retry_frontal',
      recognition_reason_code: 'single_identity_gallery',
      face_present: true,
      face_count: 1,
      attendance_result: null,
    })
    try {
      expect(w.get('[data-testid="display-recognition-title"]').text()).toBe(
        'Butuh identitas pembanding',
      )
      const message = w.get('[data-testid="display-recognition-status"]').text()
      expect(message).toContain('Acuan wajah dalam sesi ini belum cukup untuk memeriksa identitas.')
      expect(message).toContain('Minta guru atau petugas mencatat presensi secara manual.')
      expect(message).not.toContain('Hadapkan wajah lurus')
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('menyembunyikan indikator saat hint gagal dijangkau', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('agent tidak di PC ini')
      }),
    )
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-hint-off',
      snapshot,
    })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      expect(w.find('[data-testid="display-verifying"]').exists()).toBe(false)
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
    } finally {
      g['EventSource'] = realES
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('menyembunyikan gambar basi saat stream live tetapi hint tak segar', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('agent mati di tengah jalan')
      }),
    )
    api.openPublicDisplaySession.mockResolvedValueOnce({
      display_token: 'tok-hint-stale',
      snapshot,
    })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      FakeEventSource.instances[0].emit('snapshot', {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        subject: 'Uji Larutan',
        status: 'active',
        opened_at: null,
        present_count: 0,
        late_count: 0,
        waiting_count: 3,
        total_roster: 3,
        spotlight: null,
        server_time: new Date().toISOString(),
      })
      await flushPromises()
      // Gambar masih tampil saat status idle (upaya koneksi awal).
      expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(true)
      // Setelah frame pertama, stream diklaim live tetapi hint basi:
      // gambar beku disembunyikan, bukan disajikan sebagai live.
      await w.find('[data-testid="display-agent-video"]').trigger('load')
      await flushPromises()
      expect(w.get('[data-testid="display-agent-video"]').isVisible()).toBe(false)
      expect(w.text()).toContain('Menghubungkan ulang')
      expect(w.find('[data-testid="face-overlay"]').exists()).toBe(false)
    } finally {
      g['EventSource'] = realES
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('offers conditional browser-network guidance only when the lab camera is unavailable', async () => {
    const w = await mountLiveBoard({
      session_active: true,
      camera_open: true,
      frame_fresh: true,
      recognition_state: 'checking',
    })
    const guidance = '[data-testid="display-local-network-guidance"]'
    try {
      await w.get('[data-testid="display-agent-video"]').trigger('load')
      expect(w.find(guidance).exists()).toBe(false)
      await w.get('[data-testid="display-agent-video"]').trigger('error')
      expect(w.get(guidance).text()).toContain('Jika browser memblokir')
      expect(w.get(guidance).text()).toContain('izin Jaringan Lokal untuk situs ini')
      expect(w.get(guidance).text()).toContain('mencatat presensi secara manual')
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('hides stale kiosk frames and lost hint status without disconnecting MJPEG', async () => {
    vi.useFakeTimers()
    const hint = {
      session_active: true,
      camera_open: true,
      frame_fresh: true,
      recognition_state: 'checking',
      face_present: true,
      face_count: 1,
      attendance_result: null,
    }
    const w = await mountLiveBoard(hint)
    const video = '[data-testid="display-agent-video"]'
    try {
      const initial = w.get(video).element
      await w.get(video).trigger('load')
      expect((w.get(video).element as HTMLImageElement).style.display).not.toBe('none')

      hint.frame_fresh = false
      await vi.advanceTimersByTimeAsync(1000)
      expect((w.get(video).element as HTMLImageElement).style.display).toBe('none')
      expect(w.find('[data-testid="display-verifying"]').exists()).toBe(false)

      hint.frame_fresh = true
      await vi.advanceTimersByTimeAsync(1000)
      expect(w.get(video).element).toBe(initial)
      expect((w.get(video).element as HTMLImageElement).style.display).not.toBe('none')

      vi.mocked(fetch).mockImplementation(() => new Promise<Response>(() => undefined))
      await vi.advanceTimersByTimeAsync(3001)
      expect((w.get(video).element as HTMLImageElement).style.display).toBe('none')

      vi.mocked(fetch).mockImplementation(async () => new Response(JSON.stringify(hint)))
      await vi.advanceTimersByTimeAsync(1000)
      expect(w.get(video).element).toBe(initial)
      expect((w.get(video).element as HTMLImageElement).style.display).not.toBe('none')
    } finally {
      w.unmount()
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
  })

  it('does not reuse recognition while the stream is reconnecting and hints have expired', async () => {
    vi.useFakeTimers()
    const hint = {
      session_active: true,
      camera_open: true,
      frame_fresh: true,
      recognition_state: 'accepted',
    }
    const w = await mountLiveBoard(hint)
    try {
      const video = '[data-testid="display-agent-video"]'
      await w.get(video).trigger('load')
      expect(w.text()).toContain('Kecocokan ditemukan')
      await w.get(video).trigger('error')
      vi.mocked(fetch).mockRejectedValue(new TypeError('Offline'))
      await vi.advanceTimersByTimeAsync(3001)
      expect(w.text()).not.toContain('Kecocokan ditemukan')
      expect(w.text()).toContain('Menunggu status AI')
      const paused = () =>
        new Response(
          JSON.stringify({
            ...hint,
            camera_open: false,
            recognition_state: 'camera_disabled',
          }),
        )
      vi.mocked(fetch).mockImplementation(async () => paused())
      await vi.advanceTimersByTimeAsync(1000)
      expect(w.text()).toContain('Kamera lab sedang dijeda')
      expect(w.text()).not.toContain('Kecocokan ditemukan')
    } finally {
      w.unmount()
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
  })

  it('menambahkan token stream kios ke URL hint/stream bila dikonfigurasi', async () => {
    window.localStorage.setItem('presensi.kiosk_stream_token', 'kios-token-1')
    try {
      const w = await mountLiveBoard({
        session_active: true,
        camera_open: true,
        recognition_state: null,
        face_present: false,
        face_count: 0,
        attendance_result: null,
      })
      try {
        const img = w.find('[data-testid="display-agent-video"]')
        expect(img.exists()).toBe(true)
        expect(img.attributes('src') ?? '').toContain('token=kios-token-1')
        const fetchMock = fetch as unknown as { mock: { calls: unknown[][] } }
        const hintCall = fetchMock.mock.calls
          .filter((args) => String(args[0]).includes('kiosk-hint'))
          .at(-1)
        expect(hintCall).toBeDefined()
        expect(String(hintCall?.[0])).toContain('token=kios-token-1')
      } finally {
        w.unmount()
        vi.unstubAllGlobals()
      }
    } finally {
      window.localStorage.removeItem('presensi.kiosk_stream_token')
    }
  })

  it('menyembunyikan video saat hint berasal dari perangkat berbeda', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    try {
      // Satu kiosk terpasang -> deviceId terpilih otomatis (dev-A).
      api.listPublicKioskScreens.mockResolvedValueOnce([
        { device_id: 'dev-A', display_name: 'Kiosk A', camera_label: 'Pintu 01' },
      ])
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => ({
          ok: true,
          json: async () => ({
            device_id: 'dev-B',
            session_active: true,
            camera_open: true,
            recognition_state: null,
            face_present: false,
            face_count: 0,
            attendance_result: null,
          }),
        })),
      )
      api.openKioskDisplaySession.mockResolvedValueOnce({
        display_token: 'tok-kiosk',
        snapshot,
      })
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      FakeEventSource.instances[0].emit('snapshot', {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        subject: 'Uji Larutan',
        status: 'active',
        opened_at: null,
        present_count: 1,
        late_count: 0,
        waiting_count: 2,
        total_roster: 3,
        spotlight: null,
        server_time: new Date().toISOString(),
      })
      await flushPromises()
      await flushPromises()
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
      // Pairing dev-A vs hint dev-B: tidak ada gambar, ada peringatan.
      expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(false)
      expect(w.find('[data-testid="face-overlay"]').exists()).toBe(false)
      expect(w.text()).toContain('Kamera Tidak Sesuai')
      expect(w.text()).toContain('dipasangkan ke kamera lain')
    } finally {
      g['EventSource'] = realES
      vi.unstubAllGlobals()
    }
  })

  it('menahan video kios terpasang sampai identitas kamera terverifikasi', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeEventSource
    FakeEventSource.instances = []
    try {
      // Satu kiosk terpasang -> deviceId terpilih otomatis (dev-A),
      // tetapi hint belum membawa device_id -> unverified (fail-closed).
      api.listPublicKioskScreens.mockResolvedValueOnce([
        { device_id: 'dev-A', display_name: 'Kiosk A', camera_label: 'Pintu 01' },
      ])
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => ({
          ok: true,
          json: async () => ({
            device_id: null,
            session_active: true,
            camera_open: true,
            recognition_state: null,
            face_present: false,
            face_count: 0,
            attendance_result: null,
          }),
        })),
      )
      api.openKioskDisplaySession.mockResolvedValueOnce({
        display_token: 'tok-kiosk',
        snapshot,
      })
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      FakeEventSource.instances[0].emit('snapshot', {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        subject: 'Uji Larutan',
        status: 'active',
        opened_at: null,
        present_count: 1,
        late_count: 0,
        waiting_count: 2,
        total_roster: 3,
        spotlight: null,
        server_time: new Date().toISOString(),
      })
      await flushPromises()
      await flushPromises()
      expect(w.find('[data-testid="display-board"]').exists()).toBe(true)
      // Fail-closed: tidak ada gambar sebelum identitas terverifikasi.
      expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(false)
      expect(w.text()).toContain('Memverifikasi Kamera')
    } finally {
      g['EventSource'] = realES
      vi.unstubAllGlobals()
    }
  })

  it('menyembunyikan gambar saat kamera lab dilaporkan mati', async () => {
    const w = await mountLiveBoard({
      session_active: true,
      camera_open: false,
      recognition_state: null,
      face_present: false,
      face_count: 0,
      attendance_result: null,
    })
    try {
      await flushPromises()
      expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(false)
      expect(w.text()).toContain('Kamera tidak tersedia')
      expect(w.find('[data-testid="face-overlay"]').exists()).toBe(false)
    } finally {
      w.unmount()
      vi.unstubAllGlobals()
    }
  })

  it('mencoba ulang stream agent otomatis lalu pulih saat frame tersedia', async () => {
    vi.useFakeTimers()
    try {
      const w = await mountLiveBoard({
        session_active: true,
        camera_open: true,
        recognition_state: null,
        face_present: false,
        face_count: 0,
        attendance_result: null,
      })
      try {
        const first = w.find('[data-testid="display-agent-video"]')
        expect(first.exists()).toBe(true)
        expect(first.attributes('src') ?? '').not.toContain('retry=')
        // 503 awal (buffer JPEG belum ada) -> error -> gambar dilepas.
        await first.trigger('error')
        await flushPromises()
        expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(false)
        expect(w.text()).toContain('Stream Lab Terputus')
        // Backoff pertama 1 detik: belum ada upaya ulang sebelum waktunya.
        await vi.advanceTimersByTimeAsync(999)
        expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(false)
        await vi.advanceTimersByTimeAsync(1)
        const retry1 = w.find('[data-testid="display-agent-video"]')
        expect(retry1.exists()).toBe(true)
        expect(retry1.attributes('src') ?? '').toContain('retry=1')
        // Gagal lagi -> backoff kedua 2 detik.
        await retry1.trigger('error')
        await flushPromises()
        await vi.advanceTimersByTimeAsync(1999)
        expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(false)
        await vi.advanceTimersByTimeAsync(1)
        const retry2 = w.find('[data-testid="display-agent-video"]')
        expect(retry2.exists()).toBe(true)
        expect(retry2.attributes('src') ?? '').toContain('retry=2')
        // Frame tersedia -> live dan hitungan retry direset ke backoff awal.
        await retry2.trigger('load')
        await flushPromises()
        await retry2.trigger('error')
        await flushPromises()
        await vi.advanceTimersByTimeAsync(1000)
        const retryAgain = w.find('[data-testid="display-agent-video"]')
        expect(retryAgain.exists()).toBe(true)
        expect(retryAgain.attributes('src') ?? '').toContain('retry=1')
      } finally {
        w.unmount()
        vi.unstubAllGlobals()
      }
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('DisplayView kamera lokal', () => {
  class FakeES {
    static instances: FakeES[] = []
    url: string
    private handlers: Record<string, Array<(ev: unknown) => void>> = {}
    constructor(url: string) {
      this.url = url
      FakeES.instances.push(this)
    }
    addEventListener(type: string, cb: (ev: unknown) => void): void {
      this.handlers[type] = [...(this.handlers[type] ?? []), cb]
    }
    close(): void {}
  }

  it('releases browser diagnostic tracks only after the recovered agent frame loads', async () => {
    vi.useFakeTimers()
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FakeES
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })),
    )
    FakeES.instances = []
    const fakeTrack = { stop: vi.fn(), addEventListener: vi.fn() }
    const fakeStream = { getTracks: () => [fakeTrack], getVideoTracks: () => [fakeTrack] }
    Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
    const realMediaDevices = window.navigator.mediaDevices
    const getUserMedia = vi
      .fn(async () => fakeStream)
      .mockRejectedValueOnce(new DOMException('Izin ditolak', 'NotAllowedError'))
    Object.defineProperty(window.navigator, 'mediaDevices', {
      value: { getUserMedia },
      configurable: true,
    })
    const realPlay = HTMLMediaElement.prototype.play
    HTMLMediaElement.prototype.play = vi.fn(async () => undefined) as unknown as () => Promise<void>
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-cam', snapshot })
    const w = mount(DisplayView)
    try {
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      await flushPromises()
      // Single-owner: browser tidak membuka kamera; stream agent yang tampil.
      expect(window.navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled()
      expect(w.find('[data-testid="display-agent-video"]').exists()).toBe(true)
      // Fallback diagnostik: stream gagal lalu operator meminta kamera perangkat.
      await w.find('[data-testid="display-agent-video"]').trigger('error')
      await w
        .findAll('button')
        .find((b) => b.text().includes('diagnostik'))!
        .trigger('click')
      await flushPromises()
      await flushPromises()
      expect(w.find('[data-testid="display-local-video"]').exists()).toBe(false)
      const retry = w.get('[data-testid="display-diagnostic-error"]').find('button')
      expect(retry.text()).toBe('Coba lagi')
      expect(w.get('[data-testid="display-diagnostic-error"]').text()).toContain(
        'Layar presensi tetap berjalan.',
      )
      await retry.trigger('click')
      await flushPromises()
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledTimes(2)
      const video = w.find('[data-testid="display-local-video"]')
      expect(video.exists()).toBe(true)
      expect((video.element as unknown as { srcObject: unknown }).srcObject).toBe(fakeStream)
      expect(w.find('[data-testid="display-diagnostic-error"]').exists()).toBe(false)
      await vi.advanceTimersByTimeAsync(1000)
      const recovered = w.get('[data-testid="display-agent-video"]')
      expect(fakeTrack.stop).not.toHaveBeenCalled()
      await recovered.trigger('load')
      expect(fakeTrack.stop).toHaveBeenCalledOnce()
      expect(w.find('[data-testid="display-local-video"]').exists()).toBe(false)
      await recovered.trigger('error')
      expect(getUserMedia).toHaveBeenCalledTimes(2)
      let grantLate!: (stream: typeof fakeStream) => void
      const lateTrack = { stop: vi.fn(), addEventListener: vi.fn() }
      getUserMedia.mockImplementationOnce(() => new Promise((resolve) => (grantLate = resolve)))
      const openDiagnostic = () =>
        w
          .findAll('button')
          .find((button) => button.text().includes('diagnostik'))!
          .trigger('click')
      await openDiagnostic()
      expect(getUserMedia).toHaveBeenCalledTimes(3)
      await vi.advanceTimersByTimeAsync(1000)
      const recoveredAgain = w.get('[data-testid="display-agent-video"]')
      await recoveredAgain.trigger('load')
      grantLate({ getTracks: () => [lateTrack], getVideoTracks: () => [lateTrack] })
      await flushPromises()
      expect(lateTrack.stop).toHaveBeenCalledOnce()
      expect(w.find('[data-testid="display-local-video"]').exists()).toBe(false)
      await recoveredAgain.trigger('error')
      expect(getUserMedia).toHaveBeenCalledTimes(3)
      await openDiagnostic()
      await flushPromises()
      expect(getUserMedia).toHaveBeenCalledTimes(4)
      expect(w.find('[data-testid="display-local-video"]').exists()).toBe(true)
    } finally {
      w.unmount()
      g['EventSource'] = realES
      vi.unstubAllGlobals()
      vi.useRealTimers()
      Object.defineProperty(window, 'isSecureContext', { value: false, configurable: true })
      Object.defineProperty(window.navigator, 'mediaDevices', {
        value: realMediaDevices,
        configurable: true,
      })
      HTMLMediaElement.prototype.play = realPlay
    }
  })
})

describe('DisplayView sorotan aman (grace + sumber + basi)', () => {
  class FreshES {
    static instances: FreshES[] = []
    url: string
    handlers: Record<string, Array<(ev: { data: string }) => void>> = {}
    constructor(url: string) {
      this.url = url
      FreshES.instances.push(this)
    }
    addEventListener(type: string, cb: (ev: { data: string }) => void): void {
      this.handlers[type] = [...(this.handlers[type] ?? []), cb]
    }
    emit(type: string, data: unknown): void {
      for (const cb of this.handlers[type] ?? []) cb({ data: JSON.stringify(data) })
    }
    close(): void {}
  }

  async function mountWithSnapshot(snap: unknown) {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FreshES
    FreshES.instances = []
    api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-x', snapshot: snap })
    const w = mount(DisplayView)
    await flushPromises()
    await w.find('[data-testid="display-pin-input"]').setValue('1234')
    await w.find('form').trigger('submit.prevent')
    await flushPromises()
    return { w, realES }
  }

  it('tidak membuka layar dengan nama dari catatan lama', async () => {
    const { w, realES } = await mountWithSnapshot(snapshot)
    try {
      const spot = w.find('[data-testid="display-spotlight"]')
      expect(spot.exists()).toBe(false)
      expect(w.text()).not.toContain('Raka P.')
      expect(w.get('[data-testid="display-session-stats"]').text()).toContain('Terlambat 1')
    } finally {
      ;(globalThis as Record<string, unknown>)['EventSource'] = realES
      w.unmount()
    }
  })

  it('menghilangkan nama tepat waktu tanpa update Core dan replay tidak memperpanjangnya', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-29T10:00:00Z'))
    const { w, realES } = await mountWithSnapshot(snapshot)
    try {
      const frame = {
        ...snapshot,
        waiting_count: 1,
        grace_period_minutes: 15,
        // Jam kiosk dan Core berbeda. Gunakan umur relatif kedua timestamp Core.
        server_time: '2026-11-29T10:02:01Z',
        spotlight: {
          full_name: 'Raka Pratama',
          status: 'present',
          recorded_at: '2026-11-29T10:02:00Z',
          recognition_event_id: 'ev-no-rearm',
          source: 'face_recognition',
        },
      }
      FreshES.instances[0].emit('snapshot', frame)
      await flushPromises()
      expect(w.get('[data-testid="display-spotlight"]').text()).toContain('Raka P.')
      await vi.advanceTimersByTimeAsync(2000)
      FreshES.instances[0].emit('snapshot', frame)
      await vi.advanceTimersByTimeAsync(999)
      expect(w.find('[data-testid="display-spotlight"]').exists()).toBe(true)
      await vi.advanceTimersByTimeAsync(1)
      expect(w.find('[data-testid="display-spotlight"]').exists()).toBe(false)
      expect(w.get('[data-testid="display-recognition-title"]').text()).toBe('Menunggu siswa')
      FreshES.instances[0].emit('snapshot', frame)
      await flushPromises()
      expect(w.text()).not.toContain('Raka P.')
      expect(w.get('[data-testid="display-session-stats"]').text()).toContain('Hadir 1')
    } finally {
      ;(globalThis as Record<string, unknown>)['EventSource'] = realES
      w.unmount()
      vi.useRealTimers()
    }
  })

  it('toleransi memakai grace_period_minutes dari server', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FreshES
    FreshES.instances = []
    try {
      api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-g', snapshot })
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      FreshES.instances[0].emit('snapshot', {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        subject: 'Uji Larutan',
        status: 'active',
        opened_at: null,
        present_count: 1,
        late_count: 1,
        waiting_count: 1,
        total_roster: 3,
        grace_period_minutes: 20,
        spotlight: {
          full_name: 'Raka Pratama',
          status: 'late',
          recorded_at: new Date().toISOString(),
          recognition_event_id: 'ev-1',
          source: 'face_recognition',
        },
        server_time: new Date().toISOString(),
      })
      await flushPromises()
      const spot = w.find('[data-testid="display-spotlight"]')
      expect(spot.text()).toContain('Hasil Dikonfirmasi')
      expect(spot.text()).toContain('20 menit')
      expect(spot.text()).not.toContain('15 menit')
      w.unmount()
    } finally {
      g['EventSource'] = realES
    }
  })

  it('sorotan manual berlabel petugas, bukan hasil pindaian', async () => {
    const g = globalThis as unknown as Record<string, unknown>
    const realES = g['EventSource']
    g['EventSource'] = FreshES
    FreshES.instances = []
    try {
      api.openPublicDisplaySession.mockResolvedValueOnce({ display_token: 'tok-m', snapshot })
      const w = mount(DisplayView)
      await flushPromises()
      await w.find('[data-testid="display-pin-input"]').setValue('1234')
      await w.find('form').trigger('submit.prevent')
      await flushPromises()
      FreshES.instances[0].emit('snapshot', {
        laboratory_id: 'lab-1',
        laboratory_name: 'Lab Kimia 1',
        session_id: 'ses-1',
        subject: 'Uji Larutan',
        status: 'active',
        opened_at: null,
        present_count: 1,
        late_count: 0,
        waiting_count: 2,
        total_roster: 3,
        grace_period_minutes: 15,
        spotlight: {
          full_name: 'Budi Santoso',
          status: 'present',
          recorded_at: new Date().toISOString(),
          recognition_event_id: null,
          source: 'manual',
        },
        server_time: new Date().toISOString(),
      })
      await flushPromises()
      const spot = w.find('[data-testid="display-spotlight"]')
      expect(spot.text()).toContain('Dicatat manual oleh petugas')
      w.unmount()
    } finally {
      g['EventSource'] = realES
    }
  })
})
