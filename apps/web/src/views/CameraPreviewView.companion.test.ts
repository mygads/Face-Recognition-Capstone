import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import { listDevices } from '../api/client'
import CameraPreviewView from './CameraPreviewView.vue'

const mockRouteQuery = vi.hoisted(() => ({ value: {} as Record<string, string> }))
const realRouter = vi.hoisted(() => ({ enabled: false }))
const replaceRoute = vi.hoisted(() => vi.fn())
const mockMesh = vi.hoisted(() => ({ faces: [] as unknown[] }))
vi.mock('../composables/useFaceLandmarks', async () => {
  const { ref } = await import('vue')
  return {
    useFaceLandmarks: () => ({
      faces: ref(mockMesh.faces),
      fps: ref(null),
      frameSize: ref({ width: 640, height: 480 }),
      state: ref('ready'),
      delegate: ref('CPU'),
      errorMessage: ref(null),
      retry: vi.fn(),
    }),
  }
})
vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>()
  return {
    ...actual,
    RouterLink: { template: '<a><slot /></a>' },
    useRoute: () => (realRouter.enabled ? actual.useRoute() : { query: mockRouteQuery.value }),
    useRouter: () => (realRouter.enabled ? actual.useRouter() : { replace: replaceRoute }),
  }
})

vi.mock('../api/client', () => ({
  listDevices: vi.fn(async () => ({
    items: [
      {
        device_id: 'dev-1',
        name: 'Kamera Lab 1',
        laboratory_id: 'lab-1',
        laboratory_name: 'LAB-1',
        deployment_profile: 'AI_EDGE',
        health_status: 'healthy',
      },
      {
        device_id: 'dev-2',
        name: 'Kamera Lab 2',
        laboratory_id: 'lab-1',
        laboratory_name: 'LAB-1',
        deployment_profile: 'AI_EDGE',
        health_status: 'healthy',
      },
    ],
    pagination: { limit: 100, offset: 0, total: 2 },
  })),
}))

function laborantPinia() {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 'test-token',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'laborant-1',
      email: 'laborant@example.test',
      full_name: 'Test Laborant',
      roles: ['LABORANT'],
      must_change_password: false,
    },
  })
  return pinia
}

