<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  fetchWithPreviewTimeout,
  previewBlob,
  previewJson,
  type PreviewResult,
} from '../utils/previewFetch'
import { deviceHealthLabel } from '../utils/attendanceStatus'
import { useAuthStore } from '../stores/auth'
import { listDevices, type Device } from '../api/client'
import CameraFrame from '../components/CameraFrame.vue'
import { useFaceLandmarks } from '../composables/useFaceLandmarks'
import { UiBadge, UiButton, UiCard, UiPageHeader, UiSelect } from '../components/ui'
import { associateFaceRoles } from '../utils/faceLandmarks'

type PreviewStatus = {
  device_id?: string | null
  camera_open: boolean
  frame_fresh?: boolean
  frame_age_ms?: number | null
  session_active: boolean
  recognition_state: string
  recognition_reason_code?: string | null
  display_name: string | null
  diagnostic_candidate?: DiagnosticCandidate | null
  updated_at: number | null
  camera_observation?: CameraObservation
  camera_metrics?: CameraRuntimeMetrics
  attendance_result?: AttendanceResult | null
}

type CameraRuntimeMetrics = {
  frame_width: number | null
  frame_height: number | null
  capture_fps: number | null
  requested_fps: number | null
  driver_fps: number | null
  quality_state: string
  quality_source: 'face_check' | 'frame_filter' | null
  quality_checked_at: string | null
  measured_at: string | null
}

type CameraFaceObservation = {
  x: number
  y: number
  width: number
  height: number
  landmarks?: number[][] | null
  role?: 'primary' | 'background' | 'ambiguous' | null
  is_primary?: boolean
  detection_confidence?: number
  acceptable: boolean
  quality_score?: number
  reason_codes: string[]
  face_pixels?: number
  sharpness?: number
  brightness?: number
  min_face_pixels?: number
  min_sharpness?: number
  min_brightness?: number
  max_brightness?: number
  [key: string]: unknown
}

type CameraObservation = {
  state: 'pending' | 'ready' | 'adjust' | 'no_face' | 'multiple_faces' | 'unavailable'
  message: string
  frame_width: number
  frame_height: number
  face_count: number
  faces: CameraFaceObservation[]
}

type AttendanceResult = {
  decision:
    | 'pending'
    | 'recorded'
    | 'already_recorded'
    | 'not_recorded'
    | 'delivery_failed'
    | 'confirmation_unavailable'
  attendance_status: 'present' | 'late' | null
  display_name?: string | null
  class_name?: string | null
  updated_at: number
}

type DiagnosticCandidate = {
  display_name: string
  class_name: string
  similarity: number
  updated_at: number
}

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const pageRoot = ref<HTMLElement | null>(null)
const previewToken = ref<string | null>(null)
const devices = ref<Device[]>([])
const selectedDeviceId = ref('')
const devicesLoading = ref(true)
const deviceLoadError = ref<string | null>(null)
const unavailableRequestedDevice = ref(false)
let deviceCatalogRead: AbortController | undefined
let deviceCatalogVerified = false
const CAMERA_PAGE_SIZE = 100
const MAX_CAMERA_CATALOG_PAGES = 20
const selectedDevice = computed(
  () => devices.value.find((device) => device.device_id === selectedDeviceId.value) ?? null,
)

function syncSelectionToUrl(): void {
  void router.replace({
    query: {
      ...route.query,
      lab: selectedDevice.value?.laboratory_id || undefined,
      device: selectedDeviceId.value || undefined,
    },
  })
}

async function readCameras(signal: AbortSignal): Promise<Device[]> {
  const inventory = new Map<string, Device>()
  let expectedTotal: number | undefined
  for (let page = 0; page < MAX_CAMERA_CATALOG_PAGES && !signal.aborted; page += 1) {
    const offset = inventory.size
    const result = await listDevices(
      { limit: CAMERA_PAGE_SIZE, offset, is_active: true, deployment_profile: 'AI_EDGE' },
      signal,
    )
    if (signal.aborted) return []
    const { total, offset: returnedOffset } = result.pagination
    if (
      returnedOffset !== offset ||
      !Number.isSafeInteger(total) ||
      total > CAMERA_PAGE_SIZE * MAX_CAMERA_CATALOG_PAGES ||
      total < offset + result.items.length ||
      result.items.length > CAMERA_PAGE_SIZE ||
      (expectedTotal !== undefined && total !== expectedTotal)
    )
      break
    expectedTotal = total
    for (const device of result.items) {
      const key = device.device_id.toLowerCase()
      if (!key || inventory.has(key)) throw new Error('Daftar perangkat berubah saat dimuat.')
      inventory.set(key, device)
    }
    if (inventory.size === total) return [...inventory.values()]
    if (!result.items.length) break
  }
  if (signal.aborted) return []
  throw new Error('Daftar perangkat belum lengkap. Muat ulang sebelum memilih kamera.')
}

async function loadDevices(): Promise<void> {
  if (deviceCatalogRead || stopped) return
  const controller = new AbortController()
  deviceCatalogRead = controller
  devicesLoading.value = true
  deviceLoadError.value = null
  try {
    const inventory = await readCameras(controller.signal)
    if (controller.signal.aborted) return
    devices.value = inventory
    deviceCatalogVerified = true
    reconcileRouteDevice()
    if (!unavailableRequestedDevice.value) syncSelectionToUrl()
  } catch (err) {
    if (controller.signal.aborted) return
    deviceLoadError.value =
      err instanceof Error ? err.message : 'Daftar perangkat AI_EDGE tidak dapat dimuat.'
  } finally {
    if (deviceCatalogRead === controller) deviceCatalogRead = undefined
    if (!controller.signal.aborted) devicesLoading.value = false
  }
}

function selectPreviewDevice(deviceId: string): void {
  if (selectedDeviceId.value === deviceId) return
  selectedDeviceId.value = deviceId
  resetPreviewFeed()
  if (!deviceId || !previewToken.value) return
  const generation = feedGeneration
  void refreshStatus().catch((error) => {
    if (!stopped && generation === feedGeneration) {
      errorMessage.value = error instanceof Error ? error.message : 'Status kamera tidak tersedia.'
    }
  })
}

