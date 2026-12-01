import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '../stores/auth'
import DevicesView from './DevicesView.vue'

const api = vi.hoisted(() => ({
  listDevices: vi.fn(),
  listLaboratories: vi.fn(),
  getAiReadiness: vi.fn(),
  getDeviceRuntimeConfiguration: vi.fn(),
  provisionDeviceCredential: vi.fn(),
  rotateDeviceCredential: vi.fn(),
  createDevice: vi.fn(),
  updateDevice: vi.fn(),
  setDeviceCameraEnabled: vi.fn(),
  deleteDevice: vi.fn(),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    code?: string
    details?: { field: string; message: string }[]
  },
  ...api,
}))

const device = {
  device_id: '76f1f10d-df24-4ffc-a5bc-6ff273dc8e2b',
  name: 'Lab camera',
  device_type: 'edge_pc',
  deployment_profile: 'AI_EDGE',
  laboratory_id: 'lab-1',
  laboratory_code: 'LAB-1',
  laboratory_name: 'Laboratory 1',
  is_active: true,
  app_version: null,
  model_version: null,
  camera_status: 'unknown',
  last_seen_at: null,
  heartbeat_timeout_seconds: 60,
  latency_summary: null,
  health_status: 'offline',
}

function adminPinia() {
  const pinia = createPinia()
  useAuthStore(pinia).$patch({
    accessToken: 'test-token',
    expiresAt: Date.now() + 60_000,
    account: {
      id: 'admin-1',
      email: 'admin@example.test',
      full_name: 'Test Admin',
      roles: ['ADMIN'],
      must_change_password: false,
    },
  })
  return pinia
}