describe('camera preview confidence companion', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    mockRouteQuery.value = {}
    replaceRoute.mockClear()
    vi.mocked(listDevices).mockClear()
    mockMesh.faces = []
  })

  it('selects the camera explicitly requested by the setup link even beyond the first page', async () => {
    mockRouteQuery.value = { device: 'dev-101', lab: 'lab-last' }
    const all = Array.from({ length: 101 }, (_, n) => ({
      device_id: 'dev-' + (n + 1),
      name: 'Kamera QA ' + (n + 1),
      laboratory_id: n === 100 ? 'lab-last' : 'lab-first',
    }))
    vi.mocked(listDevices)
      .mockResolvedValueOnce({
        items: all.slice(0, 100),
        pagination: { limit: 100, offset: 0, total: 101 },
      } as Awaited<ReturnType<typeof listDevices>>)
      .mockResolvedValueOnce({
        items: all.slice(100),
        pagination: { limit: 100, offset: 100, total: 101 },
      } as Awaited<ReturnType<typeof listDevices>>)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 503 })),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      expect(
        wrapper.get<HTMLSelectElement>('[data-testid="preview-device-select"]').element.value,
      ).toBe('dev-101')
      expect(replaceRoute).toHaveBeenCalledExactlyOnceWith({
        query: { device: 'dev-101', lab: 'lab-last' },
      })
      expect(vi.mocked(listDevices).mock.calls.map(([query]) => query)).toEqual([
        { limit: 100, offset: 0, is_active: true, deployment_profile: 'AI_EDGE' },
        { limit: 100, offset: 100, is_active: true, deployment_profile: 'AI_EDGE' },
      ])
    } finally {
      wrapper.unmount()
    }
  })

  it('never silently substitutes an available device for an unavailable deep link', async () => {
    mockRouteQuery.value = { device: 'dev-unavailable', lab: 'lab-missing' }
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 503 })),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      expect(wrapper.get('[data-testid="preview-requested-device-unavailable"]').text()).toContain(
        'tidak tersedia',
      )
      const picker = wrapper.get<HTMLSelectElement>('[data-testid="preview-device-select"]')
      expect(picker.element.value).toBe('')
      expect(replaceRoute).not.toHaveBeenCalled()
      await picker.setValue('dev-2')
      expect(wrapper.find('[data-testid="preview-requested-device-unavailable"]').exists()).toBe(
        false,
      )
      expect(replaceRoute).toHaveBeenCalledExactlyOnceWith({
        query: { device: 'dev-2', lab: 'lab-1' },
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('honors camera query changes and history without remounting or substituting another camera', async () => {
    realRouter.enabled = true
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/preview', component: CameraPreviewView }],
    })
    await router.push('/preview?device=dev-1&lab=lab-1')
    await router.isReady()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === 'POST')
          return new Response(JSON.stringify({ preview_token: 'synthetic' }))
        return new Response(JSON.stringify({ device_id: 'dev-1', camera_open: true }))
      }),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia(), router] } })
    try {
      await flushPromises()
      const selection = wrapper.get('select').element as HTMLSelectElement
      expect(selection.value).toBe('dev-1')
      expect(wrapper.find('[data-testid="preview-stream-img"]').exists()).toBe(true)
      await router.push('/preview?device=dev-2&lab=lab-1')
      await flushPromises()
      expect(selection.value).toBe('dev-2')
      expect(wrapper.find('[data-testid="preview-stream-img"]').exists()).toBe(false)
      expect(wrapper.text()).toContain('Agent pada komputer ini milik Kamera Lab 1')
      router.back()
      await flushPromises()
      expect(selection.value).toBe('dev-1')
      expect(wrapper.find('[data-testid="preview-stream-img"]').exists()).toBe(true)
      await router.push('/preview?device=dev-unknown&lab=missing-lab')
      await flushPromises()
      expect(selection.value).toBe('')
      expect(wrapper.find('[data-testid="preview-stream-img"]').exists()).toBe(false)
      expect(router.currentRoute.value.query).toEqual({ device: 'dev-unknown', lab: 'missing-lab' })
      expect(listDevices).toHaveBeenCalledOnce()
    } finally {
      wrapper.unmount()
      realRouter.enabled = false
    }
  })

  it('retries a failed catalog read without discarding the requested camera', async () => {
    mockRouteQuery.value = { device: 'dev-2', lab: 'lab-1' }
    vi.mocked(listDevices).mockRejectedValueOnce(new Error('Temporary'))
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 503 })),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      expect(replaceRoute).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="retry-preview-device-list"]').trigger('click')
      await flushPromises()
      expect(
        wrapper.get<HTMLSelectElement>('[data-testid="preview-device-select"]').element.value,
      ).toBe('dev-2')
    } finally {
      wrapper.unmount()
    }
  })

  it('marks missing agent status as unknown, not as a confirmed disconnection', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 503 })),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      const summary = wrapper.get('[aria-label="Status pengenalan siswa"]')
      expect(summary.text()).toContain('Status belum tersedia')
      expect(summary.text()).not.toContain('Tidak terhubung')
    } finally {
      wrapper.unmount()
    }
  })

  it('recovers when AI Edge initially responds 503 before its service is ready', async () => {
    vi.useFakeTimers()
    const originalLocation = Object.getOwnPropertyDescriptor(window, 'location')
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      configurable: true,
      writable: true,
    })
    let opens = 0
    const fetchMock = vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input)
      if (url.endsWith('/v1/session') && init?.method === 'POST') {
        opens += 1
        return opens === 1
          ? { ok: false, status: 503 }
          : { ok: true, status: 201, json: async () => ({ preview_token: 'ready-token' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: true,
            session_active: false,
            recognition_state: 'waiting_for_session',
          }),
        }
      }
      return { ok: true, status: 204 }
    })
    vi.stubGlobal('fetch', fetchMock)
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      expect(opens).toBe(1)
      expect(wrapper.find('[data-testid="preview-stream-img"]').exists()).toBe(false)
      await vi.advanceTimersByTimeAsync(3000)
      await flushPromises()
      expect(opens).toBe(2)
      expect(wrapper.get('[data-testid="preview-stream-img"]').attributes('src')).toContain(
        'ready-token',
      )
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      if (originalLocation) Object.defineProperty(window, 'location', originalLocation)
    }
  })

  it('marks a stalled MJPEG frame or status poll and resumes without replacing the stream', async () => {
    vi.useFakeTimers()
    const originalLocation = Object.getOwnPropertyDescriptor(window, 'location')
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      configurable: true,
      writable: true,
    })
    let opens = 0
    let frameStatus: { frame_fresh?: boolean; frame_age_ms?: number | null } = {}
    const goodStatus = () => ({
      ok: true,
      status: 200,
      json: async () => ({
        device_id: 'dev-1',
        camera_open: true,
        session_active: false,
        recognition_state: 'waiting_for_session',
        ...frameStatus,
      }),
    })
    let hangStatus = false
    let resolveStatus: ((result: ReturnType<typeof goodStatus>) => void) | undefined
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: unknown, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/v1/session') && init?.method === 'POST') {
          opens += 1
          return { ok: true, status: 201, json: async () => ({ preview_token: 'preview-token' }) }
        }
        if (url.endsWith('/v1/status')) {
          return hangStatus
            ? new Promise<ReturnType<typeof goodStatus>>((resolve) => {
                resolveStatus = resolve
              })
            : goodStatus()
        }
        return { ok: true, status: 204 }
      }),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    const warning = '[data-testid="preview-stale-warning"]'
    const image = '[data-testid="preview-stream-img"]'
    try {
      await flushPromises()
      const originalImage = wrapper.get(image).element
      const originalSource = wrapper.get(image).attributes('src')
      // Older agents omit the new fields, so they aren't automatically stale.
      expect(wrapper.find(warning).exists()).toBe(false)

      frameStatus = { frame_fresh: false, frame_age_ms: null }
      await vi.advanceTimersByTimeAsync(500)
      expect(wrapper.get(warning).text()).toContain('Belum ada frame baru')

      frameStatus = { frame_fresh: false, frame_age_ms: 4200 }
      await vi.advanceTimersByTimeAsync(500)
      expect(wrapper.get(warning).text()).toContain('Frame beku')
      expect(wrapper.get(image).attributes('alt')).toBe('Frame terakhir, bukan video langsung')

      frameStatus = { frame_fresh: true, frame_age_ms: 24 }
      await vi.advanceTimersByTimeAsync(500)
      expect(wrapper.find(warning).exists()).toBe(false)

      hangStatus = true
      await vi.advanceTimersByTimeAsync(3001)
      expect(wrapper.get(warning).text()).toContain('Status kamera terputus')
      expect(wrapper.get(image).attributes('alt')).toBe('Frame terakhir, bukan video langsung')

      hangStatus = false
      resolveStatus?.(goodStatus())
      await flushPromises()
      expect(wrapper.find(warning).exists()).toBe(false)
      expect(wrapper.get(image).element).toBe(originalImage)
      expect(wrapper.get(image).attributes('src')).toBe(originalSource)
      expect(opens).toBe(1)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      if (originalLocation) Object.defineProperty(window, 'location', originalLocation)
    }
  })

  it('asks the operator to verify attendance when Core did not confirm it', async () => {
    const originalLocation = Object.getOwnPropertyDescriptor(window, 'location')
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      configurable: true,
      writable: true,
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: unknown, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/v1/session') && init?.method === 'POST') {
          return { ok: true, status: 201, json: async () => ({ preview_token: 'preview-1' }) }
        }
        if (url.endsWith('/v1/status')) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              device_id: 'dev-1',
              camera_open: true,
              session_active: true,
              recognition_state: 'collecting',
              attendance_result: {
                decision: 'confirmation_unavailable',
                attendance_status: null,
                display_name: 'Siswa Sintetis',
                updated_at: Date.now() / 1000,
              },
            }),
          }
        }
        return { ok: true, status: 204 }
      }),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      const panel = wrapper.get('[aria-label="Status pengenalan siswa"]')
      expect(panel.text()).toContain('Konfirmasi presensi belum tersedia')
      expect(panel.text()).toContain('Periksa daftar presensi pada sesi ini sebelum memindai ulang')
      expect(panel.text()).not.toContain('server menolak')
      expect(panel.text()).not.toContain('presensi belum tercatat')
      expect(panel.classes()).toContain('is-pending')
    } finally {
      wrapper.unmount()
      if (originalLocation) Object.defineProperty(window, 'location', originalLocation)
    }
  })

  it('does not expose identity candidates before a session and never creates attendance', async () => {
    const fetchCalls: string[] = []
    const nowSeconds = Date.now() / 1000
    const stubFetch = vi.fn(async (input: unknown) => {
      const url = String(input)
      fetchCalls.push(url)
      if (url.endsWith('/v1/session')) {
        return { ok: true, status: 200, json: async () => ({ preview_token: 'preview-1' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: true,
            session_active: false,
            recognition_state: 'preview_only',
            display_name: null,
            diagnostic_candidate: {
              student_id: '33000000-0000-4000-8000-000000000003',
              display_name: 'Siswa Sintetis',
              class_name: 'X-A',
              similarity: 0.87,
              updated_at: nowSeconds,
            },
            updated_at: nowSeconds,
            camera_observation: {
              state: 'ready',
              message: 'ok',
              frame_width: 640,
              frame_height: 480,
              face_count: 1,
              faces: [
                {
                  x: 1,
                  y: 1,
                  width: 10,
                  height: 10,
                  detection_confidence: 0.93,
                  acceptable: true,
                  reason_codes: [],
                },
              ],
            },
          }),
        }
      }
      if (url.endsWith('/v1/frame.jpg')) {
        return { ok: false, status: 503, blob: async () => new Blob() }
      }
      return { ok: false, status: 404, json: async () => ({}), blob: async () => new Blob() }
    })
    vi.stubGlobal('fetch', stubFetch)
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      writable: true,
    })

    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 50))
    await flushPromises()

    expect(wrapper.get('[data-testid="preview-session-required"]').text()).toContain(
      'Buka sesi untuk memeriksa identitas',
    )
    expect(wrapper.text()).not.toContain('Siswa Sintetis')
    expect(wrapper.text()).not.toContain('0.870')
    expect(wrapper.text()).not.toContain('bukan tingkat akurasi')
    expect(wrapper.find('[data-testid="preview-device-select"]').exists()).toBe(true)
    expect(wrapper.find('input[type="password"]').exists()).toBe(false)
    expect(
      wrapper.findAll('input').some((input) => input.attributes('inputmode') === 'numeric'),
    ).toBe(false)
    const streamImg = wrapper.find('[data-testid="preview-stream-img"]')
    expect(streamImg.exists()).toBe(true)
    expect(streamImg.attributes('src')).toContain('/v1/stream?token=preview-1')
    expect(wrapper.findAll('.face-overlay__point')).toHaveLength(0)
    expect(wrapper.findAll('[data-testid^="face-mark-"]')).toHaveLength(0)
    const forbidden = fetchCalls.filter(
      (url) =>
        url.includes('recognition-event') ||
        url.includes('attendance') ||
        url.includes('/sessions'),
    )
    expect(forbidden).toEqual([])
    wrapper.unmount()
  })

  it('explains that identity checks wait for an active session roster', async () => {
    const nowSeconds = Date.now() / 1000
    const stubFetch = vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.endsWith('/v1/session')) {
        return { ok: true, status: 200, json: async () => ({ preview_token: 'preview-1' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: true,
            session_active: false,
            recognition_state: 'waiting_for_session',
            display_name: null,
            diagnostic_candidate: null,
            attendance_result: null,
            updated_at: nowSeconds,
            camera_observation: {
              state: 'ready',
              message: 'Wajah siap diperiksa.',
              frame_width: 640,
              frame_height: 480,
              face_count: 1,
              faces: [{ x: 0.2, y: 0.1, width: 0.6, height: 0.75, acceptable: true }],
            },
          }),
        }
      }
      return { ok: false, status: 404, json: async () => ({}), blob: async () => new Blob() }
    })
    vi.stubGlobal('fetch', stubFetch)
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      writable: true,
    })

    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      await new Promise((resolve) => setTimeout(resolve, 50))
      await flushPromises()

      expect(wrapper.get('[aria-label="Status pengenalan siswa"]').text()).toContain(
        'Sesi belum dibuka',
      )
      expect(wrapper.get('[data-testid="preview-session-required"]').text()).toContain(
        'Pilih jadwal dan kelas yang benar.',
      )
      expect(wrapper.find('[data-testid="preview-unmatched-face"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('explains when the AI_EDGE camera is paused and waits before attaching the stream', async () => {
    const nowSeconds = Date.now() / 1000
    const stubFetch = vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.endsWith('/v1/session')) {
        return { ok: true, status: 201, json: async () => ({ preview_token: 'preview-1' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: false,
            session_active: false,
            recognition_state: 'camera_disabled',
            display_name: null,
            updated_at: nowSeconds,
            camera_observation: {
              state: 'unavailable',
              message: 'Frame kamera terputus.',
              frame_width: 0,
              frame_height: 0,
              face_count: 0,
              faces: [],
            },
          }),
        }
      }
      return { ok: false, status: 404, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', stubFetch)
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      writable: true,
    })

    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      await new Promise((resolve) => setTimeout(resolve, 50))
      await flushPromises()

      expect(wrapper.get('[data-testid="preview-camera-placeholder"]').text()).toContain(
        'Lanjutkan kamera dari halaman Perangkat',
      )
      expect(wrapper.get('[aria-label="Status pengenalan siswa"]').text()).toContain(
        'Kamera dijeda',
      )
      expect(wrapper.find('[data-testid="preview-mesh-status"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="preview-capture-fps"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="preview-stream-img"]').exists()).toBe(false)
      expect(wrapper.find('.face-overlay').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('keeps the last confirmed attendance apart from the two current face overlays', async () => {
    const nowSeconds = Date.now() / 1000
    mockMesh.faces = [
      {
        x: 0.2,
        y: 0.1,
        width: 0.5,
        height: 0.7,
        landmarks: Array.from({ length: 478 }, () => [0.3, 0.3]),
      },
      {
        x: 0.75,
        y: 0.2,
        width: 0.15,
        height: 0.2,
        landmarks: Array.from({ length: 478 }, () => [0.8, 0.3]),
      },
    ]
    const stubFetch = vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.endsWith('/v1/session')) {
        return { ok: true, status: 200, json: async () => ({ preview_token: 'preview-1' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: true,
            session_active: true,
            recognition_state: 'no_match',
            display_name: null,
            diagnostic_candidate: null,
            attendance_result: {
              decision: 'recorded',
              attendance_status: 'present',
              display_name: 'Yoga',
              class_name: 'MIPATES',
              updated_at: nowSeconds,
            },
            updated_at: nowSeconds,
            camera_observation: {
              state: 'ready',
              message: 'Wajah siap diperiksa.',
              frame_width: 640,
              frame_height: 480,
              face_count: 2,
              faces: [
                {
                  x: 0.2,
                  y: 0.1,
                  width: 0.5,
                  height: 0.7,
                  acceptable: true,
                  reason_codes: [],
                },
              ],
            },
          }),
        }
      }
      return { ok: false, status: 404, json: async () => ({}) }
    })
    vi.stubGlobal('fetch', stubFetch)
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      writable: true,
    })

    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      await new Promise((resolve) => setTimeout(resolve, 50))
      await flushPromises()

      const identityPanel = wrapper.get('[aria-label="Status pengenalan siswa"]')
      expect(identityPanel.text()).toContain('Yoga')
      expect(identityPanel.text()).toContain('Presensi tercatat')
      const overlay = wrapper.get('[data-testid="face-overlay"]')
      expect(overlay.findAll('[data-testid^="face-mark-"]')).toHaveLength(2)
      expect(overlay.text()).not.toContain('Cocok galeri')
      expect(overlay.text()).toContain('Wajah terdeteksi')
      expect(identityPanel.text()).toContain('Hasil terakhir')
      expect(wrapper.find('[data-testid="preview-unmatched-face"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('closes a reconnect session that finishes after leaving the preview', async () => {
    vi.useFakeTimers()
    const originalLocation = Object.getOwnPropertyDescriptor(window, 'location')
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      configurable: true,
      writable: true,
    })
    const opened = (token: string) => ({
      ok: true,
      status: 201,
      json: async () => ({ preview_token: token }),
    })
    let finishReconnect!: (response: ReturnType<typeof opened>) => void
    const lateSession = new Promise<ReturnType<typeof opened>>(
      (resolve) => (finishReconnect = resolve),
    )
    let opens = 0
    const closed: (string | null)[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: unknown, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/v1/session') && init?.method === 'POST') {
          opens += 1
          return opens === 1 ? opened('first-token') : lateSession
        }
        if (url.endsWith('/v1/session') && init?.method === 'DELETE') {
          closed.push(new Headers(init.headers).get('X-Presensi-Preview-Token'))
          return { ok: true, status: 204 }
        }
        if (url.endsWith('/v1/status')) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              device_id: 'dev-1',
              camera_open: true,
              frame_fresh: true,
              session_active: false,
              recognition_state: 'waiting_for_session',
            }),
          }
        }
        return { ok: false, status: 503 }
      }),
    )
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    let unmounted = false
    try {
      await flushPromises()
      await wrapper.get('[data-testid="preview-stream-img"]').trigger('error')
      await vi.advanceTimersByTimeAsync(3001)
      expect(opens).toBe(2)

      wrapper.unmount()
      unmounted = true
      await flushPromises()
      expect(closed).toEqual(['first-token'])
      finishReconnect(opened('late-reconnect-token'))
      await flushPromises()
      expect(closed).toEqual(['first-token', 'late-reconnect-token'])
    } finally {
      if (!unmounted) wrapper.unmount()
      vi.useRealTimers()
      if (originalLocation) Object.defineProperty(window, 'location', originalLocation)
    }
  })

  it('falls back to frame polling when the stream errors', async () => {
    const fetchCalls: string[] = []
    const nowSeconds = Date.now() / 1000
    const stubFetch = vi.fn(async (input: unknown) => {
      const url = String(input)
      fetchCalls.push(url)
      if (url.endsWith('/v1/session')) {
        return { ok: true, status: 200, json: async () => ({ preview_token: 'preview-1' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: true,
            session_active: false,
            recognition_state: 'preview_only',
            display_name: null,
            diagnostic_candidate: null,
            attendance_result: null,
            updated_at: nowSeconds,
          }),
        }
      }
      if (url.endsWith('/v1/frame.jpg')) {
        return { ok: true, status: 200, blob: async () => new Blob(['frame']) }
      }
      return { ok: false, status: 404, json: async () => ({}), blob: async () => new Blob() }
    })
    vi.stubGlobal('fetch', stubFetch)
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      writable: true,
    })
    const urlWithStubs = URL as unknown as {
      createObjectURL: () => string
      revokeObjectURL: (url: string) => void
    }
    urlWithStubs.createObjectURL = () => 'blob:fallback-frame'
    urlWithStubs.revokeObjectURL = () => {}

    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 100))
    await flushPromises()
    // Mode stream: belum ada fetch frame.jpg (browser memuat via <img>).
    expect(fetchCalls.some((url) => url.endsWith('/v1/frame.jpg'))).toBe(false)

    await wrapper.find('[data-testid="preview-stream-img"]').trigger('error')
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 200))
    await flushPromises()

    expect(fetchCalls.some((url) => url.endsWith('/v1/frame.jpg'))).toBe(true)
    expect(wrapper.find('[data-testid="camera-frame"] img').exists()).toBe(true)
    wrapper.unmount()
  })
})