function reconcileRouteDevice(): void {
  if (!deviceCatalogVerified || stopped) return
  const queryDevice = typeof route.query.device === 'string' ? route.query.device : ''
  const requested = queryDevice
    ? devices.value.find((device) => device.device_id.toLowerCase() === queryDevice.toLowerCase())
    : devices.value[0]
  unavailableRequestedDevice.value = Boolean(queryDevice && !requested)
  selectPreviewDevice(requested?.device_id ?? '')
}

watch(() => route.query.device, reconcileRouteDevice)

function onDeviceChange(event: Event): void {
  const el = event.target
  if (
    el instanceof HTMLSelectElement &&
    devices.value.some(({ device_id }) => device_id === el.value)
  ) {
    unavailableRequestedDevice.value = false
    selectPreviewDevice(el.value)
    syncSelectionToUrl()
  }
}
const frameUrl = ref<string | null>(null)
const previewStatus = ref<PreviewStatus | null>(null)
const cameraObservation = computed(() => previewStatus.value?.camera_observation ?? null)
const selectedDeviceMatchesAgent = computed(() => {
  const agentDeviceId = previewStatus.value?.device_id
  return Boolean(
    selectedDeviceId.value &&
    agentDeviceId &&
    agentDeviceId.toLowerCase() === selectedDeviceId.value.toLowerCase(),
  )
})
const devicePairingMismatch = computed(() => {
  const agentDeviceId = previewStatus.value?.device_id
  return Boolean(
    selectedDeviceId.value &&
    agentDeviceId &&
    agentDeviceId.toLowerCase() !== selectedDeviceId.value.toLowerCase(),
  )
})
const devicePairingUnverified = computed(() =>
  Boolean(selectedDeviceId.value && previewStatus.value && !previewStatus.value.device_id),
)
const localAgentDeviceName = computed(() => {
  const agentDeviceId = previewStatus.value?.device_id?.toLowerCase()
  return devices.value.find((device) => device.device_id.toLowerCase() === agentDeviceId)?.name
})
const previewPlaceholderMessage = computed(() => {
  if (unavailableRequestedDevice.value) return 'Pilih perangkat lain untuk menampilkan preview.'
  if (!selectedDeviceId.value) return 'Daftarkan dan siapkan perangkat AI_EDGE terlebih dahulu.'
  if (previewStatus.value?.recognition_state === 'camera_disabled') {
    return 'Kamera sedang dijeda. Lanjutkan kamera dari halaman Perangkat untuk mengaktifkan preview.'
  }
  if (devicePairingMismatch.value) {
    return localAgentDeviceName.value
      ? `Agent pada komputer ini milik ${localAgentDeviceName.value}. Buka preview dari komputer perangkat yang dipilih.`
      : 'Agent pada komputer ini terpasang untuk perangkat lain. Buka preview dari komputer perangkat yang dipilih.'
  }
  if (devicePairingUnverified.value) {
    return 'Agent belum melaporkan identitas perangkat. Periksa provisioning agent sebelum menampilkan video.'
  }
  return 'Pastikan agent AI_EDGE berjalan pada komputer kamera yang dipilih.'
})
const diagnosticCandidate = computed(() => {
  const candidate = previewStatus.value?.diagnostic_candidate
  if (!candidate || Date.now() / 1000 - candidate.updated_at > 3) return null
  return candidate
})
const unmatchedObservedFace = computed(
  () =>
    cameraFeedLive.value &&
    previewStatus.value?.session_active === true &&
    ((cameraObservation.value?.face_count ?? 0) > 0 || faceMesh.faces.value.length > 0) &&
    !diagnosticCandidate.value,
)
const sessionRequired = computed(
  () =>
    Boolean(previewStatus.value) &&
    previewStatus.value?.session_active === false &&
    previewStatus.value?.recognition_state !== 'camera_disabled',
)
const errorMessage = ref<string | null>(null)
const isStarting = ref(true)
const isFullscreen = ref(false)
// Transport utama: satu koneksi MJPEG /v1/stream (tanpa handshake per-frame).
// polling /v1/frame.jpg hanya sebagai fallback (agent lama / ?transport=poll).
const routeTransport = typeof route.query.transport === 'string' ? route.query.transport : ''
const transport = ref<'stream' | 'poll'>(routeTransport === 'poll' ? 'poll' : 'stream')
const streamAlive = ref(false)
const streamRetry = ref(0)
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let initialRetryTimer: ReturnType<typeof setTimeout> | undefined
let initialRetryAttempts = 0
let openingInitialPreview = false
const INITIAL_PREVIEW_RETRY_DELAY_MS = 3000
const MAX_INITIAL_PREVIEW_RETRIES = 3
let feedGeneration = 0
const streamUrl = computed(() => {
  if (!previewBaseUrl.value || !previewToken.value) return null
  return `${previewBaseUrl.value}/v1/stream?token=${encodeURIComponent(previewToken.value)}&retry=${streamRetry.value}`
})
const hasFeed = computed(
  () =>
    selectedDeviceMatchesAgent.value &&
    ((transport.value === 'poll' && frameUrl.value !== null) ||
      (transport.value === 'stream' && streamUrl.value !== null)),
)
const cameraRunning = computed(() => hasFeed.value && previewStatus.value?.camera_open === true)
const lastFrameAt = ref<number | null>(null)
const FRAME_STALE_AFTER_MS = 3000
const localJpegStale = ref(false)
let localJpegWatchdog: ReturnType<typeof setTimeout> | undefined

function clearLocalJpegWatchdog(): void {
  if (localJpegWatchdog !== undefined) clearTimeout(localJpegWatchdog)
  localJpegWatchdog = undefined
  localJpegStale.value = false
}

