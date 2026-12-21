<script setup lang="ts">
import { getCaptureCapabilities } from '../api/browserCapture'
import { shouldPausePolling } from '../utils/visibility'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { UiButton, UiInput, UiModal, UiPageHeader, UiSelect } from '../components/ui'
import {
  ApiError,
  getAiReadiness,
  getCentralRecognitionConfiguration,
  getDeviceRuntimeConfiguration,
  getEnrollmentQualityConfiguration,
  listDevices,
  saveCentralRecognitionConfiguration,
  saveEdgeDeviceConfiguration,
  saveEnrollmentQualityConfiguration,
  saveGatewayDeviceConfiguration,
  type AiReadiness,
  type Device,
  type DeviceRuntimeConfiguration,
  type EnrollmentQualityConfiguration,
  type RecognitionConfiguration,
  type StbGatewayConfiguration,
} from '../api/client'
import {
  factorySafeThresholds,
  formatThresholdText,
  isFactoryDefaultReference,
  numeric,
  parseThresholdText,
  recognitionDefaults,
  recognitionFrom,
  sanitizeRecognitionForm,
  type UnknownSettings,
} from '../utils/recognitionConfig'
import { centralSyncStatusLabel } from '../utils/configStatus'
import { deviceHealthLabel } from '../utils/attendanceStatus'
import { createRefreshEpoch } from '../utils/refresh'

type SettingsTab = 'enrollment' | 'devices' | 'central'
const readiness = ref<AiReadiness | null>(null)
const webCaptureEnabled = ref<boolean | null>(null)
const readinessStale = ref(false)
const devices = ref<Device[]>([])
const selectedDeviceId = ref('')
const deviceConfiguration = ref<DeviceRuntimeConfiguration | null>(null)
const isLoading = ref(false)
const isLoadingDeviceConfiguration = ref(false)
const isSaving = ref(false)
const errorMessage = ref<string | null>(null)
const successMessage = ref<string | null>(null)
const activeTab = ref<SettingsTab>('enrollment')
const activeConfigModal = ref<'quality' | 'edge' | null>(null)
const presetMessage = ref<string | null>(null)
const settingsTabs = computed<{ id: SettingsTab; label: string }[]>(() => {
  const tabs: { id: SettingsTab; label: string }[] = [
    {
      id: 'enrollment',
      label:
        readiness.value?.deployment_profile === 'AI_EDGE'
          ? 'Kualitas capture'
          : 'Kualitas enrollment',
    },
    {
      id: 'devices',
      label:
        readiness.value?.deployment_profile === 'AI_EDGE' ? 'Pengenalan AI_EDGE' : 'STB gateway',
    },
  ]
  if (readiness.value?.deployment_profile === 'AI_WEB_CENTRAL') {
    return [
      { id: 'enrollment', label: 'Pendaftaran wajah' },
      { id: 'central', label: 'Pengenalan global' },
    ]
  }
  if (readiness.value?.deployment_profile === 'AI_CENTRAL') {
    tabs.push({ id: 'central', label: 'AI Central' })
  }
  return tabs
})
let refreshTimer: ReturnType<typeof setInterval> | undefined
let loadedEnrollmentSettings = false
let loadedCentralSettings = false

const enrollmentForm = ref<EnrollmentQualityConfiguration>({
  min_face_pixels: 80,
  min_sharpness: 45,
  min_brightness: 25,
  max_brightness: 235,
})
const savedEnrollmentQuality = ref<EnrollmentQualityConfiguration>({ ...enrollmentForm.value })
const centralForm = ref<RecognitionConfiguration>(recognitionDefaults())
const edgeForm = ref<RecognitionConfiguration>(recognitionDefaults())
const gatewayForm = ref<StbGatewayConfiguration>({
  motion_threshold: 7,
  periodic_burst_seconds: 30,
  minimum_burst_interval_seconds: 5,
  burst_frame_count: 3,
  burst_frame_interval_seconds: 0.2,
  jpeg_quality: 75,
  min_brightness: 20,
  max_brightness: 240,
  min_sharpness: 8,
})

// Teks mentah input threshold: v-model string agar ketikan tidak hilang saat
// komponen me-render ulang (:value satu arah + parse number menimpa DOM).
// Nilai angka resmi tetap di centralForm/edgeForm dan diisi saat simpan.
const centralTop1Text = ref('')
const centralMarginText = ref('')
const edgeTop1Text = ref('')
const edgeMarginText = ref('')

function syncThresholdTexts(): void {
  centralTop1Text.value = formatThresholdText(centralForm.value.min_top1_similarity)
  centralMarginText.value = formatThresholdText(centralForm.value.min_top1_top2_margin)
  edgeTop1Text.value = formatThresholdText(edgeForm.value.min_top1_similarity)
  edgeMarginText.value = formatThresholdText(edgeForm.value.min_top1_top2_margin)
}

const selectedDevice = computed(
  () => devices.value.find((device) => device.device_id === selectedDeviceId.value) ?? null,
)
const hasCurrentDeviceConfiguration = computed(
  () =>
    !isLoadingDeviceConfiguration.value &&
    selectedDevice.value !== null &&
    deviceConfiguration.value?.device_id === selectedDevice.value.device_id &&
    deviceConfiguration.value?.deployment_profile === selectedDevice.value.deployment_profile,
)
const canSaveEnrollmentQuality = computed(
  () =>
    !isLoading.value &&
    !isSaving.value &&
    (readiness.value?.deployment_profile !== 'AI_EDGE' ||
      !selectedDevice.value ||
      hasCurrentDeviceConfiguration.value),
)
const edgeThresholdsConfigured = computed(
  () => edgeTop1Text.value !== '' && edgeMarginText.value !== '',
)
const centralUsesFactoryDefaults = computed(() =>
  isFactoryDefaultReference(centralForm.value.calibration_reference),
)
const webCentral = computed(() => readiness.value?.deployment_profile === 'AI_WEB_CENTRAL')
const webChecks = computed(() => {
  const r = readiness.value
  const check = (value: boolean | null | undefined) =>
    readinessStale.value ? null : (value ?? null)
  const model = check(r?.central_ai_liveness_model_available)
  const configured = check(r?.central_ai_liveness_model_configured)
  const threshold = check(r?.central_ai_liveness_threshold_configured)
  const enabled = check(r?.central_ai_liveness_enabled)
  const required = check(r?.central_ai_liveness_required)
  const liveness =
    enabled === false || required === false
      ? false
      : enabled === true && required === true
        ? true
        : null
  return [
    {
      title: 'Model deteksi dan pengenalan',
      value: check(r?.central_ai_models_ready),
      detail: 'YuNet dan SFace: ' + (r?.central_ai_model_version ?? 'versi belum diketahui'),
    },
    {
      title: 'Ambang pengenalan',
      value: check(r?.central_ai_thresholds_configured),
      detail: centralUsesFactoryDefaults.value
        ? 'Preset uji, bukan hasil kalibrasi.'
        : 'Nilai terisi tidak membuktikan akurasi; tinjau laporan kalibrasi.',
    },
    {
      title: 'Model anti-spoofing',
      value: model,
      detail:
        configured === true
          ? 'Lokasi dan versi dikonfigurasi.'
          : configured === false
            ? 'Administrator server perlu mengatur lokasi dan versi model.'
            : 'Status model liveness belum dilaporkan.',
    },
    {
      title: 'Ambang liveness',
      value: threshold,
      detail: 'Perlu hasil kalibrasi wajah hidup dan serangan presentasi.',
    },
    {
      title: 'Pemeriksaan liveness wajib',
      value: liveness,
      detail: 'Mencegah penerimaan tanpa pemeriksaan keaslian wajah.',
    },
    {
      title: 'Worker pengenalan wajah',
      value: check(r?.central_ai_recognition_ready),
      detail: check(r?.central_ai_recognition_ready)
        ? 'Inferensi server tersedia.'
        : 'Periksa model, ambang, liveness dan sinkronisasi.',
    },
    {
      title: 'Status presensi biometrik',
      value: check(webCaptureEnabled.value),
      detail: webCaptureEnabled.value
        ? 'Presensi tersedia saat model AI siap dan sesi dibuka.'
        : 'Belum diaktifkan pada server. Kamera dapat diuji tanpa pencatatan presensi.',
    },
  ]
})
const webReady = computed(
  () =>
    !readinessStale.value &&
    readiness.value?.central_ai_recognition_ready === true &&
    webCaptureEnabled.value === true,
)

