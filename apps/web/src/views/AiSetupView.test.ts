import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AiSetupView from './AiSetupView.vue'

const api = vi.hoisted(() => ({
  getAiReadiness: vi.fn(),
  getCentralRecognitionConfiguration: vi.fn(),
  getDeviceRuntimeConfiguration: vi.fn(),
  getEnrollmentQualityConfiguration: vi.fn(),
  listDevices: vi.fn(),
  saveCentralRecognitionConfiguration: vi.fn(),
  saveEdgeDeviceConfiguration: vi.fn(),
  saveEnrollmentQualityConfiguration: vi.fn(),
  saveGatewayDeviceConfiguration: vi.fn(),
}))

vi.mock('../api/browserCapture', () => ({
  getCaptureCapabilities: vi
    .fn()
    .mockResolvedValue({ deployment_profile: 'AI_WEB_CENTRAL', enabled: true }),
}))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    code?: string
    details?: { field: string; message: string }[]
  },
  ...api,
}))

const edgeDevice = {
  device_id: '76f1f10d-df24-4ffc-a5bc-6ff273dc8e2b',
  name: 'PClab1',
  device_type: 'edge_pc',
  deployment_profile: 'AI_EDGE',
  laboratory_id: 'lab-1',
  laboratory_code: 'LAB-1',
  laboratory_name: 'Laboratorium 1',
  is_active: true,
  app_version: '0.1.0',
  model_version: 'opencv-zoo-sface-2021dec',
  camera_status: 'online',
  last_seen_at: '2026-11-20T12:00:00Z',
  heartbeat_timeout_seconds: 60,
  latency_summary: null,
  health_status: 'online',
  config_applied_revision: 2,
  config_apply_status: 'applied',
  config_error_code: null,
}

const edgeRuntimeConfiguration = {
  device_id: edgeDevice.device_id,
  deployment_profile: 'AI_EDGE',
  camera_enabled: true,
  revision: 2,
  settings: {
    min_face_pixels: 80,
    min_laplacian_variance: 45,
    min_brightness: 25,
    max_brightness: 235,
    min_top1_similarity: null,
    min_top1_top2_margin: null,
    yunet_score_threshold: 0.9,
    yunet_nms_threshold: 0.3,
    minimum_agreeing_frames: 3,
    sample_every_n_frames: 5,
    best_frame_count: 5,
    max_history_frames: 10,
    calibration_reference: null,
  },
  applied_revision: 2,
  apply_status: 'applied',
  error_code: null,
  updated_at: '2026-11-20T12:00:00Z',
}

function mountAiSetup() {
  return mount(AiSetupView, {
    global: {
      stubs: {
        RouterLink: {
          props: ['to'],
          template: '<a :href="to"><slot /></a>',
        },
      },
    },
  })
}