const statusSignalLost = ref(false)
let statusWatchdog: ReturnType<typeof setTimeout> | undefined
const frameAgeMs = computed(() => {
  const status = previewStatus.value
  if (transport.value === 'poll' && localJpegStale.value && lastFrameAt.value !== null) {
    return Math.max(FRAME_STALE_AFTER_MS, Date.now() - lastFrameAt.value)
  }
  if (typeof status?.frame_fresh === 'boolean') {
    const age = status.frame_age_ms
    return typeof age === 'number' && Number.isFinite(age) && age >= 0 ? age : null
  }
  // Agent lama: gunakan waktu terima JPEG saja, dievaluasi ulang oleh status poll.
  if (!frameUrl.value || lastFrameAt.value === null) return null
  return Date.now() - lastFrameAt.value
})
const frameStale = computed(() => {
  if (!selectedDeviceMatchesAgent.value || previewStatus.value?.camera_open !== true) return false
  if (statusSignalLost.value || (transport.value === 'poll' && localJpegStale.value)) return true
  const fresh = previewStatus.value.frame_fresh
  if (typeof fresh === 'boolean') return !fresh
  return transport.value === 'poll' && (frameAgeMs.value ?? 0) > FRAME_STALE_AFTER_MS
})
const frameAgeLabel = computed(() => {
  if (frameAgeMs.value === null) return ''
  return `${Math.max(0, Math.round(frameAgeMs.value / 1000))} dtk`
})
const cameraFeedLive = computed(() => cameraRunning.value && !frameStale.value)
const previewImage = ref<HTMLImageElement | null>(null)
const faceMesh = useFaceLandmarks(previewImage, cameraFeedLive)
// The agent's sparse recognition landmarks are not a visual face mesh.
// Draw only dense local FaceLandmarker results, as on the kiosk.
const activeCameraFaces = computed(() =>
  associateFaceRoles(faceMesh.faces.value, cameraObservation.value?.faces ?? []),
)
const previewFrameWidth = computed(
  () => faceMesh.frameSize.value.width || cameraObservation.value?.frame_width || undefined,
)
const previewFrameHeight = computed(
  () => faceMesh.frameSize.value.height || cameraObservation.value?.frame_height || undefined,
)
const placeholderTitle = computed(() => {
  if (previewStatus.value?.recognition_state === 'camera_disabled') return 'Kamera dijeda'
  if (devicePairingMismatch.value) return 'Perangkat kamera berbeda'
  if (devicePairingUnverified.value) return 'Identitas kamera belum terverifikasi'
  if (!selectedDeviceId.value) return 'Belum ada perangkat kamera'
  if (errorMessage.value) return 'Preview belum tersedia'
  if (transport.value === 'stream' && !streamAlive.value) return 'Menyambungkan video kamera…'
  return isStarting.value ? 'Menghubungkan ke agent…' : 'Preview belum tersedia'
})
// Gangguan sesaat (satu-dua 503) tidak langsung menghapus frame bagus terakhir;
// frame baru dibuang setelah 3 respons tak-tersedia beruntun (~200 ms).
const CONSECUTIVE_UNAVAILABLE_BEFORE_CLEAR = 3
let consecutiveUnavailable = 0

function resetPreviewFeed(): void {
  // Ganti sumber harus membuang gambar + status lama agar tidak disalahartikan
  // sebagai feed kamera yang baru; stream/polling yang berjalan mengisi ulang.
  feedGeneration += 1
  stopFramePolling()
  clearStatusWatchdog()
  statusSignalLost.value = false
  if (reconnectTimer) clearTimeout(reconnectTimer)
  if (frameUrl.value) {
    URL.revokeObjectURL(frameUrl.value)
    frameUrl.value = null
    clearLocalJpegWatchdog()
  }
  transport.value = routeTransport === 'poll' ? 'poll' : 'stream'
  streamAlive.value = false
  previewStatus.value = null
  lastFrameAt.value = null
  consecutiveUnavailable = 0
  errorMessage.value = null
  isStarting.value = true
  if (transport.value === 'poll' && previewToken.value) void pollFrame()
}

function onStreamLoad(): void {
  if (stopped) return
  streamAlive.value = true
  errorMessage.value = null
  isStarting.value = false
}

function onStreamError(): void {
  if (stopped) return
  streamAlive.value = false
  if (transport.value === 'stream') {
    // Fallback keeps the picture visible while a one-connection MJPEG stream
    // is retried; a temporary stream error must not strand preview in polling.
    transport.value = 'poll'
    void pollFrame()
  }
  scheduleStreamReconnect()
}

function scheduleStreamReconnect(): void {
  if (reconnectTimer) clearTimeout(reconnectTimer)
  const generation = feedGeneration
  reconnectTimer = setTimeout(() => {
    if (stopped || generation !== feedGeneration) return
    void reconnectStream()
  }, 3000)
}

async function reconnectStream(): Promise<void> {
  if (stopped) return
  const generation = feedGeneration
  try {
    const token = await renewPreviewSession(generation)
    if (!token || stopped || generation !== feedGeneration) return
    feedGeneration += 1
    stopFramePolling()
    if (frameUrl.value) {
      URL.revokeObjectURL(frameUrl.value)
      frameUrl.value = null
      clearLocalJpegWatchdog()
    }
    streamRetry.value += 1
    transport.value = 'stream'
    errorMessage.value = null
  } catch (error) {
    if (!stopped && generation === feedGeneration) {
      errorMessage.value = error instanceof Error ? error.message : 'Preview kamera tidak tersedia.'
      scheduleStreamReconnect()
    }
  }
}

let frameTimer: ReturnType<typeof setTimeout> | undefined
let frameRequest: AbortController | undefined
let statusTimer: ReturnType<typeof setTimeout> | undefined
let stopped = false
let renewalInFlight: { generation: number; promise: Promise<string | null> } | null = null

const recentAttendanceResult = computed(() => {
  const result = previewStatus.value?.attendance_result
  if (!result) return null
  if (result.decision === 'recorded' && Date.now() / 1000 - result.updated_at > 15) {
    return null
  }
  return result
})
const identityMatched = computed(
  () =>
    previewStatus.value?.recognition_state === 'accepted' ||
    recentAttendanceResult.value?.decision === 'recorded' ||
    recentAttendanceResult.value?.decision === 'already_recorded' ||
    recentAttendanceResult.value?.decision === 'confirmation_unavailable',
)
const identityPanelClass = computed(() => {
  const decision = recentAttendanceResult.value?.decision
  if (decision === 'delivery_failed' || decision === 'not_recorded') return 'is-rejected'
  if (decision === 'recorded' || decision === 'already_recorded') return 'is-recorded'
  if (decision === 'confirmation_unavailable') return 'is-pending'
  if (identityMatched.value) return 'is-matched'
  if (decision === 'pending') return 'is-pending'
  return ''
})