const edgeUsesFactoryDefaults = computed(() =>
  isFactoryDefaultReference(edgeForm.value.calibration_reference),
)

function applyFactoryDefaults(): void {
  const safe = factorySafeThresholds()
  centralForm.value = { ...centralForm.value, ...safe }
  edgeForm.value = { ...edgeForm.value, ...safe }
  syncThresholdTexts()
  const message =
    'Preset uji lokal terisi. Tinjau nilainya, lalu terapkan ke perangkat untuk pengujian terawasi.'
  if (activeConfigModal.value === 'edge') {
    presetMessage.value = message
    successMessage.value = null
  } else {
    successMessage.value = message
  }
}

function openConfigModal(modal: 'quality' | 'edge'): void {
  if (
    isSaving.value ||
    isLoading.value ||
    (modal === 'edge' && !hasCurrentDeviceConfiguration.value)
  )
    return
  activeConfigModal.value = modal
  errorMessage.value = null
  successMessage.value = null
  presetMessage.value = null
}

function closeConfigModal(): void {
  if (isSaving.value) return
  if (activeConfigModal.value === 'quality') {
    enrollmentForm.value = { ...savedEnrollmentQuality.value }
  } else if (activeConfigModal.value === 'edge' && deviceConfiguration.value) {
    loadEdgeForm(deviceConfiguration.value)
  }
  activeConfigModal.value = null
  presetMessage.value = null
}

async function selectDevice(deviceId: string): Promise<void> {
  if (isSaving.value || isLoading.value || activeConfigModal.value) return
  if (deviceId === selectedDeviceId.value && hasCurrentDeviceConfiguration.value) return
  selectedDeviceId.value = deviceId
  await loadDeviceConfiguration(deviceId)
}

function withEnrollmentQuality(
  settings: RecognitionConfiguration,
  quality: EnrollmentQualityConfiguration,
): RecognitionConfiguration {
  return {
    ...settings,
    min_face_pixels: quality.min_face_pixels,
    min_laplacian_variance: quality.min_sharpness,
    min_brightness: quality.min_brightness,
    max_brightness: quality.max_brightness,
  }
}

function loadEdgeForm(configuration: DeviceRuntimeConfiguration): void {
  edgeForm.value = withEnrollmentQuality(
    recognitionFrom(configuration.settings as UnknownSettings),
    savedEnrollmentQuality.value,
  )
  syncThresholdTexts()
}

function updateSavedDevice(saved: DeviceRuntimeConfiguration): void {
  deviceConfiguration.value = saved
  const index = devices.value.findIndex((item) => item.device_id === saved.device_id)
  if (index >= 0) {
    devices.value[index] = {
      ...devices.value[index],
      config_applied_revision: saved.applied_revision,
      config_apply_status: saved.apply_status,
      config_error_code: saved.error_code ?? null,
    }
  }
}

function gatewayFrom(settings: UnknownSettings): StbGatewayConfiguration {
  return {
    motion_threshold: numeric(settings, 'motion_threshold', 7),
    periodic_burst_seconds: numeric(settings, 'periodic_burst_seconds', 30),
    minimum_burst_interval_seconds: numeric(settings, 'minimum_burst_interval_seconds', 5),
    burst_frame_count: numeric(settings, 'burst_frame_count', 3),
    burst_frame_interval_seconds: numeric(settings, 'burst_frame_interval_seconds', 0.2),
    jpeg_quality: numeric(settings, 'jpeg_quality', 75),
    min_brightness: numeric(settings, 'min_brightness', 20),
    max_brightness: numeric(settings, 'max_brightness', 240),
    min_sharpness: numeric(settings, 'min_sharpness', 8),
  }
}

const readinessEpoch = createRefreshEpoch()
const deviceConfigurationEpoch = createRefreshEpoch()

async function refreshReadiness(forceSettings = false): Promise<void> {
  const epoch = readinessEpoch.next()
  isLoading.value = true
  errorMessage.value = null
  try {
    const nextReadiness = await getAiReadiness()
    const expectedDeviceProfile =
      nextReadiness.deployment_profile === 'AI_EDGE'
        ? 'AI_EDGE'
        : nextReadiness.deployment_profile === 'AI_WEB_CENTRAL'
          ? 'WEB_CAPTURE'
          : 'STB_GATEWAY'
    const [nextDevices, enrollment, central, capture] = await Promise.all([
      nextReadiness.deployment_profile === 'AI_WEB_CENTRAL'
        ? null
        : listDevices({
            limit: 100,
            offset: 0,
            deployment_profile: expectedDeviceProfile,
            is_active: true,
          }),
      !loadedEnrollmentSettings || forceSettings ? getEnrollmentQualityConfiguration() : null,
      nextReadiness.deployment_profile !== 'AI_EDGE' && (!loadedCentralSettings || forceSettings)
        ? getCentralRecognitionConfiguration()
        : null,
      nextReadiness.deployment_profile === 'AI_WEB_CENTRAL'
        ? getCaptureCapabilities().catch(() => null)
        : null,
    ])
    if (!readinessEpoch.isCurrent(epoch)) return
    readiness.value = nextReadiness
    readinessStale.value = false
    webCaptureEnabled.value =
      nextReadiness.deployment_profile === 'AI_WEB_CENTRAL'
        ? (nextReadiness.web_capture_approved ??
          (capture?.deployment_profile === 'AI_WEB_CENTRAL' ? capture.enabled : null))
        : null
    devices.value =
      nextDevices?.items.filter(
        (device) => device.is_active && device.deployment_profile === expectedDeviceProfile,
      ) ?? []
    if (!settingsTabs.value.some((tab) => tab.id === activeTab.value)) {
      activeTab.value = settingsTabs.value[0]?.id ?? 'enrollment'
    }
    if (enrollment) {
      const enrollmentSettings = enrollment.settings as UnknownSettings
      enrollmentForm.value = {
        min_face_pixels: numeric(enrollmentSettings, 'min_face_pixels', 80),
        min_sharpness: numeric(enrollmentSettings, 'min_sharpness', 45),
        min_brightness: numeric(enrollmentSettings, 'min_brightness', 25),
        max_brightness: numeric(enrollmentSettings, 'max_brightness', 235),
      }
      savedEnrollmentQuality.value = { ...enrollmentForm.value }
      loadedEnrollmentSettings = true
    }
    if (central) {
      centralForm.value = recognitionFrom(central.settings as UnknownSettings)
      loadedCentralSettings = true
      syncThresholdTexts()
    }
    if (!devices.value.some((item) => item.device_id === selectedDeviceId.value)) {
      selectedDeviceId.value = devices.value[0]?.device_id ?? ''
      deviceConfiguration.value = null
    }
    if (selectedDeviceId.value && (forceSettings || !hasCurrentDeviceConfiguration.value)) {
      await loadDeviceConfiguration(selectedDeviceId.value)
    } else if (selectedDevice.value && deviceConfiguration.value) {
      deviceConfiguration.value.applied_revision = selectedDevice.value.config_applied_revision
      deviceConfiguration.value.apply_status = selectedDevice.value.config_apply_status
      deviceConfiguration.value.error_code = selectedDevice.value.config_error_code
    } else if (!selectedDeviceId.value) {
      await loadDeviceConfiguration('')
    }
  } catch (error) {
    if (readinessEpoch.isCurrent(epoch)) {
      readinessStale.value = true
      webCaptureEnabled.value = null
      errorMessage.value =
        error instanceof ApiError
          ? error.message
          : 'Status dan konfigurasi AI tidak dapat dimuat. Coba muat ulang.'
    }
  } finally {
    if (readinessEpoch.isCurrent(epoch)) isLoading.value = false
  }
}

async function loadDeviceConfiguration(deviceId: string): Promise<void> {
  const epoch = deviceConfigurationEpoch.next()
  const device = selectedDevice.value
  deviceConfiguration.value = null
  if (!device || device.device_id !== deviceId) {
    isLoadingDeviceConfiguration.value = false
    return
  }
  const isCurrent = () =>
    deviceConfigurationEpoch.isCurrent(epoch) && selectedDeviceId.value === deviceId
  isLoadingDeviceConfiguration.value = true
  errorMessage.value = null
  try {
    const result = await getDeviceRuntimeConfiguration(deviceId)
    if (!isCurrent()) return
    if (result.device_id !== deviceId || result.deployment_profile !== device.deployment_profile)
      throw new Error('Device configuration did not match the current selection')
    deviceConfiguration.value = result
    if (result.deployment_profile === 'AI_EDGE') {
      loadEdgeForm(result)
    } else {
      gatewayForm.value = gatewayFrom(result.settings as UnknownSettings)
    }
  } catch (error) {
    if (!isCurrent()) return
    errorMessage.value =
      error instanceof ApiError
        ? error.message
        : 'Konfigurasi perangkat tidak dapat dimuat. Pilih ulang perangkat atau muat ulang.'
  } finally {
    if (isCurrent()) isLoadingDeviceConfiguration.value = false
  }
}