describe('device installation setup', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.localStorage.clear()
    api.getAiReadiness.mockResolvedValue({
      deployment_profile: 'AI_EDGE',
      enrollment_models_ready: true,
      enrollment_model_version: 'opencv-zoo-sface-2021dec',
      enrollment_quality_revision: 0,
      central_ai_status: 'disabled',
      central_ai_models_ready: null,
      central_ai_model_version: null,
      central_ai_thresholds_configured: null,
      central_ai_recognition_ready: null,
      central_ai_config_desired_revision: null,
      central_ai_config_applied_revision: null,
      central_ai_config_sync_status: null,
    })
    api.getDeviceRuntimeConfiguration.mockResolvedValue({
      device_id: device.device_id,
      deployment_profile: 'AI_EDGE',
      camera_enabled: true,
      revision: 1,
      settings: {
        min_top1_similarity: null,
        min_top1_top2_margin: null,
        calibration_reference: null,
      },
      applied_revision: 0,
      apply_status: 'not_configured',
      error_code: null,
      updated_at: null,
    })
    api.listDevices.mockResolvedValue({
      items: [device],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    api.listLaboratories.mockResolvedValue({
      items: [],
      pagination: { total: 0, limit: 100, offset: 0 },
    })
    api.provisionDeviceCredential.mockResolvedValue({
      device_id: device.device_id,
      token: 'a'.repeat(48),
      expires_at: '2026-11-01T00:00:00Z',
      previous_token_valid_until: null,
    })
    api.deleteDevice.mockImplementation(async () => {
      api.listDevices.mockResolvedValue({
        items: [],
        pagination: { total: 0, limit: 10, offset: 0 },
      })
    })
  })

  it.each([
    [
      'full',
      'full',
      'Antrean penuh. Gunakan presensi manual jika kehadiran belum tercatat di Core.',
    ],
    ['available', 'available', 'Antrean belum penuh'],
    ['stale', 'stale', 'Laporan kapasitas antrean kedaluwarsa'],
    ['future-state', 'unknown', 'Kapasitas antrean belum dilaporkan'],
    [undefined, 'unknown', 'Kapasitas antrean belum dilaporkan'],
  ])(
    'shows queue capacity without inferring it from delivery counts (%s)',
    async (wire, state, copy) => {
      api.listDevices.mockResolvedValue({
        items: [
          {
            ...device,
            camera_enabled: true,
            camera_status: 'online',
            last_seen_at: '2026-11-06T06:20:00Z',
            health_status: wire === 'full' ? 'warning' : 'online',
            pending_events: wire === 'full' ? 1 : 50,
            dead_letter_events: 0,
            ...(wire === undefined ? {} : { queue_saturation_state: wire }),
          },
        ],
        pagination: { total: 1, limit: 10, offset: 0 },
      })
      const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
      try {
        await flushPromises()
        const cell = wrapper.get('[data-testid="device-queue-saturation"]')
        expect(cell.text()).toBe(copy)
        expect(cell.attributes('data-state')).toBe(state)
        expect(wrapper.get('[data-label="Status"] > span').text()).toBe(
          wire === 'full' ? 'Perlu perhatian' : 'Online',
        )
        expect(wrapper.text().includes('Gunakan presensi manual')).toBe(wire === 'full')
      } finally {
        wrapper.unmount()
      }
    },
  )

  it('hides capacity guidance when the inventory refresh fails; only a fresh read restores it', async () => {
    const full = {
      ...device,
      camera_enabled: true,
      camera_status: 'online',
      health_status: 'warning',
      last_seen_at: '2026-11-06T06:20:00Z',
      queue_saturation_state: 'full',
    }
    const first = { items: [full], pagination: { total: 1, limit: 10, offset: 0 } }
    const selector = '[data-testid="device-queue-saturation"]'
    api.listDevices.mockResolvedValue(first)
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    try {
      await flushPromises()
      expect(wrapper.get(selector).attributes('data-state')).toBe('full')
      api.listDevices.mockRejectedValueOnce(new Error('Inventory offline'))
      await wrapper.get('form[role="search"]').trigger('submit')
      await flushPromises()
      expect(wrapper.find(selector).exists()).toBe(false)
      expect(wrapper.text()).not.toContain('Gunakan presensi manual')
      api.listDevices.mockResolvedValueOnce({
        ...first,
        items: [{ ...full, queue_saturation_state: 'stale' }],
      })
      await wrapper.get('[data-testid="retry-device-inventory"]').trigger('click')
      await flushPromises()
      expect(wrapper.get(selector).attributes('data-state')).toBe('stale')
      expect(wrapper.text()).not.toContain('Gunakan presensi manual')
    } finally {
      wrapper.unmount()
    }
  })

  it('recovers the edit laboratory catalogue without trusting stale options or changing the binding', async () => {
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    const findButton = (name: string) =>
      wrapper.findAll('button').find((button) => button.text().trim() === name)!
    let resolveOld!: (value: unknown) => void
    try {
      await flushPromises()
      api.listLaboratories
        .mockReturnValueOnce(new Promise((resolve) => (resolveOld = resolve)))
        .mockRejectedValueOnce(new Error('Catalogue offline'))
        .mockResolvedValueOnce({
          items: [{ id: 'lab-active', code: 'ACT', name: 'Lab aktif' }],
          pagination: { total: 1 },
        })
      await wrapper.get('button[title="Ubah perangkat"]').trigger('click')
      await findButton('Batal').trigger('click')
      await wrapper.get('button[title="Ubah perangkat"]').trigger('click')
      await flushPromises()
      const name = wrapper.get<HTMLInputElement>('[data-testid="register-device-name"]')
      const select = wrapper.get<HTMLSelectElement>('[data-testid="register-device-lab"]')
      const submit = wrapper.get('[data-testid="submit-device-registration"]')
      await name.setValue('Draft perangkat')
      expect(submit.attributes('disabled')).toBeDefined()
      expect(wrapper.get('[role="dialog"] [role="alert"]').text()).toContain('Daftar laboratorium')
      await wrapper.get('#device-registration-form').trigger('submit')
      expect(api.updateDevice).not.toHaveBeenCalled()
      await wrapper.get('[data-testid="retry-device-labs"]').trigger('click')
      await flushPromises()
      resolveOld({ items: [{ id: 'lab-stale', code: 'OLD', name: 'Lab basi' }] })
      await flushPromises()
      expect(select.text()).toContain('Lab aktif')
      expect(select.text()).not.toContain('Lab basi')
      expect(select.element.value).toBe(device.laboratory_id)
      expect(name.element.value).toBe('Draft perangkat')
      api.updateDevice.mockResolvedValueOnce(device)
      await submit.trigger('click')
      await flushPromises()
      expect(api.updateDevice).toHaveBeenCalledExactlyOnceWith(device.device_id, {
        name: 'Draft perangkat',
        is_active: true,
      })
    } finally {
      wrapper.unmount()
    }
  })

  it('auto-fills local AI_EDGE setup and hides STB-only controls', async () => {
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    expect(wrapper.text()).not.toContain('PIN layar per lab')
    expect(wrapper.find('[data-testid="laboratory-display-pin-table"]').exists()).toBe(false)
    expect(wrapper.find('.devices-view__profile-note').text()).toContain('satu PC kamera')
    expect(wrapper.find('#device-central-ai-url').exists()).toBe(false)
    expect(wrapper.find('#device-connection-mode').exists()).toBe(false)
    expect(wrapper.find('[data-testid="device-setup-defaults-card"]').text()).toContain(
      'http://127.0.0.1:8000',
    )
    expect(wrapper.find('#device-default-model-version').exists()).toBe(false)
    await wrapper.get('.devices-view__advanced-defaults > summary').trigger('click')
    await wrapper.get('[data-testid="edit-device-setup-defaults"]').trigger('click')
    expect(
      wrapper.get('[data-testid="device-setup-defaults-dialog"]').text().toLowerCase(),
    ).toContain('token perangkat tidak disimpan')
    await wrapper.get('#device-default-core-api-url').setValue('https://unsaved.school.test')
    await wrapper.get('.st-modal__foot button').trigger('click')
    expect(wrapper.find('[data-testid="device-setup-defaults-dialog"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="device-setup-defaults-card"]').text()).toContain(
      'http://127.0.0.1:8000',
    )
    await wrapper.get('[data-testid="edit-device-setup-defaults"]').trigger('click')
    expect((wrapper.get('#device-default-core-api-url').element as HTMLInputElement).value).toBe(
      'http://127.0.0.1:8000',
    )
    expect(wrapper.get('#device-default-model-version').attributes('disabled')).toBeDefined()
    expect((wrapper.get('#device-default-model-version').element as HTMLInputElement).value).toBe(
      'opencv-zoo-sface-2021dec',
    )
    await wrapper.get('[data-testid="save-device-setup-defaults"]').trigger('click')
    expect(wrapper.find('[data-testid="device-setup-defaults-dialog"]').exists()).toBe(false)
    const savedDefaults = JSON.parse(
      window.localStorage.getItem('presensi.device-setup-defaults.v1') ?? '{}',
    ) as { coreApiUrl?: string; modelVersion?: string }
    expect(savedDefaults.coreApiUrl).toBe('http://127.0.0.1:8000')
    expect(savedDefaults.modelVersion).toBe('opencv-zoo-sface-2021dec')
    expect(
      wrapper.findAll('button').some((button) => button.text().trim() === 'Daftarkan perangkat'),
    ).toBe(false)
    const credentialButton = wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Lanjutkan setup')
    expect(credentialButton).toBeDefined()
    await credentialButton!.trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="device-credential-dialog"]').text()).toContain(
      'Buat akses agent satu kali',
    )
    expect(api.provisionDeviceCredential).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="edge-wizard-provision"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="device-credential-dialog"]').text()).toContain(
      'Jalankan setup di PC kamera',
    )
    await wrapper.get('#device-install-platform').setValue('windows')

    expect(wrapper.get('[data-testid="device-install-command"]').text()).toContain(
      '-UseWorkingCopy',
    )
    expect(wrapper.get('[data-testid="device-install-command"]').text()).toContain(device.device_id)
    expect(api.provisionDeviceCredential).toHaveBeenCalledWith(device.device_id)

    expect(wrapper.find('#device-connection-mode').exists()).toBe(false)
    expect((wrapper.get('#device-core-api-url').element as HTMLInputElement).value).toBe(
      'http://127.0.0.1:8000',
    )
    expect(wrapper.get('#device-install-platform').element).toBeDefined()
    expect(wrapper.text()).toContain('Paket setup berisi token rahasia')
    wrapper.unmount()
  })

  it('shows camera read latency when reported and removes duplicate preview actions', async () => {
    api.listDevices.mockResolvedValue({
      items: [
        {
          ...device,
          latency_summary: { p50_ms: 18.4, p95_ms: 42.7 },
        },
      ],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    expect(wrapper.get('[data-label="Baca kamera p50 / p95"]').text()).toContain('18.4 / 42.7 ms')
    expect(wrapper.text()).not.toContain('Uji kamera')
    expect(wrapper.text()).not.toContain('Uji wajah di preview AI_EDGE')
    wrapper.unmount()
  })

  it('explains when the agent has not reported camera read latency yet', async () => {
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    expect(wrapper.get('[data-label="Baca kamera p50 / p95"]').text()).toBe('Belum ada sampel')
    wrapper.unmount()
  })

  it('opens device registration and edit forms in modals', async () => {
    const createdDevice = {
      ...device,
      device_id: 'new-device-id',
      name: 'Camera PC 2',
      last_seen_at: null,
    }
    api.listDevices.mockResolvedValue({
      items: [],
      pagination: { total: 0, limit: 10, offset: 0 },
    })
    api.listLaboratories.mockResolvedValue({
      items: [
        {
          id: 'lab-1',
          code: 'LAB-1',
          name: 'Laboratory 1',
          location: null,
          is_active: true,
          created_at: '2026-11-01T00:00:00Z',
          updated_at: '2026-11-01T00:00:00Z',
          has_display_pin: false,
        },
      ],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.createDevice.mockResolvedValue(createdDevice)
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    const addButton = wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Siapkan kamera')
    expect(addButton).toBeDefined()
    await addButton!.trigger('click')
    expect(wrapper.get('.st-modal[role="dialog"] h2').text()).toBe('Siapkan PC kamera')
    await wrapper.get('[data-testid="register-device-name"]').setValue('Camera PC 2')
    await wrapper.get('[data-testid="register-device-lab"]').setValue('lab-1')
    await wrapper.get('[data-testid="submit-device-registration"]').trigger('click')
    await flushPromises()

    expect(api.createDevice).toHaveBeenCalledWith({
      name: 'Camera PC 2',
      laboratory_id: 'lab-1',
      deployment_profile: 'AI_EDGE',
      device_type: 'edge_pc',
    })
    expect(wrapper.find('[data-testid="device-credential-dialog"]').exists()).toBe(true)
    expect(api.provisionDeviceCredential).toHaveBeenCalledWith(createdDevice.device_id)
    wrapper.unmount()

    api.listDevices.mockResolvedValue({
      items: [device],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    const editWrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    const editButton = editWrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Ubah')
    expect(editButton).toBeDefined()
    await editButton!.trigger('click')
    expect(editWrapper.get('.st-modal[role="dialog"] h2').text()).toBe('Ubah perangkat')
    expect(editWrapper.get('[data-testid="submit-device-registration"]').text()).toContain(
      'Simpan perubahan',
    )
    editWrapper.unmount()
  })

  it('focuses the custom credential dialog on open and restores focus after keyboard dismissal', async () => {
    api.listDevices.mockResolvedValue({
      items: [{ ...device, camera_enabled: true, last_seen_at: '2026-11-19T01:00:00Z' }],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    const wrapper = mount(DevicesView, {
      attachTo: document.body,
      global: { plugins: [adminPinia()], stubs: ['RouterLink'] },
    })
    try {
      await flushPromises()
      const trigger = wrapper
        .findAll('button')
        .find((button) => button.text().trim() === 'Kredensial')!
      trigger.element.focus()
      await trigger.trigger('click')
      const panel = wrapper.get('[data-testid="device-credential-dialog"]')
      expect(document.activeElement).toBe(panel.element)
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', cancelable: true }))
      await flushPromises()
      expect(wrapper.find('[data-testid="device-credential-dialog"]').exists()).toBe(false)
      expect(document.activeElement).toBe(trigger.element)
      expect(api.provisionDeviceCredential).not.toHaveBeenCalled()
      expect(api.rotateDeviceCredential).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it.each(['stale reply', 'stale rejection'] as const)(
    'keeps the current edge readiness after an older device runtime %s',
    async (outcome) => {
      const old = { ...device, model_version: 'opencv-zoo-sface-2021dec' }
      const newer = { ...old, device_id: 'new-camera-fixture', name: 'Replacement camera' }
      const page = { items: [old], pagination: { total: 1 } }
      api.listDevices.mockResolvedValue(page)
      const runtime = {
        device_id: newer.device_id,
        deployment_profile: 'AI_EDGE',
        camera_enabled: true,
        revision: 1,
        settings: {
          min_top1_similarity: 0.4,
          min_top1_top2_margin: 0.1,
          calibration_reference: 'synthetic-lab-calibration',
        },
        applied_revision: 1,
        apply_status: 'applied',
        error_code: null,
        updated_at: null,
      }
      type Runtime = typeof runtime
      let settleOld!: (value: Runtime) => void
      let failOld!: (error: Error) => void
      api.getDeviceRuntimeConfiguration
        .mockReturnValueOnce(
          new Promise<Runtime>((resolve, reject) => {
            settleOld = resolve
            failOld = reject
          }),
        )
        .mockResolvedValueOnce(runtime)
      const w = mount(DevicesView, { global: { plugins: [adminPinia()] } })
      try {
        await flushPromises()
        expect(api.getDeviceRuntimeConfiguration).toHaveBeenCalledExactlyOnceWith(old.device_id)
        api.listDevices.mockResolvedValue({ ...page, items: [newer] })
        await w.get('select[aria-label="Filter status perangkat"]').setValue('online')
        await flushPromises()
        expect(api.getDeviceRuntimeConfiguration).toHaveBeenLastCalledWith(newer.device_id)
        expect(w.get('[data-testid="edge-setup-progress"]').text()).toContain(
          'AI siap menerima sesi',
        )
        if (outcome === 'stale reply') {
          settleOld({ ...runtime, device_id: old.device_id, apply_status: 'error' })
        } else {
          failOld(new Error('old camera unavailable'))
        }
        await flushPromises()
        const setup = w.get('[data-testid="edge-setup-progress"]')
        expect(setup.text()).toContain('AI siap menerima sesi')
        expect(setup.text()).not.toContain('Konfigurasi AI gagal diterapkan')
      } finally {
        w.unmount()
      }
    },
  )

  it('explains why a newly registered device is active in the registry but offline', async () => {
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    expect(wrapper.text()).toContain('Perangkat terdaftar, tetapi agent belum melaporkan status.')
    expect(
      wrapper.findAll('button').some((button) => button.text().trim() === 'Lanjutkan setup'),
    ).toBe(true)
    expect(wrapper.find('button[aria-label="Jeda kamera"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Batas waktu 60 detik')
    wrapper.unmount()
  })

  it('keeps the acknowledged camera pause while replacing an older device refresh', async () => {
    const enabled = {
      ...device,
      camera_enabled: true,
      camera_status: 'online',
      last_seen_at: '2026-11-19T01:00:00Z',
    }
    const paused = { ...enabled, camera_enabled: false }
    const page = { items: [enabled], pagination: { total: 1 } }
    api.listDevices.mockResolvedValue(page)
    let acknowledge!: (value: typeof paused) => void
    let oldRefresh!: (value: typeof page) => void
    let currentRefresh!: (value: typeof page) => void
    api.setDeviceCameraEnabled.mockReturnValueOnce(
      new Promise((resolve) => {
        acknowledge = resolve
      }),
    )
    const wrapper = mount(DevicesView, {
      global: { plugins: [adminPinia()], stubs: ['RouterLink'] },
    })
    try {
      await flushPromises()
      const initialSetupReads = api.getDeviceRuntimeConfiguration.mock.calls.length
      await wrapper.get('button[aria-label="Jeda kamera"]').trigger('click')
      api.listDevices.mockReturnValueOnce(
        new Promise((resolve) => {
          oldRefresh = resolve
        }),
      )
      await wrapper.get('select[aria-label="Filter status perangkat"]').setValue('online')
      await flushPromises()
      expect(oldRefresh).toBeTypeOf('function')
      api.listDevices.mockReturnValueOnce(
        new Promise((resolve) => {
          currentRefresh = resolve
        }),
      )
      acknowledge(paused)
      await flushPromises()
      oldRefresh(page)
      await flushPromises()
      expect(wrapper.find('button[aria-label="Aktifkan kamera"]').exists()).toBe(true)
      expect(wrapper.find('button[aria-label="Jeda kamera"]').exists()).toBe(false)
      expect(api.setDeviceCameraEnabled).toHaveBeenCalledExactlyOnceWith(device.device_id, false)
      expect(currentRefresh).toBeTypeOf('function')
      expect(api.listDevices.mock.lastCall?.[0]).toMatchObject({ health_status: 'online' })
      const newDevice = { ...paused, camera_status: 'disabled' }
      api.listDevices.mockResolvedValue({ ...page, items: [newDevice] })
      currentRefresh({ ...page, items: [newDevice] })
      await flushPromises()
      expect(wrapper.text()).toContain('Dijeda admin')
      expect(api.getDeviceRuntimeConfiguration).toHaveBeenCalledTimes(initialSetupReads)
      const setupReads = api.listDevices.mock.calls.filter(([options]) => options.limit === 1)
      expect(setupReads).toHaveLength(1)
    } finally {
      wrapper.unmount()
    }
  })

  it('does not show an empty inventory as a successful first read after a request fails', async () => {
    api.listDevices.mockRejectedValueOnce(new Error('inventory read failed'))
    const wrapper = mount(DevicesView, {
      global: { plugins: [adminPinia()], stubs: ['RouterLink'] },
    })
    try {
      await flushPromises()
      expect(wrapper.get('[data-testid="device-inventory-warning"]').text()).toContain(
        'Daftar perangkat belum dapat dimuat',
      )
      expect(wrapper.text()).not.toContain('Belum ada perangkat dalam daftar ini.')
      await wrapper.get('[data-testid="retry-device-inventory"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="device-inventory-warning"]').exists()).toBe(false)
      expect(wrapper.text()).toContain(device.name)
      expect(api.listDevices.mock.calls).toHaveLength(2)
      expect(api.getAiReadiness).toHaveBeenCalledOnce()
      expect(api.getDeviceRuntimeConfiguration).not.toHaveBeenCalled()
      expect(api.setDeviceCameraEnabled).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })

  it('labels retained inventory and does not clear its warning on an obsolete filter response', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    const firstReadAt = '2026-12-01T10:00:00.000Z'
    vi.setSystemTime(new Date(firstReadAt))
    const online = {
      ...device,
      camera_enabled: true,
      health_status: 'online',
      camera_status: 'online',
      last_seen_at: '2026-12-01T09:59:00Z',
    }
    const inventory = (items: (typeof online)[]) => ({ items, pagination: { total: items.length } })
    api.listDevices.mockResolvedValue(inventory([online]))
    const wrapper = mount(DevicesView, {
      global: { plugins: [adminPinia()], stubs: ['RouterLink'] },
    })
    let finishOldRetry!: (result: ReturnType<typeof inventory>) => void
    let finishMatchingRetry!: (result: ReturnType<typeof inventory>) => void
    try {
      await flushPromises()
      vi.setSystemTime(new Date('2026-12-01T10:03:00Z'))
      api.listDevices.mockRejectedValueOnce(new Error('offline filter read failed'))
      const filter = wrapper.get('select[aria-label="Filter status perangkat"]')
      await filter.setValue('offline')
      await flushPromises()
      const warning = () => wrapper.get('[data-testid="device-inventory-warning"]')
      const retry = () => wrapper.get('[data-testid="retry-device-inventory"]')
      expect(warning().text()).toContain('data terakhir')
      expect(warning().text()).toContain('belum cocok dengan filter')
      expect(warning().get('time').attributes('datetime')).toBe(firstReadAt)
      expect(wrapper.get('[aria-label="Status sebelumnya: Online"]').classes()).not.toContain(
        'status-badge--online',
      )

      api.listDevices.mockReturnValueOnce(new Promise((resolve) => (finishOldRetry = resolve)))
      await retry().trigger('click')
      expect(retry().attributes('aria-busy')).toBe('true')
      const count = api.listDevices.mock.calls.length
      await retry().trigger('click')
      expect(api.listDevices).toHaveBeenCalledTimes(count)
      expect(warning().get('time').attributes('datetime')).toBe(firstReadAt)
      expect(api.listDevices.mock.lastCall?.[0]).toMatchObject({ health_status: 'offline' })

      api.listDevices.mockRejectedValueOnce(new Error('warning filter read failed'))
      await filter.setValue('warning')
      await flushPromises()
      finishOldRetry(inventory([{ ...online, name: 'Not current' }]))
      await flushPromises()
      expect(wrapper.text()).not.toContain('Not current')
      expect(warning().get('time').attributes('datetime')).toBe(firstReadAt)
      expect(retry().attributes('aria-busy')).toBe('false')
      expect(api.listDevices.mock.lastCall?.[0]).toMatchObject({ health_status: 'warning' })

      api.listDevices.mockReturnValueOnce(new Promise((resolve) => (finishMatchingRetry = resolve)))
      await retry().trigger('click')
      expect(warning().text()).toContain('data terakhir')
      finishMatchingRetry(inventory([{ ...online, health_status: 'warning', name: 'Current lab' }]))
      await flushPromises()
      expect(wrapper.find('[data-testid="device-inventory-warning"]').exists()).toBe(false)
      expect(wrapper.get('[aria-label="Status Perlu perhatian"]').text()).toBe('Perlu perhatian')
      expect(wrapper.text()).toContain('Current lab')
      expect(api.getAiReadiness).toHaveBeenCalledOnce()
      expect(api.setDeviceCameraEnabled).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
      vi.useRealTimers()
    }
  })

  it('keeps action errors separate and does not hide a stale warning during automatic retry', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    const visibility = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const online = {
      ...device,
      camera_enabled: true,
      health_status: 'online',
      camera_status: 'online',
      last_seen_at: '2026-12-01T09:59:00Z',
    }
    const result = { items: [online], pagination: { total: 1 } }
    api.listDevices.mockResolvedValue(result)
    const wrapper = mount(DevicesView, {
      global: { plugins: [adminPinia()], stubs: ['RouterLink'] },
    })
    let finishPolling!: (value: typeof result) => void
    try {
      await flushPromises()
      api.listDevices.mockRejectedValueOnce(new Error('table offline'))
      await vi.advanceTimersByTimeAsync(15000)
      await flushPromises()
      expect(wrapper.find('[data-testid="device-inventory-warning"]').exists()).toBe(true)

      api.setDeviceCameraEnabled.mockRejectedValueOnce(new Error('write error'))
      await wrapper.get('button[aria-label="Jeda kamera"]').trigger('click')
      await flushPromises()
      const actionError = wrapper.get('[data-testid="device-camera-action-error"]')
      expect(actionError.text()).toContain('Permintaan tidak dapat diproses')
      expect(wrapper.get('[data-testid="device-inventory-warning"]').text()).toContain(
        'data terakhir',
      )

      api.listDevices.mockReturnValueOnce(new Promise((resolve) => (finishPolling = resolve)))
      await vi.advanceTimersByTimeAsync(15000)
      await flushPromises()
      expect(wrapper.get('[data-testid="retry-device-inventory"]').attributes('aria-busy')).toBe(
        'true',
      )
      expect(wrapper.get('[data-testid="device-inventory-warning"]').text()).toContain(
        'data terakhir',
      )
      expect(wrapper.find('[aria-label="Status sebelumnya: Online"]').exists()).toBe(true)
      finishPolling(result)
      await flushPromises()
      expect(wrapper.find('[data-testid="device-inventory-warning"]').exists()).toBe(false)
      expect(wrapper.find('[aria-label="Status Online"]').exists()).toBe(true)
      expect(wrapper.find('[data-testid="device-camera-action-error"]').exists()).toBe(true)
    } finally {
      wrapper.unmount()
      visibility.mockRestore()
      vi.useRealTimers()
    }
  })

  it('explains a warning caused by the admin pausing the camera', async () => {
    api.listDevices.mockResolvedValue({
      items: [
        {
          ...device,
          camera_enabled: false,
          camera_status: 'disabled',
          health_status: 'warning',
          last_seen_at: '2026-11-19T01:00:00Z',
        },
      ],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    expect(wrapper.get('[data-label="Status"]').text()).toContain('Kamera dijeda oleh admin.')
    wrapper.unmount()
  })

  it('requires confirmation, then deactivates the edge device from the registry', async () => {
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    await wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Hapus')!
      .trigger('click')

    expect(wrapper.get('[data-testid="device-delete-dialog"]').text()).toContain(
      'Data presensi dan audit lama tetap tersimpan',
    )
    expect(api.deleteDevice).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="device-delete-dialog"] .st-btn--danger').trigger('click')
    await flushPromises()

    expect(api.deleteDevice).toHaveBeenCalledWith(device.device_id, { permanent: false })
    expect(wrapper.text()).toContain('Belum ada perangkat dalam daftar ini.')
    expect(
      wrapper.findAll('button').some((button) => button.text().trim() === 'Siapkan kamera'),
    ).toBe(true)
    wrapper.unmount()
  })

  it('allows editing and permanently removing an inactive device', async () => {
    const inactiveDevice = { ...device, is_active: false }
    api.listDevices.mockImplementation(async (query: { is_active?: boolean }) =>
      query.is_active === true
        ? { items: [], pagination: { total: 0, limit: 10, offset: 0 } }
        : { items: [inactiveDevice], pagination: { total: 1, limit: 10, offset: 0 } },
    )
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()

    await wrapper.get('input[type="checkbox"]').setValue(true)
    await flushPromises()
    const editButton = wrapper.findAll('button').find((button) => button.text().trim() === 'Ubah')
    expect(editButton?.attributes('disabled')).toBeUndefined()
    await editButton!.trigger('click')
    expect(wrapper.get('.st-modal[role="dialog"] h2').text()).toBe('Ubah perangkat')
    await wrapper.get('.st-modal__foot button').trigger('click')
    await flushPromises()

    const permanentDeleteButton = wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Hapus permanen')
    expect(permanentDeleteButton?.attributes('disabled')).toBeUndefined()
    await permanentDeleteButton!.trigger('click')
    expect(wrapper.get('[data-testid="device-delete-dialog"]').text()).toContain('Hapus permanen')
    expect(api.deleteDevice).not.toHaveBeenCalled()
    await wrapper.get('[data-testid="device-delete-dialog"] .st-btn--danger').trigger('click')
    await flushPromises()

    expect(api.deleteDevice).toHaveBeenCalledWith(device.device_id, { permanent: true })
    wrapper.unmount()
  })

  it('requires private API origins for an Armbian STB gateway', async () => {
    const gateway = {
      ...device,
      device_type: 'camera_gateway',
      deployment_profile: 'STB_GATEWAY',
    }
    api.listDevices.mockResolvedValue({
      items: [gateway],
      pagination: { total: 1, limit: 10, offset: 0 },
    })
    api.getAiReadiness.mockResolvedValue({
      deployment_profile: 'AI_CENTRAL',
      enrollment_models_ready: true,
      enrollment_model_version: 'opencv-zoo-sface-2021dec',
      enrollment_quality_revision: 0,
      central_ai_status: 'degraded',
      central_ai_models_ready: true,
      central_ai_model_version: 'opencv-zoo-sface-2021dec',
      central_ai_thresholds_configured: false,
      central_ai_recognition_ready: false,
      central_ai_config_desired_revision: 0,
      central_ai_config_applied_revision: 0,
      central_ai_config_sync_status: 'pending',
    })
    const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()] } })
    await flushPromises()
    const credentialButton = wrapper
      .findAll('button')
      .find((button) => button.text().trim() === 'Siapkan agent')
    expect(credentialButton).toBeDefined()
    await credentialButton!.trigger('click')
    await wrapper.get('[data-testid="device-credential-dialog"] .st-btn--primary').trigger('click')
    await flushPromises()

    expect((wrapper.get('#device-install-platform').element as HTMLSelectElement).value).toBe(
      'armbian',
    )
    expect((wrapper.get('#device-connection-mode').element as HTMLSelectElement).value).toBe(
      'same-host',
    )
    expect((wrapper.get('#device-core-api-url').element as HTMLInputElement).value).toBe(
      'http://127.0.0.1:8000',
    )
    await wrapper.get('#device-connection-mode').setValue('private-network')
    await wrapper.get('#device-core-api-url').setValue('https://core.school.test')
    await wrapper.get('#device-central-ai-url').setValue('https://ai.school.test')

    const command = wrapper.get('[data-testid="device-install-command"]').text()
    expect(command).toContain('curl -fsSL')
    expect(command).toContain('https://core.school.test')
    expect(command).toContain('https://ai.school.test')
    expect(command).toContain(gateway.device_id)
    expect(command).not.toContain('a'.repeat(48))
    wrapper.unmount()
  })
})

it.each([false, true])(
  'withholds Edge registration until setup registry is verified (registered=%s)',
  async (registered) => {
    vi.clearAllMocks()
    api.getAiReadiness.mockResolvedValue({
      deployment_profile: 'AI_EDGE',
      enrollment_models_ready: true,
      enrollment_model_version: 'model-fixture',
    })
    api.listDevices.mockImplementation(async ({ limit }) => {
      if (limit === 1) throw new Error('Setup registry offline')
      return { items: [device], pagination: { total: 1 } }
    })
    api.getDeviceRuntimeConfiguration.mockResolvedValue({ device_id: device.device_id })
    const w = mount(DevicesView, { global: { plugins: [adminPinia()], stubs: ['RouterLink'] } })
    try {
      await flushPromises()
      const setup = w.get('[data-testid="edge-setup-progress"]')
      expect(setup.text()).not.toContain('Belum terdaftar')
      expect(setup.find('[data-testid="start-edge-setup"]').exists()).toBe(false)
      expect(setup.get('[role="alert"]').text()).toContain(
        'Status registrasi AI_EDGE belum dapat dipastikan',
      )
      expect(w.get('table').text()).toContain(device.name)
      const filteredCount = api.listDevices.mock.calls.filter(
        ([options]) => options.limit !== 1,
      ).length
      api.listDevices.mockResolvedValueOnce({
        items: registered ? [device] : [],
        pagination: { total: registered ? 1 : 0 },
      })
      await setup.get('[data-testid="retry-edge-setup-registry"]').trigger('click')
      await flushPromises()
      expect(setup.text()).toContain(registered ? device.name : 'Belum terdaftar')
      expect(setup.find('[data-testid="start-edge-setup"]').exists()).toBe(!registered)
      expect(setup.find('[data-testid="continue-edge-setup"]').exists()).toBe(registered)
      expect(api.listDevices.mock.calls.filter(([options]) => options.limit !== 1)).toHaveLength(
        filteredCount,
      )
      expect(api.createDevice).not.toHaveBeenCalled()
    } finally {
      w.unmount()
    }
  },
)

it('keeps first-load setup profile failure visible and retries without resetting the inventory filter', async () => {
  vi.clearAllMocks()
  api.getAiReadiness.mockRejectedValueOnce(new Error('Profil setup tidak tersedia'))
  api.listDevices.mockImplementation(async ({ limit }) => ({
    items: limit === 1 ? [] : [device],
    pagination: { total: limit === 1 ? 0 : 1 },
  }))
  const wrapper = mount(DevicesView, { global: { plugins: [adminPinia()], stubs: ['RouterLink'] } })
  try {
    await flushPromises()
    expect(wrapper.get('table').text()).toContain(device.name)
    expect(wrapper.get('[data-testid="device-setup-profile-error"]').text()).toContain(
      'Profil setup perangkat belum dapat diperiksa',
    )
    expect(wrapper.find('[data-testid="start-edge-setup"]').exists()).toBe(false)
    await wrapper.get('select[aria-label="Filter status perangkat"]').setValue('online')
    await flushPromises()
    expect(wrapper.find('[data-testid="device-setup-profile-error"]').exists()).toBe(true)
    const listReads = api.listDevices.mock.calls.length
    let complete!: () => void
    api.getAiReadiness.mockReturnValueOnce(
      new Promise((resolve) => {
        complete = () =>
          resolve({
            deployment_profile: 'AI_EDGE',
            enrollment_models_ready: true,
            enrollment_model_version: 'model-fixture',
          })
      }),
    )
    const retry = wrapper.get('[data-testid="retry-device-setup-profile"]')
    await retry.trigger('click')
    expect(retry.attributes('aria-busy')).toBe('true')
    await retry.trigger('click')
    expect(api.getAiReadiness).toHaveBeenCalledTimes(2)
    expect(api.listDevices).toHaveBeenCalledTimes(listReads)
    expect(wrapper.get('table').text()).toContain(device.name)
    expect(wrapper.find('[data-testid="start-edge-setup"]').exists()).toBe(false)
    complete()
    await flushPromises()
    expect(wrapper.find('[data-testid="device-setup-profile-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="start-edge-setup"]').exists()).toBe(true)
    expect(api.listDevices.mock.calls.slice(listReads).map(([query]) => query)).toEqual([
      expect.objectContaining({
        limit: 10,
        offset: 0,
        deployment_profile: 'AI_EDGE',
        health_status: 'online',
      }),
      expect.objectContaining({ limit: 1, offset: 0, deployment_profile: 'AI_EDGE' }),
    ])
    expect(api.createDevice).not.toHaveBeenCalled()
  } finally {
    wrapper.unmount()
  }
})

it('does not request or offer setup profile recovery for restricted roles', async () => {
  vi.clearAllMocks()
  const pinia = adminPinia()
  const auth = useAuthStore(pinia)
  auth.$patch({
    account: { ...auth.account!, roles: ['LABORANT'], permissions: ['device_operate'] },
  })
  api.listDevices.mockResolvedValue({ items: [device], pagination: { total: 1 } })
  const wrapper = mount(DevicesView, { global: { plugins: [pinia], stubs: ['RouterLink'] } })
  try {
    await flushPromises()
    expect(wrapper.get('table').text()).toContain(device.name)
    expect(api.getAiReadiness).not.toHaveBeenCalled()
    expect(wrapper.find('[data-testid="retry-device-setup-profile"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="start-edge-setup"]').exists()).toBe(false)
  } finally {
    wrapper.unmount()
  }
})