const cameraObservationLabel = computed(() => {
  switch (cameraObservation.value?.state) {
    case 'ready':
      return 'Wajah terlihat jelas'
    case 'adjust':
      return 'Atur posisi atau kualitas'
    case 'no_face':
      return 'Arahkan wajah ke kamera'
    case 'multiple_faces':
      return 'Satu orang per bingkai'
    case 'unavailable':
      return 'Kamera belum siap diperiksa'
    default:
      return 'Menyiapkan kamera'
  }
})
const cameraFrameMessage = computed(() => {
  if (previewStatus.value?.recognition_state === 'camera_disabled') {
    return 'Kamera sedang dijeda. Lanjutkan dari halaman Perangkat untuk menampilkan preview.'
  }
  return cameraObservation.value?.message ?? 'Menghubungkan ke kamera…'
})

const identityTitle = computed(() => {
  if (recentAttendanceResult.value?.decision === 'recorded') {
    return recentAttendanceResult.value.display_name ?? 'Presensi tercatat'
  }
  if (recentAttendanceResult.value?.decision === 'already_recorded') {
    return recentAttendanceResult.value.display_name ?? 'Presensi sudah tercatat'
  }
  if (recentAttendanceResult.value?.decision === 'not_recorded') {
    return previewStatus.value?.display_name ?? 'Presensi belum tercatat'
  }
  if (recentAttendanceResult.value?.decision === 'confirmation_unavailable') {
    return recentAttendanceResult.value.display_name ?? 'Konfirmasi presensi belum tersedia'
  }
  if (recentAttendanceResult.value?.decision === 'delivery_failed') {
    return recentAttendanceResult.value.display_name ?? 'Pengiriman presensi bermasalah'
  }
  if (previewStatus.value?.recognition_state === 'accepted') {
    return previewStatus.value.display_name ?? 'Identitas cocok'
  }
  if (sessionRequired.value) {
    return 'Sesi belum dibuka'
  }
  if (previewStatus.value?.recognition_state === 'camera_disabled') return 'Kamera dijeda'
  if (previewStatus.value?.recognition_reason_code === 'single_identity_gallery') {
    return 'Butuh identitas pembanding'
  }
  if (diagnosticCandidate.value) return diagnosticCandidate.value.display_name
  if (cameraObservation.value?.state === 'no_face') return 'Arahkan wajah ke kamera'
  if (cameraObservation.value?.state === 'multiple_faces') return 'Satu orang per bingkai'
  if (!isFullscreen.value) {
    if (previewStatus.value?.recognition_state === 'waiting_for_calibration') {
      return 'Pengenalan belum siap'
    }
    return 'Menunggu wajah'
  }
  if (previewStatus.value?.recognition_state === 'waiting_for_calibration') {
    return 'Pengenalan belum siap'
  }
  if (
    recentAttendanceResult.value?.decision === 'pending' ||
    previewStatus.value?.recognition_state === 'accepted'
  )
    return 'Memeriksa presensi'
  if (cameraObservation.value?.state === 'ready') return 'Memeriksa wajah'
  return 'Posisikan wajah di kamera'
})

const attendanceBadgeMessage = computed(() => {
  switch (recentAttendanceResult.value?.decision) {
    case 'recorded':
    case 'already_recorded':
      return 'Presensi tercatat'
    case 'confirmation_unavailable':
      return 'Konfirmasi presensi belum tersedia'
    case 'delivery_failed':
      return 'Identitas cocok · pengiriman bermasalah'
    case 'not_recorded':
      return 'Identitas cocok · presensi belum tercatat'
    default:
      return 'Identitas cocok · menunggu konfirmasi server'
  }
})

const identityDisplayMessage = computed(() => {
  if (recentAttendanceResult.value?.decision === 'recorded') {
    const className = recentAttendanceResult.value.class_name
    const prefix = className ? `${className} · ` : ''
    return recentAttendanceResult.value.attendance_status === 'late'
      ? `${prefix}Presensi sudah tercatat sebagai terlambat.`
      : `${prefix}Presensi sudah tercatat sebagai hadir.`
  }
  if (recentAttendanceResult.value?.decision === 'already_recorded') {
    return 'Presensi siswa ini sudah tercatat pada sesi aktif. Tidak perlu memindai ulang.'
  }
  if (recentAttendanceResult.value?.decision === 'not_recorded') {
    return 'Identitas cocok, tetapi sesi atau aturan server belum mengizinkan presensi. Minta petugas memeriksa.'
  }
  if (recentAttendanceResult.value?.decision === 'confirmation_unavailable') {
    return 'Server belum memberi konfirmasi. Periksa daftar presensi pada sesi ini sebelum memindai ulang.'
  }
  if (recentAttendanceResult.value?.decision === 'delivery_failed') {
    return 'Data presensi gagal dikirim. Minta petugas memeriksa status perangkat dan daftar presensi.'
  }
  if (sessionRequired.value) {
    return 'Buka sesi untuk kelas siswa. AI hanya memeriksa siswa yang ada di daftar sesi tersebut.'
  }
  if (diagnosticCandidate.value) {
    return 'Nama ini masih kandidat. Presensi belum tercatat sampai hasil dikonfirmasi server.'
  }
  if (!isFullscreen.value) {
    return recognitionMessage.value
  }
  if (!previewStatus.value?.session_active) return recognitionMessage.value
  if (previewStatus.value?.recognition_state === 'waiting_for_calibration') {
    return recognitionMessage.value
  }
  if (previewStatus.value?.recognition_reason_code === 'single_identity_gallery') {
    return recognitionMessage.value
  }
  if (
    recentAttendanceResult.value?.decision === 'pending' ||
    previewStatus.value?.recognition_state === 'accepted'
  ) {
    return 'Kecocokan sedang divalidasi server. Tunggu sebentar.'
  }
  return cameraObservation.value?.message ?? recognitionMessage.value
})