async function saveEnrollment(): Promise<void> {
  if (!canSaveEnrollmentQuality.value) return
  const quality = { ...enrollmentForm.value }
  const isEdge = readiness.value?.deployment_profile === 'AI_EDGE'
  const device = isEdge ? selectedDevice.value : null
  const baseline = device ? deviceConfiguration.value : null
  const message = device
    ? `Kualitas capture tersimpan. Konfigurasi ${device.name} akan diterapkan saat tersambung.`
    : isEdge
      ? 'Kualitas capture tersimpan di Core API. Tidak ada PC AI_EDGE dipilih untuk sinkronisasi.'
      : 'Kualitas capture tersimpan di Core API.'
  await saveSettings(async () => {
    const saved = await saveEnrollmentQualityConfiguration(quality)
    savedEnrollmentQuality.value = { ...quality }
    enrollmentForm.value = { ...quality }
    if (readiness.value) readiness.value.enrollment_quality_revision = saved.revision
    if (device && baseline) {
      // Quality publication must not include unsaved recognition edits.
      const settings = withEnrollmentQuality(
        recognitionFrom(baseline.settings as UnknownSettings),
        quality,
      )
      try {
        const deviceSaved = await saveEdgeDeviceConfiguration(device.device_id, settings)
        updateSavedDevice(deviceSaved)
        loadEdgeForm(deviceSaved)
      } catch (error) {
        const detail = error instanceof Error ? ` ${error.message}` : ''
        throw new Error(
          `Kualitas enrollment tersimpan, tetapi pengaturan AI_EDGE belum tersinkron.${detail}`,
          { cause: error },
        )
      }
    }
  }, message)
  if (successMessage.value) closeConfigModal()
}

async function saveCentral(): Promise<void> {
  if (webCentral.value) centralForm.value.sample_every_n_frames = 1
  centralForm.value.min_top1_similarity = parseThresholdText(centralTop1Text.value)
  centralForm.value.min_top1_top2_margin = parseThresholdText(centralMarginText.value)
  const invalid = sanitizeRecognitionForm(centralForm.value)
  if (invalid) {
    errorMessage.value = invalid
    return
  }
  await saveSettings(async () => {
    await saveCentralRecognitionConfiguration(centralForm.value)
    await refreshReadiness()
  }, 'Pengaturan AI Central diterbitkan. Service akan mengambilnya otomatis.')
}

async function saveDevice(): Promise<void> {
  const device = selectedDevice.value
  if (!device || !hasCurrentDeviceConfiguration.value || isSaving.value || isLoading.value) return
  const edgeSettings = withEnrollmentQuality(
    {
      ...edgeForm.value,
      min_top1_similarity: parseThresholdText(edgeTop1Text.value),
      min_top1_top2_margin: parseThresholdText(edgeMarginText.value),
    },
    savedEnrollmentQuality.value,
  )
  const gatewaySettings = { ...gatewayForm.value }
  if (device.deployment_profile === 'AI_EDGE') {
    const invalid = sanitizeRecognitionForm(edgeSettings)
    if (invalid) {
      errorMessage.value = invalid
      return
    }
  }
  await saveSettings(async () => {
    const saved =
      device.deployment_profile === 'AI_EDGE'
        ? await saveEdgeDeviceConfiguration(device.device_id, edgeSettings)
        : await saveGatewayDeviceConfiguration(device.device_id, gatewaySettings)
    updateSavedDevice(saved)
  }, 'Konfigurasi perangkat diterbitkan. Perangkat menerapkannya saat tersambung.')
  if (successMessage.value) closeConfigModal()
}

async function saveSettings(action: () => Promise<void>, message: string): Promise<void> {
  if (isSaving.value || isLoading.value) return
  isSaving.value = true
  errorMessage.value = null
  successMessage.value = null
  try {
    await action()
    successMessage.value = message
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : 'Pengaturan tidak dapat disimpan.'
  } finally {
    isSaving.value = false
  }
}

function statusLabel(status: boolean | null): string {
  if (status === null) return 'Belum diketahui'
  return status ? 'Siap' : 'Belum siap'
}

function serviceLabel(status: AiReadiness['central_ai_status']): string {
  switch (status) {
    case 'disabled':
      return 'Tidak digunakan pada profil ini'
    case 'ready':
      return 'Siap'
    case 'degraded':
      return 'Berjalan, konfigurasi belum lengkap'
    case 'unreachable':
      return 'Tidak terjangkau'
  }
}

function cameraStatusLabel(status: Device['camera_status']): string {
  return {
    unknown: 'Belum dilaporkan',
    online: 'Aktif',
    offline: 'Tidak aktif',
    error: 'Gangguan kamera',
    disabled: 'Dijeda',
  }[status]
}

function configStatusLabel(status: Device['config_apply_status']): string {
  switch (status) {
    case 'not_configured':
      return 'Belum diatur'
    case 'pending':
      return 'Menunggu perangkat menerapkan pengaturan'
    case 'applied':
      return 'Sudah diterapkan'
    case 'error':
      return 'Gagal diterapkan'
  }
}

onMounted(() => {
  void refreshReadiness(true)
  refreshTimer = setInterval(() => {
    if (
      shouldPausePolling() ||
      isLoading.value ||
      isLoadingDeviceConfiguration.value ||
      isSaving.value ||
      activeConfigModal.value
    )
      return
    void refreshReadiness()
  }, 30_000)
})

onBeforeUnmount(() => {
  if (refreshTimer) clearInterval(refreshTimer)
  readinessEpoch.next()
  deviceConfigurationEpoch.next()
})
</script>