describe('camera preview source switching', () => {
  beforeEach(() => {
    mockRouteQuery.value = { transport: 'poll' }
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    mockRouteQuery.value = {}
  })

  function stubCompanion(options: {
    producerFresh?: boolean
    framesOk: number
    failStatus?: number
    failures?: Array<number | 'network'>
  }) {
    let frameCalls = 0
    const nowSeconds = Date.now() / 1000
    const stubFetch = vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.endsWith('/v1/session')) {
        return { ok: true, status: 200, json: async () => ({ preview_token: 'preview-1' }) }
      }
      if (url.endsWith('/v1/status')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            device_id: 'dev-1',
            camera_open: true,
            frame_fresh: options.producerFresh,
            frame_age_ms: options.producerFresh ? 10 : undefined,
            session_active: false,
            recognition_state: 'preview_only',
            display_name: null,
            diagnostic_candidate: null,
            attendance_result: null,
            updated_at: nowSeconds,
          }),
        }
      }
      if (url.endsWith('/v1/frame.jpg')) {
        frameCalls += 1
        if (frameCalls <= options.framesOk) {
          return { ok: true, status: 200, blob: async () => new Blob(['frame']) }
        }
        const outcome = options.failures?.[frameCalls - options.framesOk - 1]
        if (outcome === 'network') throw new TypeError('Network disconnected')
        const failStatus = outcome ?? options.failStatus ?? 503
        return { ok: false, status: failStatus, blob: async () => new Blob() }
      }
      return { ok: false, status: 404, json: async () => ({}), blob: async () => new Blob() }
    })
    vi.stubGlobal('fetch', stubFetch)
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      writable: true,
    })
    const urlWithStubs = URL as unknown as {
      createObjectURL: () => string
      revokeObjectURL: (url: string) => void
    }
    urlWithStubs.createObjectURL = () => `blob:frame-${frameCalls}`
    urlWithStubs.revokeObjectURL = () => {}
  }

  it('marks locally undelivered JPEG frames stale even when the Agent remains fresh', async () => {
    vi.useFakeTimers()
    vi.spyOn(performance, 'now').mockReturnValue(0)
    stubCompanion({ framesOk: 1, producerFresh: true })
    const original = vi.mocked(fetch).getMockImplementation()!
    let pending!: (response: Response) => void
    vi.mocked(fetch).mockImplementation((input, init) => {
      if (
        String(input).endsWith('/v1/frame.jpg') &&
        pending === undefined &&
        vi.mocked(fetch).mock.calls.filter(([url]) => String(url).endsWith('/v1/frame.jpg'))
          .length === 2
      ) {
        return new Promise<Response>((resolve) => {
          pending = resolve
        })
      }
      return original(input, init)
    })
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    try {
      await flushPromises()
      expect(wrapper.find('[data-testid="camera-frame"] img').exists()).toBe(true)
      expect(wrapper.find('[data-testid="preview-stale-warning"]').exists()).toBe(false)
      await vi.advanceTimersByTimeAsync(3001)
      expect(wrapper.get('[data-testid="preview-stale-warning"]').text()).toContain('Frame beku')
      pending(new Response(new Blob(['next-synthetic-frame'])))
      await flushPromises()
      expect(wrapper.find('[data-testid="preview-stale-warning"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('clears the last JPEG only after three consecutive 503 replies', async () => {
    vi.useFakeTimers()
    vi.spyOn(performance, 'now').mockReturnValue(0)
    stubCompanion({ framesOk: 1, failures: [503, 500, 503, 'network', 503, 503, 503] })
    const revoke = vi.spyOn(URL, 'revokeObjectURL')
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    const preview = () => wrapper.find('[data-testid="camera-frame"] img')
    try {
      await flushPromises()
      expect(preview().attributes('src')).toBe('blob:frame-1')
      for (let frame = 0; frame < 6; frame += 1) {
        await vi.advanceTimersByTimeAsync(33)
        expect(preview().exists(), `after failure ${frame + 1}`).toBe(true)
        expect(preview().attributes('src')).toBe('blob:frame-1')
        expect(revoke).not.toHaveBeenCalled()
      }
      await vi.advanceTimersByTimeAsync(33)
      expect(preview().exists()).toBe(false)
      expect(revoke).toHaveBeenCalledExactlyOnceWith('blob:frame-1')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('clears the old frame when the source changes', async () => {
    stubCompanion({ framesOk: 99 })
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 200))
    await flushPromises()
    expect(wrapper.find('[data-testid="camera-frame"] img').exists()).toBe(true)

    await wrapper.find('[data-testid="preview-device-select"]').setValue('dev-2')
    await flushPromises()

    expect(wrapper.find('[data-testid="camera-frame"] img').exists()).toBe(false)
    expect(wrapper.text()).toContain('Perangkat kamera berbeda')
    expect(wrapper.text()).toContain('Agent pada komputer ini milik Kamera Lab 1')
    wrapper.unmount()
  })

  it('renews a shared expired lease once when status and frame polls both need it', async () => {
    vi.useFakeTimers()
    const originalLocation = Object.getOwnPropertyDescriptor(window, 'location')
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      configurable: true,
      writable: true,
    })
    const opened = (token: string) => ({
      ok: true,
      status: 201,
      json: async () => ({ preview_token: token }),
    })
    let finishRenewal!: (response: ReturnType<typeof opened>) => void
    const renewal = new Promise<ReturnType<typeof opened>>((resolve) => (finishRenewal = resolve))
    let opens = 0
    const expired: string[] = []
    const retried: [string, string | null][] = []
    const closed: (string | null)[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: unknown, init?: RequestInit) => {
        const path = new URL(String(input)).pathname
        const token = new Headers(init?.headers).get('X-Presensi-Preview-Token')
        if (path === '/v1/session' && init?.method === 'POST') {
          opens += 1
          return opens === 1 ? opened('expired-lease') : renewal
        }
        if (path === '/v1/session' && init?.method === 'DELETE') {
          closed.push(token)
          return { ok: true, status: 204 }
        }
        if (token === 'expired-lease') {
          expired.push(path)
          return { ok: false, status: 401 }
        }
        retried.push([path, token])
        if (path === '/v1/status') {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              device_id: 'dev-1',
              camera_open: true,
              frame_fresh: true,
              session_active: false,
              recognition_state: 'waiting_for_session',
            }),
          }
        }
        return { ok: true, status: 200, blob: async () => new Blob(['synthetic frame']) }
      }),
    )
    const urlWithStubs = URL as unknown as {
      createObjectURL: () => string
      revokeObjectURL: (url: string) => void
    }
    urlWithStubs.createObjectURL = () => 'blob:renewed-frame'
    urlWithStubs.revokeObjectURL = vi.fn()
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    let unmounted = false
    try {
      await flushPromises()
      expect([...expired].sort()).toEqual(['/v1/frame.jpg', '/v1/status'])
      expect(opens).toBe(2)
      finishRenewal(opened('renewed-lease'))
      await flushPromises()
      expect([...retried].sort()).toEqual([
        ['/v1/frame.jpg', 'renewed-lease'],
        ['/v1/status', 'renewed-lease'],
      ])
      expect(wrapper.get('[data-testid="camera-frame"] img').attributes('src')).toBe(
        'blob:renewed-frame',
      )
      expect(closed).toEqual(['expired-lease'])
      wrapper.unmount()
      unmounted = true
      await flushPromises()
      expect(closed).toEqual(['expired-lease', 'renewed-lease'])
    } finally {
      if (!unmounted) wrapper.unmount()
      vi.useRealTimers()
      if (originalLocation) Object.defineProperty(window, 'location', originalLocation)
    }
  })

  it('restarts polling after a switch with a frame in flight and ignores its late error', async () => {
    vi.useFakeTimers()
    const originalLocation = Object.getOwnPropertyDescriptor(window, 'location')
    Object.defineProperty(window, 'location', {
      value: { hostname: '127.0.0.1' },
      configurable: true,
      writable: true,
    })
    let frameCalls = 0
    let firstSignal: AbortSignal | null | undefined
    let finishOldFrame!: (result: { ok: boolean; status: number }) => void
    const lateFrame = new Promise<{ ok: boolean; status: number }>(
      (resolve) => (finishOldFrame = resolve),
    )
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: unknown, init?: RequestInit) => {
        const url = String(input)
        if (url.endsWith('/v1/session')) {
          return { ok: true, status: 201, json: async () => ({ preview_token: 'poll-token' }) }
        }
        if (url.endsWith('/v1/status')) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              device_id: 'dev-1',
              camera_open: true,
              frame_fresh: true,
              session_active: false,
              recognition_state: 'waiting_for_session',
            }),
          }
        }
        frameCalls += 1
        if (frameCalls === 1) {
          firstSignal = init?.signal
          return lateFrame
        }
        if (frameCalls === 2) {
          return { ok: true, status: 200, blob: async () => new Blob(['other selection']) }
        }
        if (frameCalls === 3) {
          return { ok: true, status: 200, blob: async () => new Blob(['current selection']) }
        }
        return { ok: true, status: 200, blob: async () => new Blob(['next current frame']) }
      }),
    )
    const urlWithStubs = URL as unknown as {
      createObjectURL: () => string
      revokeObjectURL: (url: string) => void
    }
    urlWithStubs.createObjectURL = () => `blob:frame-${frameCalls}`
    urlWithStubs.revokeObjectURL = vi.fn()
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    const image = '[data-testid="camera-frame"] img'
    try {
      await flushPromises()
      expect(frameCalls).toBe(1)
      const picker = wrapper.get('[data-testid="preview-device-select"]')
      await picker.setValue('dev-2')
      await flushPromises()
      expect(wrapper.find(image).exists()).toBe(false)
      await picker.setValue('dev-1')
      await flushPromises()
      expect(wrapper.get(image).attributes('src')).toBe('blob:frame-3')
      if (typeof AbortSignal.any === 'function') expect(firstSignal?.aborted).toBe(true)

      // The old fetch mock returns a response even after abort; its generation
      // must not alter the newly selected frame, warning, or cadence.
      finishOldFrame({ ok: false, status: 503 })
      await flushPromises()
      expect(wrapper.get(image).attributes('src')).toBe('blob:frame-3')
      expect(wrapper.text()).not.toContain('Frame kamera belum tersedia.')
      await vi.advanceTimersByTimeAsync(35)
      expect(frameCalls).toBe(4)
      expect(wrapper.get(image).attributes('src')).toBe('blob:frame-4')
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
      if (originalLocation) Object.defineProperty(window, 'location', originalLocation)
    }
  })

  it('meminta fullscreen pada root halaman saat tombol diklik', async () => {
    stubCompanion({ framesOk: 1 })
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    await flushPromises()
    const requestFullscreen = vi.fn(async () => undefined)
    const root = wrapper.element as HTMLElement
    Object.defineProperty(root, 'requestFullscreen', { value: requestFullscreen, writable: true })
    const button = wrapper
      .findAll('button')
      .find((candidate) => candidate.text().includes('Layar penuh'))
    expect(button?.exists()).toBe(true)
    await button?.trigger('click')
    await flushPromises()
    expect(requestFullscreen).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('warns when the frame freezes', async () => {
    stubCompanion({ framesOk: 2, failStatus: 500 })
    const wrapper = mount(CameraPreviewView, { global: { plugins: [laborantPinia()] } })
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 150))
    await flushPromises()
    expect(wrapper.find('[data-testid="camera-frame"] img').exists()).toBe(true)
    expect(wrapper.find('[data-testid="preview-stale-warning"]').exists()).toBe(false)

    const realNow = Date.now()
    vi.spyOn(Date, 'now').mockReturnValue(realNow + 10_000)
    await new Promise((resolve) => setTimeout(resolve, 700))
    await flushPromises()

    const warning = wrapper.find('[data-testid="preview-stale-warning"]')
    expect(warning.exists()).toBe(true)
    expect(warning.text()).toContain('Frame beku')
    wrapper.unmount()
  })
})