const previewHost = computed(() => {
  const hostname = window.location.hostname
  return hostname === 'localhost' || hostname === '127.0.0.1' ? hostname : null
})
const previewBaseUrl = computed(() =>
  previewHost.value ? `http://${previewHost.value}:8765` : null,
)

const recognitionMessage = computed(() => {
  if (!previewStatus.value) return 'Menghubungkan ke kamera pada komputer ini…'
  if (previewStatus.value.recognition_state === 'camera_disabled') {
    return 'Kamera sedang dijeda dari halaman Perangkat. Lanjutkan kamera jika ingin melihat preview.'
  }
  if (!previewStatus.value.camera_open)
    return 'Kamera belum terbuka. Periksa agent dan koneksi kamera.'
  if (!previewStatus.value.session_active)
    return 'Kamera aktif. Buka sesi presensi untuk mulai memeriksa identitas siswa.'
  switch (previewStatus.value.recognition_state) {
    case 'waiting_for_calibration':
      return 'Pengenalan belum siap. Minta admin memeriksa pengaturan AI.'
    case 'preview_only':
      return 'Pencocokan preview berjalan untuk kelas terjadwal di laboratorium ini. Hasilnya belum menjadi presensi.'
    case 'checking':
    case 'collecting':
      return 'Sedang memeriksa wajah. Hadap lurus ke kamera dan tahan sebentar.'
    case 'accepted':
      return previewStatus.value.display_name
        ? 'Identitas cocok. Mengirim presensi untuk konfirmasi server.'
        : 'Identitas cocok, tetapi nama tidak tersedia dalam daftar siswa pada sesi ini.'
    case 'retry_frontal':
      if (previewStatus.value.recognition_reason_code === 'single_identity_gallery') {
        return 'Belum cukup pembanding untuk memastikan identitas. Gunakan sesi dengan lebih dari satu siswa terdaftar.'
      }
      return 'Belum cukup yakin. Minta siswa menghadap lurus ke kamera.'
    case 'rejected':
      return 'Belum cocok atau kualitas gambar belum cukup. Periksa posisi dan pencahayaan.'
    case 'camera_unavailable':
      return 'Kamera terputus. Agent akan mencoba menyambungkan kembali.'
    case 'stopped':
      return 'Agent kamera sedang berhenti.'
    default:
      return 'Kamera siap; menunggu frame berikutnya.'
  }
})

class PreviewAccessDeniedError extends Error {}

async function openPreviewSession(): Promise<string> {
  if (!previewBaseUrl.value) {
    throw new Error('Buka dashboard dari browser pada komputer AI_EDGE yang menjalankan kamera.')
  }
  const accessToken = auth.getValidAccessToken()
  if (!accessToken) throw new Error('Sesi login sudah berakhir. Masuk kembali lalu buka preview.')
  const response = await fetchWithPreviewTimeout(
    `${previewBaseUrl.value}/v1/session`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
      cache: 'no-store',
    },
    previewJson,
  )
  if (!response.ok) {
    if (response.status === 403)
      throw new PreviewAccessDeniedError('Preview hanya tersedia untuk ADMIN atau LABORANT.')
    throw new Error('Agent preview tidak merespons. Pastikan AI_EDGE aktif di komputer ini.')
  }
  const result = response.data as { preview_token?: unknown }
  if (typeof result.preview_token !== 'string') {
    throw new Error('Agent mengirim respons preview yang tidak valid.')
  }
  return result.preview_token
}

function renewPreviewSession(generation: number, rejectedToken?: string): Promise<string | null> {
  if (stopped || generation !== feedGeneration) return Promise.resolve(null)
  if (rejectedToken && previewToken.value && previewToken.value !== rejectedToken) {
    return Promise.resolve(previewToken.value)
  }
  if (renewalInFlight?.generation === generation) return renewalInFlight.promise

  // Frame and status requests (and stream fallback) share the same agent
  // session. A single renewal lets them recover without competing leases.
  const promise = openPreviewSession().then((token) => {
    if (stopped || generation !== feedGeneration) {
      if (token !== previewToken.value) closePreviewSession(token)
      return null
    }
    const previous = previewToken.value
    previewToken.value = token
    if (previous && previous !== token) closePreviewSession(previous)
    return token
  })
  renewalInFlight = { generation, promise }
  const clearRenewal = () => {
    if (renewalInFlight?.promise === promise) renewalInFlight = null
  }
  // Do not leave an ignored rejecting Promise or clear a newer generation.
  void promise.then(clearRenewal, clearRenewal)
  return promise
}

async function authorizedFetch<T>(
  path: string,
  read: (response: Response) => Promise<T>,
  init: Parameters<typeof fetch>[1] = {},
): Promise<PreviewResult<T>> {
  if (!previewBaseUrl.value || !previewToken.value) throw new Error('Sesi preview belum aktif.')
  const generation = feedGeneration
  const requestToken = previewToken.value
  const headers = new Headers(init.headers)
  headers.set('X-Presensi-Preview-Token', requestToken)
  const response = await fetchWithPreviewTimeout(
    `${previewBaseUrl.value}${path}`,
    {
      ...init,
      headers,
      cache: 'no-store',
    },
    read,
  )
  if (
    response.status === 401 &&
    !stopped &&
    generation === feedGeneration &&
    !init?.signal?.aborted
  ) {
    const token = await renewPreviewSession(generation, requestToken)
    if (!token || stopped || generation !== feedGeneration || init.signal?.aborted) return response
    headers.set('X-Presensi-Preview-Token', token)
    return fetchWithPreviewTimeout(
      `${previewBaseUrl.value}${path}`,
      {
        ...init,
        headers,
        cache: 'no-store',
      },
      read,
    )
  }
  return response
}