describe('AI_EDGE recognition setup', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.getAiReadiness.mockResolvedValue({
      deployment_profile: 'AI_EDGE',
      enrollment_models_ready: true,
      enrollment_model_version: 'opencv-zoo-sface-2021dec',
      enrollment_quality_revision: 2,
      central_ai_status: 'disabled',
      central_ai_models_ready: null,
      central_ai_model_version: null,
      central_ai_thresholds_configured: null,
      central_ai_recognition_ready: null,
      central_ai_config_desired_revision: null,
      central_ai_config_applied_revision: null,
      central_ai_config_sync_status: null,
    })
    api.listDevices.mockResolvedValue({
      items: [edgeDevice],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    api.getEnrollmentQualityConfiguration.mockResolvedValue({
      revision: 2,
      settings: {
        min_face_pixels: 80,
        min_sharpness: 45,
        min_brightness: 25,
        max_brightness: 235,
      },
    })
    api.getDeviceRuntimeConfiguration.mockReset().mockResolvedValue(edgeRuntimeConfiguration)
    api.saveEnrollmentQualityConfiguration.mockReset().mockResolvedValue({
      revision: 3,
      settings: { min_face_pixels: 82, min_sharpness: 45, min_brightness: 25, max_brightness: 235 },
    })
    api.saveEdgeDeviceConfiguration.mockResolvedValue({
      ...edgeRuntimeConfiguration,
      revision: 3,
      applied_revision: 2,
      apply_status: 'pending',
    })
  })

  it('explains each field and fills a clearly marked local test preset', async () => {
    const wrapper = mountAiSetup()
    await flushPromises()
    await wrapper.get('[data-testid="edit-edge-recognition"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('Konfigurasi pengenalan AI_EDGE')
    expect(wrapper.text()).toContain('preset uji bukan hasil kalibrasi')
    expect(wrapper.get('#edge-top1-hint').text()).toContain('Nilai awal uji: 0,65')
    expect(wrapper.get('#edge-sample-every-hint').text()).toContain('bukan FPS kamera')

    await wrapper.get('[data-testid="edge-default-preset"]').trigger('click')

    expect((wrapper.get('#edge-top1-threshold').element as HTMLInputElement).value).toBe('0.65')
    expect((wrapper.get('#edge-margin-threshold').element as HTMLInputElement).value).toBe('0.2')
    expect(
      (wrapper.get('#edge-calibration-reference').element as HTMLInputElement).value,
    ).toContain('DEFAULT-AMAN-SEMENTARA')
    expect(wrapper.text()).toContain('Preset sementara aktif')
    expect(wrapper.text()).toContain('kalibrasi lokal wajib sebelum penggunaan operasional')
    wrapper.unmount()
  })

  it('publishes the test preset only after the admin submits it', async () => {
    const wrapper = mountAiSetup()
    await flushPromises()
    await wrapper.get('[data-testid="edit-edge-recognition"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="edge-default-preset"]').trigger('click')

    expect(api.saveEdgeDeviceConfiguration).not.toHaveBeenCalled()
    await wrapper.get('#edge-recognition-form').trigger('submit')
    await flushPromises()

    expect(api.saveEdgeDeviceConfiguration).toHaveBeenCalledWith(
      edgeDevice.device_id,
      expect.objectContaining({
        min_top1_similarity: 0.65,
        min_top1_top2_margin: 0.2,
        yunet_score_threshold: 0.9,
        yunet_nms_threshold: 0.3,
        minimum_agreeing_frames: 3,
        sample_every_n_frames: 5,
        best_frame_count: 5,
        max_history_frames: 10,
      }),
    )
    wrapper.unmount()
  })
  it('waits for the selected camera config and ignores late results from another PC', async () => {
    const slowDevice = { ...edgeDevice, device_id: 'pc-slow', name: 'PC Lambat' }
    const currentDevice = { ...edgeDevice, device_id: 'pc-current', name: 'PC Tujuan' }
    const currentConfig = {
      ...edgeRuntimeConfiguration,
      device_id: currentDevice.device_id,
      revision: 8,
      settings: { ...edgeRuntimeConfiguration.settings, sample_every_n_frames: 8 },
    }
    let resolveSlow!: (config: typeof edgeRuntimeConfiguration) => void
    let resolveCurrent!: (config: typeof currentConfig) => void
    api.listDevices.mockResolvedValue({
      items: [edgeDevice, slowDevice, currentDevice],
      pagination: { total: 3, limit: 100, offset: 0 },
    })
    api.getDeviceRuntimeConfiguration
      .mockResolvedValueOnce(edgeRuntimeConfiguration)
      .mockImplementationOnce(() => new Promise((resolve) => (resolveSlow = resolve)))
      .mockImplementationOnce(() => new Promise((resolve) => (resolveCurrent = resolve)))
    api.saveEdgeDeviceConfiguration.mockResolvedValueOnce(currentConfig)
    const wrapper = mountAiSetup()
    await flushPromises()
    try {
      const picker = wrapper.get('select[aria-label="Pilih perangkat AI_EDGE"]')
      const edit = wrapper.get('[data-testid="edit-edge-recognition"]')
      await picker.setValue(slowDevice.device_id)
      expect(edit.attributes('disabled')).toBeDefined()
      await picker.setValue(currentDevice.device_id)
      expect(edit.attributes('disabled')).toBeDefined()
      expect(wrapper.find('[aria-label="Pratinjau konfigurasi AI_EDGE"]').exists()).toBe(false)
      resolveCurrent(currentConfig)
      await flushPromises()
      expect(edit.attributes('disabled')).toBeUndefined()
      resolveSlow({ ...edgeRuntimeConfiguration, device_id: slowDevice.device_id, revision: 17 })
      await flushPromises()
      expect(wrapper.text()).toContain('Revisi 8')
      expect(wrapper.text()).not.toContain('Revisi 17')

      await edit.trigger('click')
      await wrapper.get('#edge-recognition-form').trigger('submit')
      await flushPromises()
      expect(api.saveEdgeDeviceConfiguration).toHaveBeenCalledOnce()
      expect(api.saveEdgeDeviceConfiguration).toHaveBeenCalledWith(
        currentDevice.device_id,
        expect.objectContaining({ sample_every_n_frames: 8 }),
      )
    } finally {
      wrapper.unmount()
    }
  })

  it('does not save defaults for an unreadable PC and supports an explicit Core-only save', async () => {
    const unavailable = { ...edgeDevice, device_id: 'pc-unavailable', name: 'PC Belum Terbaca' }
    api.listDevices.mockResolvedValue({
      items: [edgeDevice, unavailable],
      pagination: { total: 2, limit: 100, offset: 0 },
    })
    api.getDeviceRuntimeConfiguration
      .mockResolvedValueOnce(edgeRuntimeConfiguration)
      .mockRejectedValueOnce(new Error('PC configuration load failed'))
    const wrapper = mountAiSetup()
    await flushPromises()
    try {
      const picker = wrapper.get('select[aria-label="Pilih perangkat AI_EDGE"]')
      await picker.setValue(unavailable.device_id)
      await flushPromises()
      expect(
        wrapper.get('[data-testid="edit-edge-recognition"]').attributes('disabled'),
      ).toBeDefined()

      await wrapper.get('[data-testid="edit-capture-quality"]').trigger('click')
      await wrapper.get('#capture-quality-form').trigger('submit')
      await flushPromises()
      expect(api.saveEnrollmentQualityConfiguration).not.toHaveBeenCalled()
      expect(api.saveEdgeDeviceConfiguration).not.toHaveBeenCalled()
      await wrapper
        .findAll('button')
        .find((button) => button.text() === 'Batal')
        ?.trigger('click')

      await picker.setValue('')
      await wrapper.get('[data-testid="edit-capture-quality"]').trigger('click')
      await wrapper.get('#capture-quality-form').trigger('submit')
      await flushPromises()
      expect(api.saveEnrollmentQualityConfiguration).toHaveBeenCalledOnce()
      expect(api.saveEdgeDeviceConfiguration).not.toHaveBeenCalled()
      expect(wrapper.text()).toContain('Tidak ada PC AI_EDGE dipilih')
    } finally {
      wrapper.unmount()
    }
  })

  it('does not publish a canceled recognition draft when saving camera quality', async () => {
    const wrapper = mountAiSetup()
    await flushPromises()
    try {
      await wrapper.get('[data-testid="edit-edge-recognition"]').trigger('click')
      await wrapper.get('[data-testid="edge-default-preset"]').trigger('click')
      await wrapper
        .findAll('button')
        .find((button) => button.text() === 'Batal')
        ?.trigger('click')
      await wrapper.get('[data-testid="edit-capture-quality"]').trigger('click')
      await wrapper.get('#capture-quality-form input[type="number"]').setValue('82')
      await wrapper.get('#capture-quality-form').trigger('submit')
      await flushPromises()

      expect(api.saveEnrollmentQualityConfiguration).toHaveBeenCalledOnce()
      expect(api.saveEdgeDeviceConfiguration).toHaveBeenCalledWith(
        edgeDevice.device_id,
        expect.objectContaining({
          min_face_pixels: 82,
          min_top1_similarity: null,
          min_top1_top2_margin: null,
          calibration_reference: null,
        }),
      )
      expect(wrapper.text()).not.toContain('Mode uji')
    } finally {
      wrapper.unmount()
    }
  })

  it('keeps all five samples available for web blink verification', async () => {
    api.getAiReadiness.mockResolvedValue({ deployment_profile: 'AI_WEB_CENTRAL' })
    api.getCentralRecognitionConfiguration.mockResolvedValue({
      revision: 1,
      settings: edgeRuntimeConfiguration.settings,
    })
    const wrapper = mountAiSetup()
    try {
      await flushPromises()
      await wrapper
        .findAll('button')
        .find((b) => b.text() === 'Pengenalan global')!
        .trigger('click')
      expect(wrapper.text()).toContain('Kelima gambar diperiksa')
      expect(wrapper.text()).not.toContain('Sampling setiap N frame')
      await wrapper.get('.ai-setup-view__central-form').trigger('submit')
      await flushPromises()
      expect(api.saveCentralRecognitionConfiguration).toHaveBeenCalledWith(
        expect.objectContaining({ sample_every_n_frames: 1 }),
      )
    } finally {
      wrapper.unmount()
    }
  })

  it('does not present an unreported camera as disconnected from the server', async () => {
    api.getAiReadiness.mockResolvedValue({
      deployment_profile: 'AI_CENTRAL',
      central_ai_status: 'unreachable',
    })
    api.getCentralRecognitionConfiguration.mockResolvedValue({
      revision: 0,
      settings: edgeRuntimeConfiguration.settings,
    })
    const gateway = {
      ...edgeDevice,
      deployment_profile: 'STB_GATEWAY',
      camera_status: 'unknown',
      health_status: 'offline',
    }
    api.listDevices.mockResolvedValue({
      items: [gateway],
      pagination: { total: 1, limit: 100, offset: 0 },
    })
    const wrapper = mountAiSetup()
    await flushPromises()
    expect(wrapper.get('[data-label="Kamera"]').text()).toBe('Belum dilaporkan')
    expect(wrapper.get('[data-label="Koneksi"]').text()).toBe('Offline')
    wrapper.unmount()
  })
})