<template>
  <div class="st-page" aria-label="Kesiapan AI dan pengaturan kamera">
    <UiPageHeader
      eyebrow="Infrastruktur · konfigurasi AI"
      title="Konfigurasi AI"
      :description="
        readiness?.deployment_profile === 'AI_WEB_CENTRAL'
          ? 'Pengaturan global untuk seluruh kamera browser.'
          : 'Atur kualitas kamera dan pengenalan wajah.'
      "
    >
      <template #actions>
        <UiButton
          variant="secondary"
          type="button"
          :disabled="isLoading || isSaving || activeConfigModal !== null"
          @click="refreshReadiness(true)"
        >
          <span class="st-material-icon" aria-hidden="true">refresh</span>
          {{ isLoading ? 'Memuat…' : 'Muat ulang' }}
        </UiButton>
      </template>
    </UiPageHeader>

    <p v-if="errorMessage && !activeConfigModal" class="st-alert st-alert--error" role="alert">
      {{ errorMessage }}
    </p>
    <p
      v-if="successMessage && !activeConfigModal"
      class="ai-setup-view__success st-alert st-alert--success"
      role="status"
    >
      {{ successMessage }}
    </p>

    <template v-if="readiness">
      <section
        v-if="webCentral"
        class="master-data__panel ai-setup-view__readiness"
        data-testid="web-central-readiness"
      >
        <div class="master-data__panel-heading">
          <div>
            <p class="master-data__eyebrow">AI Web Central</p>
            <h2>Kesiapan sistem</h2>
            <p class="ai-setup-view__readiness-subtitle">
              Satu konfigurasi global untuk kamera HP, tablet, laptop dan PC.
            </p>
          </div>
          <span class="ai-setup-view__badge" :class="webReady ? 'is-ready' : 'is-pending'">
            {{
              readinessStale
                ? 'Status belum terverifikasi'
                : webReady
                  ? 'Inferensi dan capture aktif'
                  : 'Perlu konfigurasi'
            }}
          </span>
        </div>
        <p v-if="!webReady" class="ai-setup-view__readiness-summary">
          Presensi wajah otomatis belum siap. Preview kamera tetap dapat digunakan; catat kehadiran
          secara manual sampai validasi selesai.
        </p>
        <div class="ai-setup-view__readiness-grid">
          <div v-for="item in webChecks" :key="item.title" class="ai-setup-view__readiness-item">
            <span
              class="ai-setup-view__readiness-icon"
              :class="item.value === true ? 'is-ready' : 'is-pending'"
              aria-hidden="true"
            >
              {{ item.value === true ? '\u2713' : item.value === false ? '!' : '?' }}
            </span>
            <div>
              <strong>{{ item.title }}</strong>
              <small>{{ item.detail }}</small>
            </div>
            <span
              class="ai-setup-view__badge"
              :class="item.value === true ? 'is-ready' : 'is-pending'"
              >{{
                item.value === true
                  ? 'Tersedia'
                  : item.value === false
                    ? 'Belum siap'
                    : 'Belum diketahui'
              }}</span
            >
          </div>
        </div>
        <div class="ai-setup-view__readiness-footer">
          <span
            >Sinkronisasi: {{ centralSyncStatusLabel(readiness.central_ai_config_sync_status) }} |
            Revisi {{ readiness.central_ai_config_applied_revision ?? '-' }}/{{
              readiness.central_ai_config_desired_revision ?? '-'
            }}</span
          >
          <RouterLink class="st-btnlink" to="/app/camera-preview">Preview kamera</RouterLink>
        </div>
      </section>
      <div v-else-if="readiness.deployment_profile !== 'AI_EDGE'" class="ai-setup-view__grid">
        <article class="ai-setup-view__card">
          <p class="master-data__eyebrow">
            {{
              readiness.deployment_profile === 'AI_WEB_CENTRAL' ? 'AI Web Central' : 'AI Central'
            }}
          </p>
          <h2>
            {{
              readinessStale
                ? 'Status terakhir (belum terverifikasi)'
                : serviceLabel(readiness.central_ai_status)
            }}
          </h2>
          <p
            v-if="
              readiness.deployment_profile === 'AI_WEB_CENTRAL' &&
              (readinessStale ||
                webCaptureEnabled !== true ||
                readiness.central_ai_recognition_ready !== true)
            "
            class="st-alert"
            role="status"
          >
            Presensi wajah otomatis belum siap. Gunakan presensi manual sampai status AI dan izin
            capture siap.
          </p>
          <dl class="ai-setup-view__checks">
            <div>
              <dt>Versi model</dt>
              <dd>{{ readiness.central_ai_model_version ?? '-' }}</dd>
            </div>
            <div>
              <dt>File model tersedia</dt>
              <dd>{{ statusLabel(readiness.central_ai_models_ready) }}</dd>
            </div>
            <div>
              <dt>Inferensi siap</dt>
              <dd>{{ statusLabel(readiness.central_ai_recognition_ready) }}</dd>
            </div>
            <div v-if="readiness.deployment_profile === 'AI_WEB_CENTRAL'">
              <dt>Izin capture operator</dt>
              <dd>{{ statusLabel(webCaptureEnabled) }}</dd>
            </div>
            <div>
              <dt>Threshold tersedia</dt>
              <dd>{{ statusLabel(readiness.central_ai_thresholds_configured) }}</dd>
            </div>
            <div>
              <dt>Konfigurasi diterapkan</dt>
              <dd>
                {{ readiness.central_ai_config_applied_revision ?? 'Belum diketahui' }} /
                {{ readiness.central_ai_config_desired_revision ?? '-' }}
              </dd>
            </div>
            <div>
              <dt>Status sinkron</dt>
              <dd>
                {{ centralSyncStatusLabel(readiness.central_ai_config_sync_status) }}
                <code v-if="readiness.central_ai_config_sync_error_code">{{
                  readiness.central_ai_config_sync_error_code
                }}</code>
              </dd>
            </div>
          </dl>
        </article>
      </div>

      <template v-if="readiness.deployment_profile === 'AI_EDGE'">
        <div class="ai-setup-view__edge-cards">
          <article class="master-data__panel ai-setup-view__edge-card">
            <div class="master-data__panel-heading">
              <div>
                <p class="master-data__eyebrow">
                  Core API · revisi {{ readiness.enrollment_quality_revision }}
                </p>
                <h2>Kualitas kamera</h2>
              </div>
            </div>
            <p class="ai-setup-view__card-copy">
              Dipakai bersama saat pendaftaran wajah dan presensi AI_EDGE.
            </p>
            <dl class="ai-setup-view__checks">
              <div>
                <dt>Ukuran wajah minimum</dt>
                <dd>{{ enrollmentForm.min_face_pixels }} px</dd>
              </div>
              <div>
                <dt>Ketajaman minimum</dt>
                <dd>{{ enrollmentForm.min_sharpness }}</dd>
              </div>
              <div>
                <dt>Rentang pencahayaan</dt>
                <dd>{{ enrollmentForm.min_brightness }}–{{ enrollmentForm.max_brightness }}</dd>
              </div>
            </dl>
            <div class="ai-setup-view__edge-card-actions">
              <UiButton
                variant="outlined"
                type="button"
                data-testid="edit-capture-quality"
                :disabled="isLoading || isSaving"
                @click="openConfigModal('quality')"
              >
                <span class="st-material-icon" aria-hidden="true">edit</span> Atur kualitas kamera
              </UiButton>
            </div>
          </article>

          <article class="master-data__panel ai-setup-view__edge-card">
            <div class="master-data__panel-heading">
              <div>
                <p class="master-data__eyebrow">Konfigurasi jarak jauh</p>
                <h2>Pengenalan AI_EDGE</h2>
              </div>
            </div>
            <label class="ai-setup-view__device-picker">
              PC kamera
              <UiSelect
                :model-value="selectedDeviceId"
                aria-label="Pilih perangkat AI_EDGE"
                :disabled="isLoading || isSaving || activeConfigModal !== null"
                @update:model-value="selectDevice"
              >
                <option value="">Pilih perangkat aktif</option>
                <option v-for="device in devices" :key="device.device_id" :value="device.device_id">
                  {{ device.name }}
                </option>
              </UiSelect>
            </label>

            <template
              v-if="
                selectedDevice?.deployment_profile === 'AI_EDGE' && hasCurrentDeviceConfiguration
              "
            >
              <aside class="ai-setup-view__preview" aria-label="Pratinjau konfigurasi AI_EDGE">
                <div class="ai-setup-view__preview-heading">
                  <h3>Ringkasan konfigurasi</h3>
                  <span
                    class="ai-setup-view__state"
                    :class="edgeThresholdsConfigured ? 'is-ready' : 'is-pending'"
                  >
                    {{
                      edgeUsesFactoryDefaults
                        ? 'Mode uji'
                        : edgeThresholdsConfigured
                          ? 'Ambang diatur'
                          : 'Belum diatur'
                    }}
                  </span>
                </div>
                <dl>
                  <div>
                    <dt>Identitas siswa</dt>
                    <dd>
                      {{
                        edgeThresholdsConfigured ? 'Ambang pengenalan diisi' : 'Menunggu pengaturan'
                      }}
                    </dd>
                  </div>
                  <div>
                    <dt>Sampling</dt>
                    <dd>
                      {{ edgeForm.minimum_agreeing_frames }} frame konsisten · periksa tiap
                      {{ edgeForm.sample_every_n_frames }} frame · gunakan
                      {{ edgeForm.best_frame_count }} terbaik
                    </dd>
                  </div>
                </dl>
                <p v-if="edgeUsesFactoryDefaults" role="status">
                  Preset hanya untuk uji terawasi. Pastikan ada sesi aktif dan roster siswa untuk
                  menguji identitas.
                </p>
                <p v-else-if="!edgeThresholdsConfigured" role="status">
                  Identifikasi belum aktif. Isi threshold dan referensi kalibrasi untuk mengujinya.
                </p>
              </aside>
              <div v-if="deviceConfiguration" class="ai-setup-view__apply-state" role="status">
                <strong>{{ configStatusLabel(deviceConfiguration.apply_status) }}</strong>
                <span>
                  Revisi {{ deviceConfiguration.revision }} · diterapkan
                  {{ deviceConfiguration.applied_revision }}
                </span>
              </div>
            </template>
            <p v-else class="master-data__empty">
              {{
                selectedDevice
                  ? isLoadingDeviceConfiguration
                    ? 'Memuat konfigurasi PC terpilih…'
                    : 'Konfigurasi PC terpilih belum dapat dibaca. Muat ulang sebelum menerbitkan perubahan.'
                  : devices.length
                    ? 'Pilih PC kamera untuk melihat ringkasan konfigurasinya.'
                    : 'Belum ada PC AI_EDGE aktif.'
              }}
            </p>

            <div class="ai-setup-view__edge-card-actions">
              <UiButton
                variant="outlined"
                type="button"
                :disabled="!hasCurrentDeviceConfiguration || isLoading || isSaving"
                data-testid="edit-edge-recognition"
                @click="openConfigModal('edge')"
              >
                <span class="st-material-icon" aria-hidden="true">edit</span> Atur pengenalan
              </UiButton>
            </div>
          </article>
        </div>

        <UiModal
          v-if="activeConfigModal === 'quality'"
          title="Konfigurasi kualitas kamera"
          wide
          @close="closeConfigModal"
        >
          <p class="ai-setup-view__note">
            Nilai ini berlaku untuk pendaftaran wajah.
            {{
              selectedDevice
                ? `Konfigurasi juga akan dikirim ke ${selectedDevice.name}.`
                : 'Tidak ada PC AI_EDGE dipilih untuk sinkronisasi.'
            }}
            Sesuaikan berdasarkan hasil pengukuran kamera, bukan untuk menggantikan fokus atau
            pencahayaan yang buruk.
          </p>
          <p v-if="selectedDevice && !hasCurrentDeviceConfiguration" class="st-alert" role="status">
            Konfigurasi PC terpilih belum terbaca. Tutup dialog dan muat ulang, atau kosongkan
            pilihan PC untuk menyimpan pengaturan Core API saja.
          </p>
          <p v-if="errorMessage" class="st-alert st-alert--error" role="alert">
            {{ errorMessage }}
          </p>
          <p v-if="successMessage" class="ai-setup-view__success" role="status">
            {{ successMessage }}
          </p>
          <form
            id="capture-quality-form"
            class="master-data__form ai-setup-view__form"
            @submit.prevent="saveEnrollment"
          >
            <label>
              Ukuran wajah minimum (piksel)
              <UiInput
                v-model.number="enrollmentForm.min_face_pixels"
                type="number"
                min="16"
                max="2048"
                required
              />
            </label>
            <label>
              Ketajaman minimum
              <UiInput
                v-model.number="enrollmentForm.min_sharpness"
                type="number"
                min="0"
                max="100000"
                step="any"
                required
              />
            </label>
            <label>
              Kecerahan minimum
              <UiInput
                v-model.number="enrollmentForm.min_brightness"
                type="number"
                min="0"
                max="254"
                step="any"
                required
              />
            </label>
            <label>
              Kecerahan maksimum
              <UiInput
                v-model.number="enrollmentForm.max_brightness"
                type="number"
                min="1"
                max="255"
                step="any"
                required
              />
            </label>
          </form>
          <template #footer>
            <UiButton variant="secondary" :disabled="isSaving" @click="closeConfigModal">
              Batal
            </UiButton>
            <UiButton
              variant="primary"
              type="submit"
              form="capture-quality-form"
              :disabled="!canSaveEnrollmentQuality"
            >
              {{ isSaving ? 'Menyimpan…' : 'Simpan kualitas' }}
            </UiButton>
          </template>
        </UiModal>

        <UiModal
          v-if="activeConfigModal === 'edge' && selectedDevice?.deployment_profile === 'AI_EDGE'"
          title="Konfigurasi pengenalan AI_EDGE"
          wide
          @close="closeConfigModal"
        >
          <p class="ai-setup-view__note">
            {{ selectedDevice.name }} · preset uji bukan hasil kalibrasi. Kamera, resolusi, dan FPS
            tetap diatur di PC kamera.
          </p>
          <p v-if="errorMessage" class="st-alert st-alert--error" role="alert">
            {{ errorMessage }}
          </p>
          <p v-if="presetMessage" class="ai-setup-view__success" role="status">
            {{ presetMessage }}
          </p>
          <form
            id="edge-recognition-form"
            class="master-data__form ai-setup-view__form"
            @submit.prevent="saveDevice"
          >
            <label class="ai-setup-view__field">
              Top-1 similarity
              <UiInput
                id="edge-top1-threshold"
                v-model="edgeTop1Text"
                aria-describedby="edge-top1-hint"
                type="number"
                min="-1"
                max="1"
                step="any"
                :required="edgeMarginText !== ''"
              />
              <small id="edge-top1-hint" class="ai-setup-view__field-hint">
                Skor kandidat terbaik; makin tinggi makin ketat. Nilai awal uji: 0,65.
              </small>
            </label>
            <label class="ai-setup-view__field">
              Margin Top-1 − Top-2
              <UiInput
                id="edge-margin-threshold"
                v-model="edgeMarginText"
                aria-describedby="edge-margin-hint"
                type="number"
                min="0"
                max="2"
                step="any"
                :required="edgeTop1Text !== ''"
              />
              <small id="edge-margin-hint" class="ai-setup-view__field-hint">
                Jarak kandidat pertama dan kedua; nilai awal uji: 0,20.
              </small>
            </label>
            <label class="ai-setup-view__field">
              YuNet score threshold
              <UiInput
                id="edge-yunet-score"
                v-model.number="edgeForm.yunet_score_threshold"
                aria-describedby="edge-yunet-score-hint"
                type="number"
                min="0"
                max="1"
                step="any"
                required
              />
              <small id="edge-yunet-score-hint" class="ai-setup-view__field-hint">
                Ambang deteksi wajah, bukan identitas. Nilai awal: 0,90.
              </small>
            </label>
            <label class="ai-setup-view__field">
              YuNet NMS threshold
              <UiInput
                id="edge-yunet-nms"
                v-model.number="edgeForm.yunet_nms_threshold"
                aria-describedby="edge-yunet-nms-hint"
                type="number"
                min="0"
                max="1"
                step="any"
                required
              />
              <small id="edge-yunet-nms-hint" class="ai-setup-view__field-hint">
                Penekanan kotak deteksi yang bertumpuk; nilai awal: 0,30.
              </small>
            </label>
            <label class="ai-setup-view__field">
              Frame yang harus sepakat
              <UiInput
                id="edge-agreeing-frames"
                v-model.number="edgeForm.minimum_agreeing_frames"
                aria-describedby="edge-agreeing-frames-hint"
                type="number"
                min="1"
                max="10"
                required
              />
              <small id="edge-agreeing-frames-hint" class="ai-setup-view__field-hint">
                Jumlah hasil identitas konsisten; nilai awal: 3.
              </small>
            </label>
            <label class="ai-setup-view__field">
              Sampling setiap N frame
              <UiInput
                id="edge-sample-every"
                v-model.number="edgeForm.sample_every_n_frames"
                aria-describedby="edge-sample-every-hint"
                type="number"
                min="1"
                max="60"
                required
              />
              <small id="edge-sample-every-hint" class="ai-setup-view__field-hint">
                Frekuensi pemeriksaan AI; bukan FPS kamera. Nilai awal: 5.
              </small>
            </label>
            <label class="ai-setup-view__field">
              Frame terbaik
              <UiInput
                id="edge-best-frame-count"
                v-model.number="edgeForm.best_frame_count"
                aria-describedby="edge-best-frame-count-hint"
                type="number"
                min="1"
                max="20"
                required
              />
              <small id="edge-best-frame-count-hint" class="ai-setup-view__field-hint">
                Bukti terbaik yang dipakai; minimal sama dengan frame sepakat. Nilai awal: 5.
              </small>
            </label>
            <label class="ai-setup-view__field">
              Riwayat maksimum
              <UiInput
                id="edge-max-history"
                v-model.number="edgeForm.max_history_frames"
                aria-describedby="edge-max-history-hint"
                type="number"
                min="1"
                max="60"
                required
              />
              <small id="edge-max-history-hint" class="ai-setup-view__field-hint">
                Batas bukti wajah terlacak; minimal sama dengan frame terbaik. Nilai awal: 10.
              </small>
            </label>
            <label class="ai-setup-view__form-wide ai-setup-view__field">
              Referensi laporan kalibrasi
              <UiInput
                id="edge-calibration-reference"
                v-model="edgeForm.calibration_reference"
                aria-describedby="edge-calibration-reference-hint"
                type="text"
                maxlength="200"
                :required="edgeThresholdsConfigured"
                placeholder="ID laporan lokal; preset mengisi label sementara"
              />
              <small id="edge-calibration-reference-hint" class="ai-setup-view__field-hint">
                Ganti label preset dengan ID laporan setelah kalibrasi lokal.
              </small>
            </label>
            <p v-if="edgeUsesFactoryDefaults" class="ai-setup-view__note" role="status">
              Preset sementara aktif. Hasil ambigu tetap perlu verifikasi petugas; kalibrasi lokal
              wajib sebelum penggunaan operasional.
            </p>
          </form>
          <template #footer>
            <UiButton
              variant="outlined"
              type="button"
              :disabled="isSaving"
              data-testid="edge-default-preset"
              @click="applyFactoryDefaults"
            >
              Isi preset uji lokal
            </UiButton>
            <UiButton variant="secondary" :disabled="isSaving" @click="closeConfigModal">
              Batal
            </UiButton>
            <UiButton
              variant="primary"
              type="submit"
              form="edge-recognition-form"
              :disabled="!hasCurrentDeviceConfiguration || isLoading || isSaving"
            >
              {{ isSaving ? 'Menyimpan…' : 'Terapkan ke perangkat' }}
            </UiButton>
          </template>
        </UiModal>
      </template>

      <template v-else>
        <nav class="ai-setup-view__tabs" aria-label="Kelompok pengaturan">
          <UiButton
            v-for="tab in settingsTabs"
            :key="tab.id"
            :variant="activeTab === tab.id ? 'primary' : 'outlined'"
            type="button"
            @click="activeTab = tab.id"
          >
            {{ tab.label }}
          </UiButton>
        </nav>

        <section
          v-if="activeTab === 'enrollment'"
          class="master-data__panel ai-setup-view__settings"
        >
          <div class="master-data__panel-heading">
            <div>
              <p class="master-data__eyebrow">
                Core API · revisi {{ readiness.enrollment_quality_revision }}
              </p>
              <h2>Kualitas capture pendaftaran</h2>
            </div>
          </div>
          <p class="ai-setup-view__note">
            Nilai ini memeriksa ukuran wajah, ketajaman, dan pencahayaan pada setiap capture
            pendaftaran. Mulai dari default yang ada; sesuaikan jika capture yang baik sering
            ditolak.
            <span v-if="!webCentral">Filter ringan STB diatur terpisah pada tab STB gateway.</span>
          </p>
          <form class="master-data__form ai-setup-view__form" @submit.prevent="saveEnrollment">
            <label>
              Ukuran wajah minimum (piksel)
              <UiInput
                v-model.number="enrollmentForm.min_face_pixels"
                type="number"
                min="16"
                max="2048"
                required
              />
            </label>
            <label>
              Ketajaman minimum
              <UiInput
                v-model.number="enrollmentForm.min_sharpness"
                type="number"
                min="0"
                max="100000"
                step="any"
                required
              />
            </label>
            <label>
              Kecerahan minimum
              <UiInput
                v-model.number="enrollmentForm.min_brightness"
                type="number"
                min="0"
                max="254"
                step="any"
                required
              />
            </label>
            <label>
              Kecerahan maksimum
              <UiInput
                v-model.number="enrollmentForm.max_brightness"
                type="number"
                min="1"
                max="255"
                step="any"
                required
              />
            </label>
            <div class="master-data__form-actions">
              <UiButton variant="primary" type="submit" :disabled="isSaving">
                {{ isSaving ? 'Menyimpan…' : 'Simpan kualitas capture' }}
              </UiButton>
            </div>
          </form>
        </section>

        <section
          v-else-if="activeTab === 'devices'"
          class="master-data__panel ai-setup-view__settings"
        >
          <div class="master-data__panel-heading">
            <div>
              <p class="master-data__eyebrow">Konfigurasi jarak jauh</p>
              <h2>Perangkat STB_GATEWAY</h2>
            </div>
          </div>
          <p class="ai-setup-view__note">
            Pilih STB gateway untuk mengatur burst dan filter capture. Kamera, resolusi, dan FPS
            diatur di host gateway.
          </p>
          <label class="ai-setup-view__device-picker">
            Perangkat
            <UiSelect
              :model-value="selectedDeviceId"
              :disabled="isLoading || isSaving"
              @update:model-value="selectDevice"
            >
              <option value="">Pilih perangkat aktif</option>
              <option v-for="device in devices" :key="device.device_id" :value="device.device_id">
                {{ device.name }} · {{ device.deployment_profile }}
              </option>
            </UiSelect>
          </label>

          <template
            v-if="selectedDevice?.deployment_profile === 'AI_EDGE' && hasCurrentDeviceConfiguration"
          >
            <h3>AI_EDGE · kebijakan pengenalan</h3>
            <p class="ai-setup-view__preset-note" data-testid="edge-preset-note">
              <strong>Mulai cepat:</strong> gunakan preset uji lokal di bawah, lalu sesuaikan
              setelah melihat hasil kamera. Preset bukan hasil kalibrasi; jangan jadikan nilai
              produksi tanpa laporan lokal.
            </p>
            <form class="master-data__form ai-setup-view__form" @submit.prevent="saveDevice">
              <label class="ai-setup-view__field">
                Top-1 similarity
                <UiInput
                  id="edge-top1-threshold"
                  v-model="edgeTop1Text"
                  aria-describedby="edge-top1-hint"
                  type="number"
                  min="-1"
                  max="1"
                  step="any"
                  :required="edgeMarginText !== ''"
                />
                <small id="edge-top1-hint" class="ai-setup-view__field-hint">
                  Skor kandidat terbaik (-1 s.d. 1). Makin tinggi, makin ketat. Nilai awal uji:
                  0,65.
                </small>
              </label>
              <label class="ai-setup-view__field">
                Margin Top-1 − Top-2
                <UiInput
                  id="edge-margin-threshold"
                  v-model="edgeMarginText"
                  aria-describedby="edge-margin-hint"
                  type="number"
                  min="0"
                  max="2"
                  step="any"
                  :required="edgeTop1Text !== ''"
                />
                <small id="edge-margin-hint" class="ai-setup-view__field-hint">
                  Jarak skor kandidat pertama dan kedua. Makin tinggi, makin banyak kasus ambigu
                  diminta ulang. Nilai awal uji: 0,20.
                </small>
              </label>
              <label class="ai-setup-view__field">
                YuNet score threshold
                <UiInput
                  id="edge-yunet-score"
                  v-model.number="edgeForm.yunet_score_threshold"
                  aria-describedby="edge-yunet-score-hint"
                  type="number"
                  min="0"
                  max="1"
                  step="any"
                  required
                />
                <small id="edge-yunet-score-hint" class="ai-setup-view__field-hint">
                  Ambang deteksi wajah, bukan identitas. Nilai awal: 0,90; bila wajah sering luput,
                  periksa fokus dan cahaya sebelum menurunkannya.
                </small>
              </label>
              <label class="ai-setup-view__field">
                YuNet NMS threshold
                <UiInput
                  id="edge-yunet-nms"
                  v-model.number="edgeForm.yunet_nms_threshold"
                  aria-describedby="edge-yunet-nms-hint"
                  type="number"
                  min="0"
                  max="1"
                  step="any"
                  required
                />
                <small id="edge-yunet-nms-hint" class="ai-setup-view__field-hint">
                  Mengatur penekanan kotak deteksi yang bertumpuk. Biarkan 0,30 sebagai nilai awal.
                </small>
              </label>
              <label class="ai-setup-view__field">
                Frame yang harus sepakat
                <UiInput
                  id="edge-agreeing-frames"
                  v-model.number="edgeForm.minimum_agreeing_frames"
                  aria-describedby="edge-agreeing-frames-hint"
                  type="number"
                  min="1"
                  max="10"
                  required
                />
                <small id="edge-agreeing-frames-hint" class="ai-setup-view__field-hint">
                  Jumlah hasil identitas yang konsisten sebelum kandidat diterima. Nilai awal: 3.
                </small>
              </label>
              <label class="ai-setup-view__field">
                Sampling setiap N frame
                <UiInput
                  id="edge-sample-every"
                  v-model.number="edgeForm.sample_every_n_frames"
                  aria-describedby="edge-sample-every-hint"
                  type="number"
                  min="1"
                  max="60"
                  required
                />
                <small id="edge-sample-every-hint" class="ai-setup-view__field-hint">
                  Seberapa sering AI memeriksa frame; angka lebih kecil lebih responsif, tetapi
                  memakai lebih banyak CPU. Ini bukan FPS kamera. Nilai awal: 5.
                </small>
              </label>
              <label class="ai-setup-view__field">
                Frame terbaik
                <UiInput
                  id="edge-best-frame-count"
                  v-model.number="edgeForm.best_frame_count"
                  aria-describedby="edge-best-frame-count-hint"
                  type="number"
                  min="1"
                  max="20"
                  required
                />
                <small id="edge-best-frame-count-hint" class="ai-setup-view__field-hint">
                  Jumlah bukti terbaik yang dipakai mengambil keputusan; minimal sama dengan frame
                  sepakat. Nilai awal: 5.
                </small>
              </label>
              <label class="ai-setup-view__field">
                Riwayat maksimum
                <UiInput
                  id="edge-max-history"
                  v-model.number="edgeForm.max_history_frames"
                  aria-describedby="edge-max-history-hint"
                  type="number"
                  min="1"
                  max="60"
                  required
                />
                <small id="edge-max-history-hint" class="ai-setup-view__field-hint">
                  Batas bukti yang disimpan selama wajah terlacak; harus minimal sama dengan frame
                  terbaik. Nilai awal: 10.
                </small>
              </label>
              <label class="ai-setup-view__form-wide ai-setup-view__field">
                Referensi laporan kalibrasi
                <UiInput
                  id="edge-calibration-reference"
                  v-model="edgeForm.calibration_reference"
                  aria-describedby="edge-calibration-reference-hint"
                  type="text"
                  maxlength="200"
                  :required="edgeThresholdsConfigured"
                  placeholder="ID laporan lokal; preset mengisi label sementara"
                />
                <small id="edge-calibration-reference-hint" class="ai-setup-view__field-hint">
                  Wajib untuk audit saat threshold identitas diisi. Ganti label preset dengan ID
                  laporan setelah kalibrasi lokal.
                </small>
              </label>
              <p v-if="edgeUsesFactoryDefaults" class="ai-setup-view__note" role="status">
                Preset sementara aktif. Hasil ambigu tetap perlu verifikasi petugas; kalibrasi lokal
                wajib sebelum penggunaan operasional.
              </p>
              <div class="master-data__form-actions ai-setup-view__form-wide">
                <UiButton
                  variant="text"
                  type="button"
                  :disabled="isSaving"
                  data-testid="edge-default-preset"
                  @click="applyFactoryDefaults"
                >
                  Isi preset uji lokal
                </UiButton>
                <UiButton variant="primary" type="submit" :disabled="isSaving">
                  {{ isSaving ? 'Menyimpan…' : 'Terapkan ke perangkat' }}
                </UiButton>
              </div>
            </form>
            <aside class="ai-setup-view__preview" aria-label="Pratinjau konfigurasi AI_EDGE">
              <h3>Pratinjau konfigurasi</h3>
              <dl>
                <div>
                  <dt>Proses pengenalan</dt>
                  <dd>PC kamera AI_EDGE</dd>
                </div>
                <div>
                  <dt>Sampling</dt>
                  <dd>
                    {{ edgeForm.minimum_agreeing_frames }} frame sepakat · setiap
                    {{ edgeForm.sample_every_n_frames }} frame · pilih
                    {{ edgeForm.best_frame_count }} terbaik
                  </dd>
                </div>
                <div>
                  <dt>Identifikasi</dt>
                  <dd>
                    {{
                      edgeThresholdsConfigured
                        ? 'Threshold terisi'
                        : 'Belum aktif - menunggu kalibrasi'
                    }}
                  </dd>
                </div>
              </dl>
              <p v-if="!edgeThresholdsConfigured" role="status">
                Identifikasi masih dijeda. Isi preset uji lokal untuk smoke test terawasi, atau
                masukkan Top-1 dan margin dari laporan kalibrasi untuk penggunaan operasional.
              </p>
              <p v-else-if="edgeUsesFactoryDefaults" role="status">
                Untuk menguji identitas, harus ada sesi aktif dengan siswa terdaftar di roster.
                Tanpa sesi, preview hanya memeriksa kondisi kamera.
              </p>
            </aside>
          </template>

          <template
            v-else-if="
              selectedDevice?.deployment_profile === 'STB_GATEWAY' && hasCurrentDeviceConfiguration
            "
          >
            <h3>STB_GATEWAY · capture dan burst</h3>
            <form class="master-data__form ai-setup-view__form" @submit.prevent="saveDevice">
              <label
                >Ambang gerakan<UiInput
                  v-model.number="gatewayForm.motion_threshold"
                  type="number"
                  min="0"
                  max="255"
                  step="any"
                  required
              /></label>
              <label
                >Sampling periodik (detik)<UiInput
                  v-model.number="gatewayForm.periodic_burst_seconds"
                  type="number"
                  min="0.01"
                  max="3600"
                  step="any"
                  required
              /></label>
              <label
                >Jeda minimum burst (detik)<UiInput
                  v-model.number="gatewayForm.minimum_burst_interval_seconds"
                  type="number"
                  min="0.01"
                  max="3600"
                  step="any"
                  required
              /></label>
              <label
                >Jumlah frame per burst<UiInput
                  v-model.number="gatewayForm.burst_frame_count"
                  type="number"
                  min="1"
                  max="5"
                  required
              /></label>
              <label
                >Jeda antar-frame (detik)<UiInput
                  v-model.number="gatewayForm.burst_frame_interval_seconds"
                  type="number"
                  min="0"
                  max="10"
                  step="any"
                  required
              /></label>
              <label
                >Kualitas JPEG<UiInput
                  v-model.number="gatewayForm.jpeg_quality"
                  type="number"
                  min="20"
                  max="100"
                  required
              /></label>
              <label
                >Kecerahan minimum<UiInput
                  v-model.number="gatewayForm.min_brightness"
                  type="number"
                  min="0"
                  max="254"
                  step="any"
                  required
              /></label>
              <label
                >Kecerahan maksimum<UiInput
                  v-model.number="gatewayForm.max_brightness"
                  type="number"
                  min="1"
                  max="255"
                  step="any"
                  required
              /></label>
              <label
                >Ketajaman minimum<UiInput
                  v-model.number="gatewayForm.min_sharpness"
                  type="number"
                  min="0"
                  max="100000"
                  step="any"
                  required
              /></label>
              <div class="master-data__form-actions ai-setup-view__form-wide">
                <UiButton variant="primary" type="submit" :disabled="isSaving">
                  {{ isSaving ? 'Menyimpan…' : 'Terapkan ke gateway' }}
                </UiButton>
              </div>
            </form>
          </template>
          <p v-else class="master-data__empty">
            {{
              selectedDevice
                ? isLoadingDeviceConfiguration
                  ? 'Memuat konfigurasi perangkat…'
                  : 'Konfigurasi perangkat belum dapat dibaca. Muat ulang sebelum menerbitkan perubahan.'
                : devices.length
                  ? 'Pilih STB_GATEWAY untuk melihat pengaturannya.'
                  : 'Belum ada STB_GATEWAY aktif. Daftarkan atau aktifkan perangkat di halaman Perangkat.'
            }}
          </p>

          <div v-if="deviceConfiguration" class="ai-setup-view__apply-state" role="status">
            <strong>{{ configStatusLabel(deviceConfiguration.apply_status) }}</strong>
            <span
              >Diminta: revisi {{ deviceConfiguration.revision }} · diterapkan: revisi
              {{ deviceConfiguration.applied_revision }}</span
            >
            <code v-if="deviceConfiguration.error_code">{{ deviceConfiguration.error_code }}</code>
          </div>

          <div v-if="devices.length" class="ai-setup-view__device-status">
            <h3>Status sinkronisasi</h3>
            <div
              v-for="device in devices"
              :key="device.device_id"
              class="ai-setup-view__device-row"
            >
              <span
                ><strong>{{ device.name }}</strong
                ><small>{{ device.deployment_profile }}</small></span
              >
              <span>{{ configStatusLabel(device.config_apply_status) }}</span>
              <code v-if="device.config_error_code">{{ device.config_error_code }}</code>
            </div>
          </div>
          <p v-else class="master-data__empty">
            Belum ada status untuk perangkat aktif pada profil ini.
          </p>
        </section>

        <section
          v-else-if="activeTab === 'central'"
          class="master-data__panel ai-setup-view__settings"
        >
          <div class="master-data__panel-heading">
            <div>
              <p class="master-data__eyebrow">
                {{ webCentral ? 'Pengaturan global' : 'AI Central' }} · revisi
                {{ readiness.central_ai_config_desired_revision ?? 0 }}
              </p>
              <h2>Pengaturan pengenalan wajah</h2>
            </div>
          </div>
          <p class="ai-setup-view__note">
            Pengaturan ini mengatur kualitas gambar dan keputusan kecocokan di server. Gunakan
            ambang dari laporan kalibrasi; nilai preset hanya untuk pengujian.
          </p>
          <form
            class="master-data__form ai-setup-view__form ai-setup-view__central-form"
            @submit.prevent="saveCentral"
          >
            <div class="ai-setup-view__form-wide ai-setup-view__group-heading">
              <h3>Kualitas gambar</h3>
              <p>Syarat minimum agar wajah dapat diperiksa.</p>
            </div>
            <label
              >Ukuran wajah minimum<UiInput
                v-model.number="centralForm.min_face_pixels"
                type="number"
                min="16"
                max="2048"
                required
            /></label>
            <label
              >Ketajaman minimum<UiInput
                v-model.number="centralForm.min_laplacian_variance"
                type="number"
                min="0"
                max="100000"
                step="any"
                required
            /></label>
            <label
              >Kecerahan minimum<UiInput
                v-model.number="centralForm.min_brightness"
                type="number"
                min="0"
                max="254"
                step="any"
                required
            /></label>
            <label
              >Kecerahan maksimum<UiInput
                v-model.number="centralForm.max_brightness"
                type="number"
                min="1"
                max="255"
                step="any"
                required
            /></label>
            <div class="ai-setup-view__form-wide ai-setup-view__group-heading">
              <h3>Akurasi pengenalan</h3>
              <p>Nilai lebih ketat dapat meningkatkan penolakan. Jangan menebak nilai produksi.</p>
            </div>
            <label
              >Top-1 similarity<UiInput
                v-model="centralTop1Text"
                type="number"
                min="-1"
                max="1"
                step="any"
                :required="centralMarginText !== ''"
            /></label>
            <label
              >Margin Top-1 − Top-2<UiInput
                v-model="centralMarginText"
                type="number"
                min="0"
                max="2"
                step="any"
                :required="centralTop1Text !== ''"
            /></label>
            <div class="ai-setup-view__form-wide ai-setup-view__group-heading">
              <h3>Deteksi dan konsistensi frame</h3>
              <p>Pengaturan teknis untuk detektor serta beberapa frame per pemindaian.</p>
            </div>
            <label
              >YuNet score threshold<UiInput
                v-model.number="centralForm.yunet_score_threshold"
                type="number"
                min="0"
                max="1"
                step="any"
                required
            /></label>
            <label
              >YuNet NMS threshold<UiInput
                v-model.number="centralForm.yunet_nms_threshold"
                type="number"
                min="0"
                max="1"
                step="any"
                required
            /></label>
            <label
              >Frame yang harus sepakat<UiInput
                v-model.number="centralForm.minimum_agreeing_frames"
                type="number"
                min="1"
                :max="webCentral ? 5 : 10"
                required
            /></label>
            <p v-if="webCentral" class="ai-setup-view__note">
              Kelima gambar diperiksa untuk memastikan kedipan dan kecocokan wajah.
            </p>
            <label v-else
              >Sampling setiap N frame<UiInput
                v-model.number="centralForm.sample_every_n_frames"
                type="number"
                min="1"
                max="60"
                required
            /></label>
            <label
              >Frame terbaik<UiInput
                v-model.number="centralForm.best_frame_count"
                type="number"
                min="1"
                max="20"
                required
            /></label>
            <label
              >Riwayat maksimum<UiInput
                v-model.number="centralForm.max_history_frames"
                type="number"
                min="1"
                max="60"
                required
            /></label>
            <label class="ai-setup-view__form-wide"
              >Referensi laporan kalibrasi<UiInput
                v-model="centralForm.calibration_reference"
                type="text"
                maxlength="200"
                placeholder="Wajib diisi bila threshold diatur"
            /></label>
            <p v-if="centralUsesFactoryDefaults" class="ai-setup-view__note" role="status">
              Preset pengujian sementara, bukan hasil kalibrasi. Presensi operasional tidak boleh
              diaktifkan hanya berdasarkan preset ini.
            </p>
            <div class="master-data__form-actions ai-setup-view__form-wide">
              <UiButton
                variant="text"
                type="button"
                :disabled="isSaving"
                @click="applyFactoryDefaults"
              >
                Isi preset uji
              </UiButton>
              <UiButton variant="primary" type="submit" :disabled="isSaving">
                {{ isSaving ? 'Menyimpan…' : 'Simpan dan terapkan' }}
              </UiButton>
            </div>
          </form>
          <p class="ai-setup-view__note">
            Berkas model, konfigurasi liveness dan aktivasi biometrik dikelola pada server. Simpan
            pengaturan ini untuk menerbitkan nilai recognition, bukan untuk mengaktifkan presensi.
          </p>
        </section>

        <section v-if="!webCentral" class="master-data__panel ai-setup-view__devices">
          <div class="master-data__panel-heading">
            <div>
              <p class="master-data__eyebrow">Kamera presensi</p>
              <h2>Status perangkat terdaftar</h2>
            </div>
            <RouterLink class="st-btnlink" to="/app/devices">Kelola perangkat</RouterLink>
          </div>
          <div class="st-tablewrap">
            <table class="st-table">
              <thead>
                <tr>
                  <th>Perangkat / lab</th>
                  <th>Profil</th>
                  <th>Model dilaporkan</th>
                  <th>Kamera</th>
                  <th>Koneksi</th>
                  <th>Konfigurasi</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="devices.length === 0">
                  <td colspan="6" class="master-data__empty">
                    Belum ada perangkat aktif pada profil ini.
                  </td>
                </tr>
                <tr v-for="device in devices" :key="device.device_id">
                  <td data-label="Perangkat / lab">
                    <strong>{{ device.name }}</strong
                    ><small>{{ device.laboratory_code }} · {{ device.laboratory_name }}</small>
                  </td>
                  <td data-label="Profil">{{ device.deployment_profile }}</td>
                  <td data-label="Model dilaporkan">
                    {{
                      device.deployment_profile === 'AI_EDGE'
                        ? (device.model_version ?? 'Belum dilaporkan')
                        : 'Dijalankan di server'
                    }}
                  </td>
                  <td data-label="Kamera">{{ cameraStatusLabel(device.camera_status) }}</td>
                  <td data-label="Koneksi">{{ deviceHealthLabel(device.health_status) }}</td>
                  <td data-label="Konfigurasi">
                    {{ configStatusLabel(device.config_apply_status) }} ·
                    {{ device.config_applied_revision }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </template>
  </div>
</template>

<style scoped>
.ai-setup-view__readiness {
  display: grid;
  gap: 1rem;
}
.ai-setup-view__readiness-subtitle,
.ai-setup-view__group-heading p {
  margin: 0.25rem 0 0;
  color: var(--text-secondary);
  font-size: 0.85rem;
}
.ai-setup-view__readiness-summary {
  margin: 0;
  padding: 0.7rem 0.9rem;
  border-left: 3px solid #b7791f;
  background: #fff9ed;
  color: #704c12;
  border-radius: 4px;
  font-size: 0.9rem;
}
.ai-setup-view__readiness-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.75rem;
}
.ai-setup-view__readiness-item {
  min-width: 0;
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr) auto;
  align-items: start;
  gap: 0.65rem;
  padding: 0.8rem;
  border: 1px solid var(--border-color);
  border-radius: 8px;
}
.ai-setup-view__readiness-item strong,
.ai-setup-view__readiness-item small {
  display: block;
  overflow-wrap: anywhere;
}
.ai-setup-view__readiness-item small {
  margin-top: 0.3rem;
  line-height: 1.4;
  color: var(--text-secondary);
  font-size: 0.8rem;
}
.ai-setup-view__readiness-item .ai-setup-view__badge {
  margin-top: 0;
  align-self: start;
  white-space: nowrap;
}
.ai-setup-view__readiness-icon {
  display: grid;
  place-items: center;
  height: 30px;
  width: 30px;
  border-radius: 50%;
  font-weight: 700;
}
.ai-setup-view__readiness-icon.is-ready {
  background: #e8f5ed;
  color: #26734d;
}
.ai-setup-view__readiness-icon.is-pending {
  background: #fff3dc;
  color: #8b5e12;
}
.ai-setup-view__readiness-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 0.75rem;
  font-size: 0.85rem;
  color: var(--text-secondary);
}
.ai-setup-view__group-heading {
  padding-top: 0.75rem;
  border-top: 1px solid var(--border-color);
}
.ai-setup-view__group-heading h3 {
  margin: 0;
}
.ai-setup-view__central-form > label {
  display: grid;
  gap: 0.45rem;
  min-width: 0;
}
@media (max-width: 1000px) {
  .ai-setup-view__readiness-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 480px) {
  .ai-setup-view__readiness-item {
    grid-template-columns: 30px minmax(0, 1fr);
  }
  .ai-setup-view__readiness-item .ai-setup-view__badge {
    grid-column: 2;
    justify-self: start;
  }
}
</style>