async function refreshStatus(): Promise<void> {
  const generation = feedGeneration
  const response = await authorizedFetch('/v1/status', previewJson)
  if (!response.ok) throw new Error('Status kamera belum tersedia.')
  const status = response.data as PreviewStatus
  if (stopped || generation !== feedGeneration) return
  previewStatus.value = status
  statusSignalLost.value = false
  clearStatusWatchdog()
  statusWatchdog = setTimeout(() => {
    statusSignalLost.value = true
  }, FRAME_STALE_AFTER_MS)
  if (previewStatus.value.camera_open) errorMessage.value = null
}

function clearStatusWatchdog(): void {
  if (statusWatchdog !== undefined) clearTimeout(statusWatchdog)
  statusWatchdog = undefined
}

async function toggleFullscreen(): Promise<void> {
  const preview = pageRoot.value
  if (!preview) return
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen()
    } else if (preview.requestFullscreen) {
      await preview.requestFullscreen()
    } else {
      errorMessage.value = 'Mode layar penuh tidak didukung browser ini.'
    }
  } catch {
    errorMessage.value = 'Mode layar penuh tidak dapat diaktifkan.'
  }
}

function syncFullscreenState(): void {
  isFullscreen.value = Boolean(document.fullscreenElement)
}

function stopFramePolling(): void {
  if (frameTimer !== undefined) clearTimeout(frameTimer)
  frameTimer = undefined
  frameRequest?.abort()
  frameRequest = undefined
}

async function pollFrame(): Promise<void> {
  if (stopped || transport.value !== 'poll' || frameRequest) return
  const generation = feedGeneration
  const controller = new AbortController()
  frameRequest = controller
  const isCurrent = () =>
    !stopped &&
    transport.value === 'poll' &&
    generation === feedGeneration &&
    frameRequest === controller
  const requestStartedAt = performance.now()
  try {
    const response = await authorizedFetch('/v1/frame.jpg', previewBlob, {
      signal: controller.signal,
    })
    if (!isCurrent()) return
    if (!response.ok) {
      if (response.status === 503) {
        consecutiveUnavailable += 1
        if (consecutiveUnavailable >= CONSECUTIVE_UNAVAILABLE_BEFORE_CLEAR && frameUrl.value) {
          URL.revokeObjectURL(frameUrl.value)
          frameUrl.value = null
          clearLocalJpegWatchdog()
        }
      } else {
        consecutiveUnavailable = 0
      }
      if (!frameUrl.value) errorMessage.value = 'Frame kamera belum tersedia.'
      return
    }
    const frame = response.data
    consecutiveUnavailable = 0
    const nextUrl = URL.createObjectURL(frame)
    const previousUrl = frameUrl.value
    frameUrl.value = nextUrl
    lastFrameAt.value = Date.now()
    clearLocalJpegWatchdog()
    // Agent status reports producer freshness, not whether these JPEG pixels
    // reached the browser. Keep one deadline for the current delivered frame.
    localJpegWatchdog = setTimeout(() => {
      localJpegWatchdog = undefined
      if (!stopped && generation === feedGeneration && frameUrl.value === nextUrl) {
        localJpegStale.value = true
      }
    }, FRAME_STALE_AFTER_MS)
    if (previousUrl) URL.revokeObjectURL(previousUrl)
    errorMessage.value = null
    isStarting.value = false
  } catch (error) {
    if (isCurrent() && !controller.signal.aborted) {
      consecutiveUnavailable = 0
      if (!frameUrl.value) {
        errorMessage.value =
          error instanceof Error ? error.message : 'Preview kamera tidak tersedia.'
      }
    }
  } finally {
    if (isCurrent()) {
      frameRequest = undefined
      const targetFrameIntervalMs = 1000 / 30
      const waitMs = Math.max(0, targetFrameIntervalMs - (performance.now() - requestStartedAt))
      frameTimer = setTimeout(() => {
        frameTimer = undefined
        void pollFrame()
      }, waitMs)
    }
  }
}

async function pollStatus(): Promise<void> {
  if (stopped) return
  const generation = feedGeneration
  try {
    await refreshStatus()
  } catch (error) {
    if (!stopped && generation === feedGeneration) {
      errorMessage.value = error instanceof Error ? error.message : 'Status kamera tidak tersedia.'
    }
  } finally {
    if (!stopped) statusTimer = setTimeout(() => void pollStatus(), 500)
  }
}

function clearInitialPreviewRetry(): void {
  if (initialRetryTimer) clearTimeout(initialRetryTimer)
  initialRetryTimer = undefined
}

function closePreviewSession(token: string): void {
  if (!previewBaseUrl.value) return
  void fetch(`${previewBaseUrl.value}/v1/session`, {
    method: 'DELETE',
    headers: { 'X-Presensi-Preview-Token': token },
    keepalive: true,
  }).catch(() => undefined)
}

async function startInitialPreview(): Promise<void> {
  if (stopped || previewToken.value || openingInitialPreview) return
  clearInitialPreviewRetry()
  openingInitialPreview = true
  isStarting.value = true
  try {
    const token = await openPreviewSession()
    if (stopped) {
      closePreviewSession(token)
      return
    }
    previewToken.value = token
    errorMessage.value = null
    if (transport.value === 'poll') void pollFrame()
    void pollStatus()
  } catch (error) {
    if (stopped) return
    errorMessage.value = error instanceof Error ? error.message : 'Tidak dapat membuka preview.'
    if (
      !(error instanceof PreviewAccessDeniedError) &&
      previewBaseUrl.value &&
      auth.getValidAccessToken() &&
      initialRetryAttempts < MAX_INITIAL_PREVIEW_RETRIES
    ) {
      initialRetryAttempts += 1
      initialRetryTimer = setTimeout(
        () => void startInitialPreview(),
        INITIAL_PREVIEW_RETRY_DELAY_MS,
      )
    }
  } finally {
    openingInitialPreview = false
    isStarting.value = false
  }
}

function retryInitialPreview(): void {
  initialRetryAttempts = 0
  void startInitialPreview()
}

onMounted(() => {
  document.addEventListener('fullscreenchange', syncFullscreenState)
  void loadDevices()
  void startInitialPreview()
})

onBeforeUnmount(() => {
  document.removeEventListener('fullscreenchange', syncFullscreenState)
  stopped = true
  deviceCatalogRead?.abort()
  clearInitialPreviewRetry()
  stopFramePolling()
  if (statusTimer) clearTimeout(statusTimer)
  clearStatusWatchdog()
  clearLocalJpegWatchdog()
  if (reconnectTimer) clearTimeout(reconnectTimer)
  if (frameUrl.value) URL.revokeObjectURL(frameUrl.value)
  if (previewToken.value) closePreviewSession(previewToken.value)
  previewToken.value = null
})
</script>

<template>
  <div
    ref="pageRoot"
    class="st-page camera-preview-view"
    aria-label="Preview kamera AI_EDGE"
    data-testid="camera-preview-page"
  >
    <UiPageHeader
      eyebrow="AI_EDGE · perangkat kamera"
      title="Preview Kamera Presensi"
      description="Periksa posisi wajah dan kesiapan kamera. Pengenalan dimulai setelah sesi presensi dibuka."
    >
      <template #actions>
        <UiBadge :tone="previewStatus?.camera_open ? 'present' : 'neutral'">
          {{
            previewStatus?.camera_open
              ? 'Kamera aktif'
              : isStarting
                ? 'Menghubungkan…'
                : 'Menunggu kamera'
          }}
        </UiBadge>
        <UiButton
          variant="secondary"
          type="button"
          :aria-pressed="isFullscreen"
          @click="toggleFullscreen"
        >
          <span class="st-material-icon" aria-hidden="true">{{
            isFullscreen ? 'fullscreen_exit' : 'fullscreen'
          }}</span>
          {{ isFullscreen ? 'Keluar layar penuh' : 'Layar penuh' }}
        </UiButton>
      </template>
    </UiPageHeader>
    <UiCard
      v-if="!isFullscreen"
      title="Perangkat kamera"
      subtitle="Pilih kamera yang akan diperiksa."
    >
      <p v-if="devicesLoading" class="st-table__muted" role="status">Memuat perangkat kamera…</p>
      <div v-else-if="deviceLoadError">
        <p class="st-alert st-alert--error" role="alert">{{ deviceLoadError }}</p>
        <UiButton
          variant="secondary"
          type="button"
          data-testid="retry-preview-device-list"
          @click="loadDevices"
        >
          Muat ulang daftar perangkat
        </UiButton>
      </div>
      <p
        v-if="!devicesLoading && !deviceLoadError && unavailableRequestedDevice"
        class="st-alert st-alert--error"
        role="alert"
        data-testid="preview-requested-device-unavailable"
      >
        Perangkat pada tautan ini tidak tersedia. Pilih perangkat aktif secara manual jika ada.
      </p>
      <label
        v-if="
          !devicesLoading &&
          !deviceLoadError &&
          (devices.length > 1 || (unavailableRequestedDevice && devices.length > 0))
        "
        class="st-field"
      >
        <span>Pilih perangkat kamera</span>
        <UiSelect
          :model-value="selectedDeviceId"
          aria-label="Pilih perangkat kamera"
          data-testid="preview-device-select"
          @change="onDeviceChange"
        >
          <option v-if="unavailableRequestedDevice" disabled value="">
            Pilih perangkat aktif…
          </option>
          <option v-for="device in devices" :key="device.device_id" :value="device.device_id">
            {{
              [
                device.name,
                device.laboratory_name,
                device.health_status ? deviceHealthLabel(device.health_status) : null,
              ]
                .filter(Boolean)
                .join(' · ')
            }}
          </option>
        </UiSelect>
      </label>
      <p
        v-else-if="!devicesLoading && !deviceLoadError && selectedDevice"
        class="st-table__muted"
        data-testid="preview-single-device"
      >
        <strong>{{ selectedDevice.name }}</strong
        ><template v-if="selectedDevice.laboratory_name">
          · {{ selectedDevice.laboratory_name }}</template
        ><template v-if="selectedDevice.health_status">
          · {{ deviceHealthLabel(selectedDevice.health_status) }}</template
        >
      </p>
      <p
        v-else-if="!devicesLoading && !deviceLoadError && !unavailableRequestedDevice"
        class="st-alert st-alert--error"
        role="status"
      >
        Belum ada perangkat aktif.
        <RouterLink to="/app/devices">Daftarkan perangkat AI_EDGE</RouterLink>
        terlebih dahulu.
      </p>
    </UiCard>
    <p v-if="errorMessage" class="st-alert st-alert--error" role="alert">{{ errorMessage }}</p>
    <UiButton
      v-if="errorMessage && !previewToken && previewBaseUrl && !isStarting"
      variant="secondary"
      type="button"
      data-testid="preview-initial-retry"
      @click="retryInitialPreview"
    >
      Coba sambungkan lagi
    </UiButton>

    <div class="camera-preview-view__layout">
      <figure class="camera-preview-view__frame">
        <CameraFrame
          :faces="cameraFeedLive ? activeCameraFaces : []"
          :image-width="previewFrameWidth"
          :image-height="previewFrameHeight"
          label="Wajah terdeteksi"
          fit="contain"
        >
          <img
            v-if="cameraRunning && transport === 'stream' && streamUrl"
            ref="previewImage"
            :src="streamUrl"
            crossorigin="anonymous"
            class="camera-frame__media"
            :class="{ 'camera-preview-view__stale-frame': frameStale }"
            :alt="
              frameStale
                ? 'Frame terakhir, bukan video langsung'
                : 'Preview langsung kamera presensi'
            "
            data-testid="preview-stream-img"
            @load="onStreamLoad"
            @error="onStreamError"
          />
          <img
            v-else-if="cameraRunning && transport === 'poll' && frameUrl"
            ref="previewImage"
            :src="frameUrl"
            class="camera-frame__media"
            :class="{ 'camera-preview-view__stale-frame': frameStale }"
            :alt="
              frameStale
                ? 'Frame terakhir, bukan video langsung'
                : 'Preview langsung kamera presensi'
            "
          />
          <div
            v-if="cameraFeedLive"
            class="camera-preview-view__guidance"
            :class="`is-${cameraObservation?.state ?? 'pending'}`"
            role="status"
          >
            <strong>{{ cameraObservationLabel }}</strong>
            <span>{{ cameraFrameMessage }}</span>
          </div>
          <div
            v-else-if="!cameraRunning"
            class="camera-frame__placeholder camera-preview-view__placeholder"
            role="status"
            data-testid="preview-camera-placeholder"
          >
            <strong>{{ placeholderTitle }}</strong>
            <p>{{ previewPlaceholderMessage }}</p>
          </div>
        </CameraFrame>
        <p
          v-if="frameStale"
          class="st-table__muted"
          role="status"
          data-testid="preview-stale-warning"
        >
          <UiBadge tone="late">{{
            statusSignalLost
              ? 'Status kamera terputus'
              : frameAgeLabel
                ? 'Frame beku'
                : 'Belum ada frame baru'
          }}</UiBadge>
          <span v-if="statusSignalLost">Tampilan ini belum terverifikasi langsung.</span>
          <span v-else-if="frameAgeLabel"
            >Frame terakhir {{ frameAgeLabel }} lalu. Menunggu video.</span
          >
          <span v-else>Menunggu frame kamera. Tampilan ini belum langsung.</span>
        </p>
        <div v-if="cameraFeedLive && faceMesh.state.value === 'unavailable'">
          <p class="st-table__muted" role="status" data-testid="preview-mesh-unavailable">
            <strong>Garis bantu wajah tidak tersedia.</strong>
            {{ faceMesh.errorMessage.value }}
            Status presensi tidak berubah.
          </p>
          <UiButton size="sm" variant="secondary" type="button" @click="faceMesh.retry">
            Coba ulang garis bantu
          </UiButton>
        </div>
        <figcaption>Halaman pratinjau ini tidak menyimpan video.</figcaption>
      </figure>

      <aside
        class="camera-preview-view__identity"
        :class="identityPanelClass"
        aria-label="Status pengenalan siswa"
      >
        <p class="master-data__eyebrow">
          {{
            recentAttendanceResult?.decision === 'recorded' ||
            recentAttendanceResult?.decision === 'already_recorded'
              ? 'Hasil terakhir'
              : 'Status presensi'
          }}
        </p>
        <h3>{{ identityTitle }}</h3>
        <span v-if="identityMatched" class="camera-preview-view__match-badge" role="status">
          <span aria-hidden="true">✓</span>
          {{ attendanceBadgeMessage }}
        </span>
        <p v-if="!sessionRequired">{{ identityDisplayMessage }}</p>
        <div
          v-if="sessionRequired"
          class="camera-preview-view__next-step"
          role="status"
          data-testid="preview-session-required"
        >
          <span>Langkah selanjutnya</span>
          <strong>Buka sesi untuk memeriksa identitas</strong>
          <p>
            Pilih jadwal dan kelas yang benar. Pengenalan hanya memeriksa acuan wajah siswa dalam
            daftar sesi aktif.
          </p>
          <RouterLink
            v-if="!isFullscreen"
            class="button button--primary camera-preview-view__settings-link"
            to="/app/sessions"
          >
            Buka sesi presensi
          </RouterLink>
        </div>
        <div
          v-if="diagnosticCandidate && !sessionRequired"
          class="camera-preview-view__candidate"
          role="status"
          aria-live="polite"
        >
          <span>Nama kandidat · menunggu konfirmasi</span>
          <strong>{{ diagnosticCandidate.display_name }}</strong>
          <b>{{ diagnosticCandidate.class_name || 'Kelas tidak tersedia' }}</b>
          <small>Presensi baru tercatat setelah hasil dikonfirmasi server.</small>
        </div>
        <div
          v-else-if="unmatchedObservedFace && !identityMatched"
          class="camera-preview-view__candidate-empty"
          role="status"
          data-testid="preview-unmatched-face"
        >
          <strong>Belum menemukan kecocokan</strong>
          <small v-if="previewStatus?.recognition_state === 'waiting_for_calibration'">
            Minta admin menyiapkan pengenalan AI sebelum mencoba lagi.
          </small>
          <small
            v-else-if="
              previewStatus?.recognition_state === 'rejected' ||
              previewStatus?.recognition_state === 'retry_frontal'
            "
          >
            Pastikan wajah terlihat jelas dan siswa tercantum di kelas pada sesi ini.
          </small>
          <small v-else>{{ recognitionMessage }}</small>
        </div>
        <div
          v-else-if="previewStatus?.recognition_state === 'preview_only' && !sessionRequired"
          class="camera-preview-view__candidate-empty"
          role="status"
        >
          <strong>Mencari kecocokan</strong>
          <small v-if="cameraObservation?.state !== 'ready'">
            {{ cameraObservation?.message ?? 'Menunggu satu wajah dengan kualitas yang cukup.' }}
          </small>
          <small v-else> Hadapkan wajah ke kamera dan tahan sebentar. </small>
        </div>
        <RouterLink
          v-if="auth.account?.roles.includes('ADMIN') && !isFullscreen"
          class="button button--secondary camera-preview-view__settings-link"
          to="/app/ai-setup"
        >
          Atur kualitas &amp; pengenalan
        </RouterLink>
        <dl v-if="!sessionRequired">
          <div>
            <dt>Sesi praktikum</dt>
            <dd>
              {{
                previewStatus
                  ? previewStatus.session_active
                    ? 'Aktif'
                    : 'Belum aktif'
                  : 'Status belum tersedia'
              }}
            </dd>
          </div>
          <div>
            <dt>Kondisi kamera</dt>
            <dd>
              {{
                previewStatus
                  ? previewStatus.camera_open
                    ? 'Terhubung'
                    : 'Tidak terhubung'
                  : 'Status belum tersedia'
              }}
            </dd>
          </div>
        </dl>
        <p v-if="previewStatus?.session_active" class="camera-preview-view__privacy">
          Presensi tercatat setelah server mengonfirmasi hasil.
        </p>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.camera-preview-view__stale-frame {
  opacity: 0.4;
}
</style>
