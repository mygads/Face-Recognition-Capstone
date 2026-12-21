<script setup lang="ts">
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { RouterLink } from 'vue-router'
import CameraFrame from '../components/CameraFrame.vue'
import { useFaceLandmarks, warmWebCameraAssets } from '../composables/useFaceLandmarks'
import { UiBadge, UiButton, UiInput } from '../components/ui'
import { shortDisplayName } from '../utils/displayName'
import {
  agentHintUrl as buildAgentHintUrl,
  agentStreamUrl as buildAgentStreamUrl,
  captureKioskStreamTokenFromQuery,
} from '../utils/agentPreview'
import { timeFormatterFor } from '../utils/dateFormat'
import { FACE_MESH_TESSELLATION } from '../utils/faceMeshTopology'
import {
  ApiError,
  getKioskDisplay,
  getPublicDisplay,
  kioskDisplayStreamPath,
  kioskDisplayStreamUrl,
  listPublicKioskScreens,
  listPublicLaboratories,
  openKioskDisplaySession,
  openPublicDisplaySession,
  publicDisplayStreamPath,
  publicDisplayStreamUrl,
  rotateKioskDisplaySession,
  rotatePublicDisplaySession,
  streamDisplayUpdates,
  type KioskDisplaySnapshot,
  type KioskLiveSpotlight,
  type KioskLiveUpdate,
  type PublicDisplay,
  type PublicKioskOption,
  type PublicLaboratory,
} from '../api/client'

const props = withDefaults(defineProps<{ browserMode?: boolean }>(), { browserMode: false })
const BrowserKiosk = defineAsyncComponent(() => import('./BrowserCaptureView.vue'))
const DISPLAY_SESSION_STORAGE_KEY = 'presensi.display_session.v1'

interface PersistedDisplaySession {
  token: string
  captureToken?: string
  laboratoryId: string
  deviceId: string
  expiresAt: number
}

function readPersistedDisplaySession(): PersistedDisplaySession | null {
  try {
    const raw = window.sessionStorage.getItem(DISPLAY_SESSION_STORAGE_KEY)
    if (!raw) return null
    const value = JSON.parse(raw) as Partial<PersistedDisplaySession>
    if (
      typeof value.token !== 'string' ||
      value.token.length < 16 ||
      typeof value.laboratoryId !== 'string' ||
      typeof value.deviceId !== 'string' ||
      typeof value.expiresAt !== 'number' ||
      value.expiresAt <= Date.now()
    ) {
      window.sessionStorage.removeItem(DISPLAY_SESSION_STORAGE_KEY)
      return null
    }
    return value as PersistedDisplaySession
  } catch {
    return null
  }
}

const storedSession = readPersistedDisplaySession()
const restoredSession = props.browserMode && storedSession?.deviceId ? null : storedSession
const captureGrant = ref(
  props.browserMode && typeof restoredSession?.captureToken === 'string'
    ? restoredSession.captureToken
    : '',
)

function persistDisplaySession(token: string, expiresInSeconds: number | undefined): void {
  if (!expiresInSeconds || expiresInSeconds <= 0) return
  try {
    window.sessionStorage.setItem(
      DISPLAY_SESSION_STORAGE_KEY,
      JSON.stringify({
        token,
        ...(props.browserMode && captureGrant.value ? { captureToken: captureGrant.value } : {}),
        laboratoryId: labId.value,
        deviceId: deviceId.value,
        expiresAt: Date.now() + expiresInSeconds * 1000,
      } satisfies PersistedDisplaySession),
    )
  } catch {
    // Browser storage may be disabled; the current page session still works.
  }
}

function clearPersistedDisplaySession(): void {
  try {
    window.sessionStorage.removeItem(DISPLAY_SESSION_STORAGE_KEY)
  } catch {
    // Ignore unavailable browser storage.
  }
}

const labs = ref<PublicLaboratory[]>([])
const kiosks = ref<PublicKioskOption[]>([])
const labId = ref(restoredSession?.laboratoryId ?? '')
const deviceId = ref(restoredSession?.deviceId ?? '')
const pin = ref('')
const display = ref<PublicDisplay | null>(null)
const live = ref<KioskLiveUpdate | null>(null)
const spotlight = ref<KioskLiveSpotlight | null>(null)
const receiptName = computed(() => {
  const receipt = spotlight.value
  if (!receipt) return ''
  return deviceId.value && receipt.student_number
    ? receipt.full_name
    : shortDisplayName(receipt.full_name)
})
const receiptDateTime = computed(() => {
  const value = spotlight.value?.attendance_at ?? spotlight.value?.recorded_at
  if (!value) return '-'
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return '-'
  return (
    new Intl.DateTimeFormat('id-ID', {
      timeZone: 'Asia/Jakarta',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    }).format(date) + ' WIB'
  )
})

const SPOTLIGHT_WINDOW_MS = 4000
let spotlightTimer: ReturnType<typeof setTimeout> | undefined
let spotlightSessionId: string | null = null
let latestSpotlightAt = Number.NEGATIVE_INFINITY

function clearSpotlight(): void {
  clearTimeout(spotlightTimer)
  spotlightTimer = undefined
  spotlight.value = null
}

function updateSpotlight(update: KioskLiveUpdate | null): void {
  const sessionId = update?.session_id ?? null
  if (sessionId !== spotlightSessionId) {
    latestSpotlightAt = Number.NEGATIVE_INFINITY
    spotlightSessionId = sessionId
    clearSpotlight()
  }
  const candidate = update?.spotlight
  if (
    !sessionId ||
    (update?.status !== 'active' && update?.status !== 'manual_override') ||
    !candidate ||
    (candidate.status !== 'present' && candidate.status !== 'late')
  ) {
    clearSpotlight()
    return
  }
  const isRepeat = candidate.already_recorded === true
  if (isRepeat && (!deviceId.value || !candidate.recognition_event_id)) {
    clearSpotlight()
    return
  }
  const shownAt = Date.parse((isRepeat ? candidate.observed_at : candidate.recorded_at) ?? '')
  const age = Date.parse(update.server_time) - shownAt
  if (!Number.isFinite(age) || age < 0) {
    clearSpotlight()
    return
  }
  // A repeated SSE/poll snapshot must not extend the same receipt, even
  // after the timer expired. Keep only the newest timestamp for this session.
  if (shownAt <= latestSpotlightAt) return
  latestSpotlightAt = shownAt
  clearSpotlight()
  if (age >= SPOTLIGHT_WINDOW_MS) return
  spotlight.value = candidate
  spotlightTimer = setTimeout(clearSpotlight, SPOTLIGHT_WINDOW_MS - age)
}

watch(live, updateSpotlight, { flush: 'sync' })
const displayToken = ref(restoredSession?.token ?? '')
const displayRoot = ref<HTMLElement | null>(null)
const error = ref<string | null>(null)
const fullscreenError = ref<string | null>(null)
const isLoadingLabs = ref(false)
const isLoadingKiosks = ref(false)
const labsError = ref(false)
const kiosksError = ref(false)
const loadedKioskLabId = ref('')
const isLoadingDisplay = ref(false)
const hasVerifiedSelection = computed(
  () =>
    !isLoadingLabs.value &&
    !isLoadingKiosks.value &&
    !labsError.value &&
    !kiosksError.value &&
    labs.value.some((lab) => lab.id === labId.value) &&
    loadedKioskLabId.value === labId.value &&
    (!deviceId.value || kiosks.value.some((kiosk) => kiosk.device_id === deviceId.value)),
)
const displayBoard = ref<HTMLElement | null>(null)
const isRestoringDisplay = ref(Boolean(restoredSession))
const isLoadingRestore = ref(false)
const restoreUnavailable = ref(false)
const isFullscreen = ref(false)
const streamState = ref<'off' | 'sse' | 'polling'>('off')
const cameraState = ref<'idle' | 'starting' | 'active' | 'unavailable' | 'insecure'>('idle')
const localCameraError = ref('')
const localFrameSize = ref({ width: 1280, height: 720 })
const agentStreamState = ref<'idle' | 'live' | 'failed'>('idle')
let initializingDisplay = true
let disposed = false
let kioskOptionsVersion = 0
// Upaya koneksi ulang stream MJPEG kios (cache-buster `retry=N` memaksa
// <img> request ulang). 503 awal = buffer JPEG agent belum ada, bukan kamera
// mati: tanpa retry, kios gagal permanen saat dibuka sebelum frame pertama.
const agentStreamAttempt = ref(0)
let agentStreamRetryTimer: ReturnType<typeof setTimeout> | undefined
const AGENT_STREAM_RETRY_BASE_MS = 1000
const AGENT_STREAM_RETRY_MAX_MS = 15000
function clearAgentStreamRetry(): void {
  if (agentStreamRetryTimer) {
    clearTimeout(agentStreamRetryTimer)
    agentStreamRetryTimer = undefined
  }
}
const showBrowserCamera = ref(false)
// Resolusi natural frame MJPEG (default = operasi 640x480); dikoreksi saat
// frame pertama termuat agar overlay mesh selaras dengan gambar object-fit contain.
const agentFrameSize = ref({ width: 640, height: 480 })
const agentImage = ref<HTMLImageElement | null>(null)
const agentHint = ref<AgentHint | null>(null)
// Kesegaran hint: poll gagal >3 dtk berarti agent tak menjawab (frame <img>
// bisa beku menampilkan gambar lama) -> tandai stale, jangan percaya gambar.
const hintFresh = ref(false)
const guideHintSessionId = ref<string | null>(null)
let hintFreshWatchdog: ReturnType<typeof setTimeout> | undefined
const HINT_FRESH_WINDOW_MS = 3000
const agentCameraDown = computed(
  () => agentHint.value !== null && agentHint.value.camera_open === false,
)
const agentVideoStale = computed(
  () =>
    agentHint.value?.frame_fresh === false ||
    (agentStreamState.value === 'live' && !hintFresh.value),
)
const agentVideoVisible = computed(
  () =>
    !props.browserMode &&
    agentStreamState.value !== 'failed' &&
    !agentCameraDown.value &&
    !agentDeviceMismatch.value &&
    !agentPairingUnverified.value,
)
function onAgentStreamLoad(event: Event): void {
  if (event.currentTarget !== agentImage.value || !agentVideoVisible.value) return
  agentStreamState.value = 'live'
  if (showBrowserCamera.value) {
    showBrowserCamera.value = false
    stopLocalCamera()
  }
  // Frame tersedia kembali: reset hitungan retry agar error berikutnya
  // mulai dari backoff awal, bukan dari jeda maksimum.
  agentStreamAttempt.value = 0
  clearAgentStreamRetry()
  const img = agentImage.value
  if (img && img.naturalWidth > 0 && img.naturalHeight > 0) {
    agentFrameSize.value = { width: img.naturalWidth, height: img.naturalHeight }
  }
}
const agentFaces = computed(() => {
  if (!agentDetectionAvailable.value) return []
  return agentHint.value?.faces ?? []
})
const localVideo = ref<HTMLVideoElement | null>(null)
const browserCameraLabel = computed(() => {
  switch (cameraState.value) {
    case 'active':
      return 'Kamera perangkat aktif'
    case 'starting':
      return 'Membuka kamera...'
    case 'unavailable':
    case 'insecure':
      return 'Kamera tidak tersedia'
    default:
      return 'Kamera belum aktif'
  }
})
const browserSessionActive = computed(
  () =>
    Boolean(live.value?.session_id) &&
    ['active', 'manual_override'].includes(live.value?.status ?? ''),
)
let pollTimer: ReturnType<typeof setInterval> | undefined
let activePoll: symbol | null = null
let transportGeneration = 0
let streamReconnectTimer: ReturnType<typeof setTimeout> | undefined
let streamWatchdogTimer: ReturnType<typeof setTimeout> | undefined
let streamReconnectAttempts = 0
let restoreRequest: AbortController | null = null
let restoreRetryTimer: ReturnType<typeof setTimeout> | undefined
let restoreExpiryTimer: ReturnType<typeof setTimeout> | undefined
let restoreRetryAttempts = 0
let rotationTimer: ReturnType<typeof setTimeout> | undefined
let rotationExpiryTimer: ReturnType<typeof setTimeout> | undefined
let rotationRequest: AbortController | null = null
let rotationExpiresAt = 0
let rotationRetryAttempts = 0
let eventSource: EventSource | null = null
let fetchAbort: AbortController | null = null
const SNAPSHOT_POLL_MS = 5000
const SSE_RECONNECT_BASE_MS = 5000
const SSE_RECONNECT_MAX_MS = 60_000
const SSE_HANDSHAKE_TIMEOUT_MS = 8000
const SSE_IDLE_TIMEOUT_MS = 40_000
const RESTORE_RETRY_BASE_MS = 5000
const RESTORE_RETRY_MAX_MS = 30_000
const ROTATION_RETRY_BASE_MS = 5000
const ROTATION_RETRY_MAX_MS = 60_000
let localStream: MediaStream | null = null
let localCameraGeneration = 0
const ROTATE_AHEAD_SECONDS = 1800
const schoolLogoUrl = '/logo-sekolah.png'

// Sinyal generik dari agent di PC kiosk yang sama (tanpa identitas):
// wajah terlihat / kirim menunggu konfirmasi. Best-effort; SSE tetap
// sumber kebenaran hasil. Gagal fetch = indikator disembunyikan diam-diam.
// Token stream kios opsional (diset operator sekali via ?stream_token= lalu
// disimpan di localStorage; backend default kosong = loopback-only).
const agentStreamToken = ref('')
const agentHintUrl = computed(() => buildAgentHintUrl(agentStreamToken.value))
const agentStreamSrc = computed(() => {
  const base = buildAgentStreamUrl(agentStreamToken.value)
  if (agentStreamAttempt.value <= 0) return base
  const sep = base.includes('?') ? '&' : '?'
  return `${base}${sep}retry=${agentStreamAttempt.value}`
})
function onAgentStreamError(): void {
  agentStreamState.value = 'failed'
  if (!live.value) return
  // Reconnect otomatis berjadwal: kembali ke 'idle' agar <img> dipasang ulang
  // dengan URL berbeda (cache-buster). Backoff 1s,2s,4s,8s lalu 15s, tanpa
  // batas upaya karena kios berjalan seharian; dibersihkan saat sesi berhenti.
  clearAgentStreamRetry()
  const attempt = agentStreamAttempt.value + 1
  const backoff = Math.min(
    AGENT_STREAM_RETRY_BASE_MS * 2 ** Math.min(attempt - 1, 4),
    AGENT_STREAM_RETRY_MAX_MS,
  )
  agentStreamRetryTimer = setTimeout(() => {
    agentStreamAttempt.value = attempt
    agentStreamState.value = 'idle'
  }, backoff)
}
function loadKioskStreamToken(): void {
  agentStreamToken.value = captureKioskStreamTokenFromQuery()
}

type AgentHintFace = {
  x: number
  y: number
  width: number
  height: number
  acceptable?: boolean | null
  role?: 'primary' | 'background' | 'ambiguous' | null
  [key: string]: unknown
}

interface AgentHint {
  device_id: string | null
  session_active: boolean
  camera_open: boolean
  frame_fresh?: boolean
  observation_fresh?: boolean
  recognition_state: string | null
  recognition_reason_code: string | null
  face_present: boolean
  face_count: number
  faces: AgentHintFace[]
  attendance_result: string | null
}
// Verifikasi pairing (fail-closed): layar kios (deviceId) hanya menampilkan
// video setelah hint loopback membawa identitas agent lokal yang cocok.
// - device_id berbeda -> mismatch: video disembunyikan + kesalahan konfigurasi
//   (bukan video kamera lain yang menyesatkan).
// - hint belum segar / tanpa device_id padahal kios dipasangkan -> unverified:
//   video disembunyikan sampai identitas terverifikasi.
// - tanpa deviceId terpilih (layar rekap / belum memilih kamera) -> tidak ada
//   target pairing; video mengikuti perilaku lama (loopback PC yang sama).
const agentDeviceMismatch = computed(() => {
  if (!deviceId.value) return false
  const hinted = agentHint.value?.device_id
  if (typeof hinted !== 'string' || !hinted) return false
  return hinted.toLowerCase() !== deviceId.value.toLowerCase()
})
const agentPairingUnverified = computed(() => {
  // Hanya untuk kios yang dipasangkan eksplisit ke device. Layar rekap tanpa
  // device terpilih (mode lama) mempertahankan perilaku sebelumnya.
  if (!deviceId.value) return false
  if (!hintFresh.value) return true
  const hinted = agentHint.value?.device_id
  return typeof hinted !== 'string' || !hinted
})
// The attendance indicator still uses only the camera agent's signal.
const kioskFrameSize = computed(() =>
  showBrowserCamera.value && localFrameSize.value.width > 0 && localFrameSize.value.height > 0
    ? localFrameSize.value
    : agentFrameSize.value,
)
const agentDetectionAvailable = computed(
  () =>
    Boolean(live.value?.session_id) &&
    agentHint.value?.session_active === true &&
    agentHint.value?.observation_fresh !== false &&
    hintFresh.value &&
    agentVideoVisible.value &&
    !agentVideoStale.value,
)
const kioskFaceCount = computed(() =>
  agentDetectionAvailable.value
    ? Math.max(agentHint.value?.face_count ?? 0, agentFaces.value.length)
    : 0,
)
const kioskFaceLabel = computed(() => {
  if (!live.value?.session_id) return 'Menunggu sesi'
  if (!agentDetectionAvailable.value) return 'Status wajah belum tersedia'
  if (kioskFaceCount.value > 1) return `${kioskFaceCount.value} wajah`
  return kioskFaceCount.value === 1 ? '1 wajah' : 'Belum ada wajah'
})
const kioskFaces = computed(() => {
  const face = agentFaces.value[0]
  if (
    !face ||
    kioskFaceCount.value !== 1 ||
    face.role === 'ambiguous' ||
    face.role === 'background' ||
    ![face.x, face.y, face.width, face.height].every(Number.isFinite) ||
    face.width <= 0 ||
    face.height <= 0
  ) {
    return []
  }
  // Always retain the coarse guide, including when the optional visual worker fails.
  const { x, y, width, height, acceptable } = face
  return [{ x, y, width, height, acceptable }]
})
// Optional display-only mesh from the already visible frame. Do not read new
// camera sources, use worker output for attendance, or retain it across sessions.
const kioskLandmarksRequested = ref(true)
const kioskLandmarksAvailable = computed(
  () =>
    Boolean(deviceId.value) &&
    live.value?.status === 'active' &&
    guideHintSessionId.value === live.value.session_id &&
    agentStreamState.value === 'live' &&
    agentHint.value?.frame_fresh === true &&
    agentHint.value.observation_fresh === true &&
    agentDetectionAvailable.value,
)
const kioskLandmarksEnabled = computed(
  () =>
    kioskLandmarksRequested.value && kioskLandmarksAvailable.value && kioskFaces.value.length === 1,
)
const visualSource = computed(() => (props.browserMode ? localVideo.value : agentImage.value))
const visualEnabled = computed(() =>
  props.browserMode ? cameraState.value === 'active' : kioskLandmarksEnabled.value,
)
const kioskLandmarks = useFaceLandmarks(visualSource, visualEnabled, { frameIntervalMs: 250 })
const browserGuide = computed(() => {
  if (cameraState.value !== 'active') return ''
  if (kioskLandmarks.state.value === 'loading') return 'Menyiapkan panduan wajah...'
  if (kioskLandmarks.state.value === 'unavailable') return 'Panduan wajah belum tersedia.'
  const count = kioskLandmarks.faces.value.length
  if (count > 1) return 'Satu orang di depan kamera.'
  if (!count) return 'Posisikan wajah di tengah.'
  return 'Wajah terdeteksi. Tahan posisi sejenak.'
})
watch(
  () => live.value?.session_id,
  () => {
    kioskLandmarksRequested.value = true
  },
  { flush: 'sync' },
)
const KIOSK_LANDMARK_COUNT = 478
const kioskLandmarkDots = computed(() => {
  const [coarse] = kioskFaces.value
  const [visualFace] = kioskLandmarks.faces.value
  if (
    !kioskLandmarksEnabled.value ||
    !coarse ||
    !visualFace ||
    kioskLandmarks.faces.value.length !== 1
  ) {
    return []
  }
  // YuNet and MediaPipe detect independently; never put another face's
  // points on the single eligible face reported by the paired agent.
  const overlapWidth = Math.max(
    0,
    Math.min(coarse.x + coarse.width, visualFace.x + visualFace.width) -
      Math.max(coarse.x, visualFace.x),
  )
  const overlapHeight = Math.max(
    0,
    Math.min(coarse.y + coarse.height, visualFace.y + visualFace.height) -
      Math.max(coarse.y, visualFace.y),
  )
  const intersection = overlapWidth * overlapHeight
  const union = coarse.width * coarse.height + visualFace.width * visualFace.height - intersection
  if (!Number.isFinite(union) || union <= 0 || intersection / union < 0.25) return []

  const width = agentFrameSize.value.width
  const height = agentFrameSize.value.height
  const dots = visualFace.landmarks
  if (!dots || dots.length !== KIOSK_LANDMARK_COUNT) return []
  if (
    dots.some(
      (point) =>
        !point ||
        !Number.isFinite(point[0]) ||
        !Number.isFinite(point[1]) ||
        point[0] < 0 ||
        point[0] > 1 ||
        point[1] < 0 ||
        point[1] > 1,
    )
  ) {
    return []
  }
  return dots.map((point) => ({ x: point[0] * width, y: point[1] * height }))
})
const kioskMeshPath = computed(() => {
  const points = kioskLandmarkDots.value
  if (points.length !== KIOSK_LANDMARK_COUNT) return ''
  let path = ''
  for (let i = 0; i < FACE_MESH_TESSELLATION.length; i += 2) {
    const a = points[FACE_MESH_TESSELLATION[i]]
    const b = points[FACE_MESH_TESSELLATION[i + 1]]
    if (a && b) path += `M${a.x.toFixed(2)} ${a.y.toFixed(2)}L${b.x.toFixed(2)} ${b.y.toFixed(2)}`
  }
  return path
})
const kioskLandmarkStatus = computed(() => {
  if (!deviceId.value) return 'Pilih layar yang dipasangkan ke kamera lab untuk menampilkan titik.'
  if (live.value?.status !== 'active') return 'Titik tersedia saat sesi presensi aktif.'
  if (!kioskLandmarksRequested.value) return 'Titik panduan dimatikan untuk sesi ini.'
  if (agentDeviceMismatch.value) return 'Titik tidak tersedia: kamera tidak sesuai dengan layar.'
  if (agentPairingUnverified.value) return 'Menunggu verifikasi kamera yang dipasangkan.'
  if (!agentVideoVisible.value || agentVideoStale.value || agentStreamState.value !== 'live') {
    return 'Menunggu video kamera agent yang aktif.'
  }
  if (!kioskLandmarksAvailable.value) return 'Menunggu sinyal wajah terbaru dari agent.'
  if (kioskFaces.value.length !== 1) return 'Berdiri sendiri dan hadapkan wajah ke kamera.'
  if (kioskLandmarks.state.value === 'unavailable') {
    return 'Titik tidak tersedia. Bingkai kamera tetap digunakan.'
  }
  if (kioskLandmarks.state.value !== 'ready') return 'Memuat panduan wajah…'
  if (kioskLandmarkDots.value.length === 0) return 'Posisikan wajah di tengah bingkai.'
  return null
})
const agentLargestOk = computed(() => kioskFaces.value.some((face) => face.acceptable === true))
const ambiguousFaceSelection = computed(() =>
  agentFaces.value.some((face) => face.role === 'ambiguous'),
)
const hasForegroundAndBackground = computed(
  () =>
    agentFaces.value.some((face) => face.role === 'primary') &&
    agentFaces.value.some((face) => face.role === 'background'),
)
let hintTimer: ReturnType<typeof setInterval> | undefined
let hintAbort: AbortController | null = null

async function pollAgentHint(): Promise<void> {
  if (props.browserMode) return
  const sessionId = live.value?.session_id
  if (!sessionId) {
    guideHintSessionId.value = null
    agentHint.value = null
    return
  }
  hintAbort?.abort()
  const controller = new AbortController()
  hintAbort = controller
  const timer = setTimeout(() => controller.abort(), 900)
  try {
    const response = await fetch(agentHintUrl.value, {
      cache: 'no-store',
      signal: controller.signal,
    })
    if (!response.ok) throw new Error('hint tidak tersedia')
    const data = (await response.json()) as Partial<AgentHint>
    if (
      hintAbort !== controller ||
      controller.signal.aborted ||
      live.value?.session_id !== sessionId
    ) {
      return
    }
    guideHintSessionId.value = sessionId
    hintFresh.value = true
    clearHintFreshWatchdog()
    hintFreshWatchdog = setTimeout(() => {
      hintFresh.value = false
    }, HINT_FRESH_WINDOW_MS)
    const rawFaces = Array.isArray(data.faces) ? data.faces.slice(0, 5) : []
    agentHint.value = {
      device_id: typeof data.device_id === 'string' ? data.device_id : null,
      session_active: data.session_active === true,
      camera_open: data.camera_open === true,
      frame_fresh: typeof data.frame_fresh === 'boolean' ? data.frame_fresh : undefined,
      observation_fresh:
        typeof data.observation_fresh === 'boolean' ? data.observation_fresh : undefined,
      recognition_state: typeof data.recognition_state === 'string' ? data.recognition_state : null,
      recognition_reason_code:
        typeof data.recognition_reason_code === 'string' ? data.recognition_reason_code : null,
      face_present: data.face_present === true,
      face_count: typeof data.face_count === 'number' ? data.face_count : 0,
      faces: rawFaces.filter(
        (face): face is AgentHintFace =>
          typeof face === 'object' &&
          face !== null &&
          typeof (face as AgentHintFace).x === 'number',
      ),
      attendance_result: typeof data.attendance_result === 'string' ? data.attendance_result : null,
    }
  } catch {
    // Pertahankan pasangan perangkat terakhir; watchdog menandai status basi
    // meski permintaan berikutnya macet dan tidak pernah masuk blok ini.
  } finally {
    clearTimeout(timer)
  }
}

function clearHintFreshWatchdog(): void {
  if (hintFreshWatchdog !== undefined) clearTimeout(hintFreshWatchdog)
  hintFreshWatchdog = undefined
}

function startHintPolling(): void {
  stopHintPolling()
  if (props.browserMode) return
  void pollAgentHint()
  hintTimer = setInterval(() => void pollAgentHint(), 1000)
}

function stopHintPolling(): void {
  if (hintTimer) clearInterval(hintTimer)
  hintTimer = undefined
  hintAbort?.abort()
  hintAbort = null
  clearHintFreshWatchdog()
  hintFresh.value = false
  guideHintSessionId.value = null
  agentHint.value = null
}

const STATUS_GUIDE = [
  { key: 'waiting', label: 'Menunggu', hint: 'Silakan berdiri di dalam bingkai' },
  {
    key: 'adjust',
    label: 'Perlu penyesuaian',
    hint: 'Hadapkan wajah / maju sedikit / satu orang dulu',
  },
  { key: 'processing', label: 'Memproses', hint: 'Sedang memeriksa…' },
  { key: 'present', label: 'Hadir ✓', hint: 'Presensi tercatat' },
  { key: 'late', label: 'Terlambat', hint: 'Badge TERLAMBAT + menit keterlambatan' },
  { key: 'duplicate', label: 'Sudah tercatat', hint: 'Anda sudah tercatat' },
  { key: 'retry', label: 'Coba ulang', hint: 'Wajah belum dapat dipastikan' },
  { key: 'unready', label: 'Belum dibuka', hint: 'Presensi belum dibuka. Tunggu petugas' },
] as const

function formatError(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Layar tidak dapat dimuat.'
}

function expireDisplaySession(): void {
  stopLive()
  clearPersistedDisplaySession()
  displayToken.value = ''
  captureGrant.value = ''
  display.value = null
  live.value = null
  error.value =
    'Sesi layar perlu diaktifkan kembali. Minta petugas memasukkan PIN untuk melanjutkan.'
}

async function loadLabs(preserveSelection = false): Promise<void> {
  if (isLoadingLabs.value || disposed) return
  isLoadingLabs.value = true
  labsError.value = false
  try {
    const result = await listPublicLaboratories()
    if (disposed) return
    labs.value = result
    if (!preserveSelection && !result.some((lab) => lab.id === labId.value)) {
      labId.value = result[0]?.id ?? ''
    }
  } catch {
    if (!disposed) labsError.value = true
  } finally {
    if (!disposed) isLoadingLabs.value = false
  }
}

async function loadKiosks(preserveSelection = false): Promise<void> {
  const lab = labId.value
  const version = ++kioskOptionsVersion
  const isCurrent = () => !disposed && version === kioskOptionsVersion && labId.value === lab
  kiosks.value = []
  kiosksError.value = false
  loadedKioskLabId.value = ''
  isLoadingKiosks.value = Boolean(lab)
  if (!lab) {
    if (!preserveSelection) deviceId.value = ''
    return
  }
  if (props.browserMode) {
    deviceId.value = ''
    loadedKioskLabId.value = lab
    isLoadingKiosks.value = false
    return
  }
  try {
    const result = await listPublicKioskScreens(lab)
    if (!isCurrent()) return
    kiosks.value = result
    loadedKioskLabId.value = lab
    if (!preserveSelection) deviceId.value = result.length === 1 ? result[0].device_id : ''
  } catch {
    if (!isCurrent()) return
    kiosksError.value = true
    if (!preserveSelection) deviceId.value = ''
  } finally {
    if (isCurrent()) isLoadingKiosks.value = false
  }
}

async function retryLabs(): Promise<void> {
  if (isLoadingLabs.value || disposed) return
  const previous = labId.value
  await loadLabs()
  // A changed lab is handled by the watcher below. A successful retry
  // for the same lab must still verify its screen list.
  if (!disposed && !labsError.value && previous === labId.value && labId.value) {
    await loadKiosks()
  }
}

async function initializeDisplay(): Promise<void> {
  if (!props.browserMode) loadKioskStreamToken()
  else if (storedSession?.deviceId) clearPersistedDisplaySession()
  await loadLabs(Boolean(restoredSession))
  if (disposed) return
  if (!labsError.value || restoredSession) await loadKiosks(Boolean(restoredSession))
  if (disposed) return
  initializingDisplay = false

  if (!restoredSession) return
  const remaining = restoredSession.expiresAt - Date.now()
  if (remaining <= 0) {
    expireDisplaySession()
    return
  }
  restoreExpiryTimer = setTimeout(expireDisplaySession, remaining)
  await restoreSnapshot()
}

function clearRestoreRetry(): void {
  if (restoreRetryTimer !== undefined) clearTimeout(restoreRetryTimer)
  restoreRetryTimer = undefined
}

function stopSnapshotRestore(): void {
  const controller = restoreRequest
  restoreRequest = null
  controller?.abort()
  clearRestoreRetry()
  if (restoreExpiryTimer !== undefined) clearTimeout(restoreExpiryTimer)
  restoreExpiryTimer = undefined
  isRestoringDisplay.value = false
  isLoadingRestore.value = false
  restoreUnavailable.value = false
}

async function restoreSnapshot(event?: MouseEvent): Promise<void> {
  const trigger = event?.currentTarget
  const session = restoredSession
  if (!session || !isRestoringDisplay.value || isLoadingRestore.value || disposed) return
  if (
    displayToken.value !== session.token ||
    deviceId.value !== session.deviceId ||
    labId.value !== session.laboratoryId
  ) {
    return
  }
  clearRestoreRetry()
  if (Date.now() >= session.expiresAt) {
    expireDisplaySession()
    return
  }
  const controller = new AbortController()
  restoreRequest = controller
  const isCurrent = () =>
    restoreRequest === controller &&
    !disposed &&
    isRestoringDisplay.value &&
    displayToken.value === session.token &&
    deviceId.value === session.deviceId &&
    labId.value === session.laboratoryId
  isLoadingRestore.value = true
  try {
    // A reconnect only reads the display identified by the saved token;
    // it never opens a new session or requests the original PIN.
    const snapshot = session.deviceId
      ? await getKioskDisplay(session.token, true, controller.signal)
      : await getPublicDisplay(session.token, true, controller.signal)
    if (!isCurrent()) return
    const remaining = session.expiresAt - Date.now()
    if (remaining <= 0) {
      expireDisplaySession()
      return
    }
    const keepKeyboardContext = trigger && document.activeElement === trigger
    restoreRequest = null
    stopSnapshotRestore()
    applyPollSnapshot(snapshot)
    error.value = null
    connectStream()
    scheduleRotation(remaining / 1000)
    if (keepKeyboardContext) {
      await nextTick()
      if (
        !disposed &&
        displayToken.value === session.token &&
        deviceId.value === session.deviceId &&
        labId.value === session.laboratoryId &&
        (document.activeElement === document.body || document.activeElement === trigger)
      ) {
        displayBoard.value?.focus()
      }
    }
  } catch (err) {
    if (!isCurrent()) return
    if (isDisplayAuthError(err) || Date.now() >= session.expiresAt) {
      expireDisplaySession()
      return
    }
    restoreUnavailable.value = true
    const delay = boundedDelay(RESTORE_RETRY_BASE_MS, RESTORE_RETRY_MAX_MS, restoreRetryAttempts++)
    restoreRetryTimer = setTimeout(() => void restoreSnapshot(), delay)
  } finally {
    if (restoreRequest === controller) {
      restoreRequest = null
      isLoadingRestore.value = false
    }
  }
}

function toLive(snapshot: KioskDisplaySnapshot): KioskLiveUpdate {
  const hasPairedSpotlight =
    Boolean(deviceId.value) &&
    typeof snapshot.server_time === 'string' &&
    snapshot.spotlight !== undefined
  const rows = snapshot.students ?? []
  const present = snapshot.present_count ?? rows.filter((r) => r.status === 'present').length
  const late = snapshot.late_count ?? rows.filter((r) => r.status === 'late').length
  const total = snapshot.total_roster ?? rows.length
  const latest = [...rows]
    .filter((r) => (r.status === 'present' || r.status === 'late') && r.recorded_at)
    .sort((a, b) => String(b.recorded_at).localeCompare(String(a.recorded_at)))[0]
  return {
    laboratory_id: snapshot.laboratory_id,
    laboratory_name: snapshot.laboratory_name,
    session_id: snapshot.session_id ?? null,
    subject: snapshot.subject ?? null,
    class_name: snapshot.class_name ?? null,
    status: snapshot.status ?? null,
    opened_at: snapshot.opened_at ?? null,
    present_count: present,
    late_count: late,
    waiting_count: Math.max(total - present - late, 0),
    total_roster: total,
    spotlight: deviceId.value
      ? hasPairedSpotlight
        ? (snapshot.spotlight ?? null)
        : null
      : latest
        ? {
            full_name: latest.full_name,
            status: latest.status,
            recorded_at: latest.recorded_at ?? null,
            recognition_event_id: null,
            source: null,
          }
        : null,
    grace_period_minutes: null,
    server_time: hasPairedSpotlight ? (snapshot.server_time ?? '') : new Date().toISOString(),
  }
}

function applyPollSnapshot(snapshot: KioskDisplaySnapshot): void {
  const summary = { ...snapshot, students: [] }
  delete summary.spotlight
  delete summary.server_time
  display.value = summary
  live.value = toLive(snapshot)
}

async function pollDisplaySnapshot(): Promise<void> {
  const token = displayToken.value
  const device = deviceId.value
  const lab = labId.value
  const generation = transportGeneration
  if (!token || activePoll !== null) return
  const poll = Symbol()
  activePoll = poll
  const isCurrent = () =>
    generation === transportGeneration &&
    token === displayToken.value &&
    device === deviceId.value &&
    lab === labId.value &&
    streamState.value === 'polling' &&
    activePoll === poll
  try {
    const snapshot = device ? await getKioskDisplay(token) : await getPublicDisplay(token)
    if (!isCurrent()) return
    applyPollSnapshot(snapshot)
    error.value = null
  } catch (err) {
    if (!isCurrent()) return
    if (isDisplayAuthError(err)) expireDisplaySession()
  } finally {
    if (activePoll === poll) activePoll = null
  }
}

function isDisplayAuthError(error: unknown): boolean {
  return error instanceof ApiError && [401, 403, 404].includes(error.status)
}

function clearSseWatchdog(): void {
  if (streamWatchdogTimer !== undefined) clearTimeout(streamWatchdogTimer)
  streamWatchdogTimer = undefined
}

function clearSseReconnect(): void {
  if (streamReconnectTimer !== undefined) clearTimeout(streamReconnectTimer)
  streamReconnectTimer = undefined
}

function stopPolling(): void {
  if (pollTimer !== undefined) clearInterval(pollTimer)
  pollTimer = undefined
  activePoll = null
}

function disconnectStream(): void {
  transportGeneration += 1
  clearSseReconnect()
  clearSseWatchdog()
  if (eventSource) {
    const source = eventSource
    eventSource = null
    source.close()
  }
  if (fetchAbort) {
    const controller = fetchAbort
    fetchAbort = null
    controller.abort()
  }
  stopPolling()
}

function supportsAuthenticatedStream(): boolean {
  return typeof ReadableStream !== 'undefined' && typeof fetch !== 'undefined'
}

function boundedDelay(baseMs: number, ceilingMs: number, attempts: number): number {
  return Math.min(baseMs * 2 ** Math.min(attempts, 8), ceilingMs)
}

function scheduleSseReconnect(): void {
  if (
    !supportsAuthenticatedStream() ||
    !displayToken.value ||
    fetchAbort ||
    streamReconnectTimer !== undefined
  ) {
    return
  }
  const generation = transportGeneration
  const delay = boundedDelay(SSE_RECONNECT_BASE_MS, SSE_RECONNECT_MAX_MS, streamReconnectAttempts++)
  streamReconnectTimer = setTimeout(() => {
    streamReconnectTimer = undefined
    if (generation !== transportGeneration || streamState.value !== 'polling') return
    connectAuthenticatedStream(true)
  }, delay)
}

function startPolling(): void {
  if (streamState.value !== 'polling' || pollTimer === undefined) {
    disconnectStream()
    streamState.value = 'polling'
    pollTimer = setInterval(() => void pollDisplaySnapshot(), SNAPSHOT_POLL_MS)
    startHintPolling()
  }
  scheduleSseReconnect()
}

function applySnapshotEvent(raw: string): boolean {
  try {
    const update = JSON.parse(raw) as KioskLiveUpdate
    if (
      !update ||
      typeof update !== 'object' ||
      typeof update.laboratory_id !== 'string' ||
      (update.session_id !== null && typeof update.session_id !== 'string')
    ) {
      return false
    }
    live.value = update
    // session_id bisa tiba lewat push pertama; segarkan hint generik.
    if (update.session_id) void pollAgentHint()
    if (display.value) {
      display.value = {
        ...display.value,
        laboratory_name: update.laboratory_name,
        session_id: update.session_id,
        subject: update.subject,
        class_name: update.class_name,
        status: update.status,
        opened_at: update.opened_at,
        students: [],
      }
    }
    error.value = null
    return true
  } catch {
    return false
  }
}

function connectEventSourceFallback(): void {
  // Fallback lawas: token di query URL (tercatat di riwayat/proxy).
  // Dipakai hanya bila fetch streaming tidak tersedia/gagal.
  try {
    const url = deviceId.value
      ? kioskDisplayStreamUrl(displayToken.value)
      : publicDisplayStreamUrl(displayToken.value)
    const src = new EventSource(url)
    eventSource = src
    streamState.value = 'sse'
    src.addEventListener('snapshot', (ev) => {
      if (eventSource === src) applySnapshotEvent((ev as MessageEvent).data)
    })
    src.onerror = () => {
      if (eventSource === src) startPolling()
    }
    startHintPolling()
  } catch {
    startPolling()
  }
}

function connectAuthenticatedStream(reconnecting: boolean): void {
  if (fetchAbort || !displayToken.value) return
  const path = deviceId.value ? kioskDisplayStreamPath() : publicDisplayStreamPath()
  const token = displayToken.value
  const device = deviceId.value
  const lab = labId.value
  const generation = transportGeneration
  const controller = new AbortController()
  fetchAbort = controller
  const isCurrent = () =>
    fetchAbort === controller &&
    !controller.signal.aborted &&
    generation === transportGeneration &&
    token === displayToken.value &&
    device === deviceId.value &&
    lab === labId.value
  if (!reconnecting) {
    streamState.value = 'sse'
    startHintPolling()
  }
  let established = false
  function armWatchdog(timeout: number): void {
    clearSseWatchdog()
    streamWatchdogTimer = setTimeout(() => {
      if (!isCurrent()) return
      fetchAbort = null
      streamWatchdogTimer = undefined
      controller.abort()
      startPolling()
    }, timeout)
  }
  // A ping proves a transport is alive, but is not an initial snapshot.
  armWatchdog(SSE_HANDSHAKE_TIMEOUT_MS)
  void streamDisplayUpdates(
    path,
    token,
    controller.signal,
    (event, data, done) => {
      if (!isCurrent()) return
      if (event === 'error' && data.includes('display_token_invalid')) {
        done()
        expireDisplaySession()
        return
      }
      if (event !== 'snapshot' || !applySnapshotEvent(data)) return
      established = true
      armWatchdog(SSE_IDLE_TIMEOUT_MS)
      clearSseReconnect()
      if (streamState.value === 'polling') {
        stopPolling()
        streamState.value = 'sse'
      }
      streamReconnectAttempts = 0
    },
    () => {
      if (established && isCurrent()) armWatchdog(SSE_IDLE_TIMEOUT_MS)
    },
  ).then(
    () => {
      // A clean EOF still means that push updates stopped.
      if (!isCurrent()) return
      fetchAbort = null
      clearSseWatchdog()
      startPolling()
    },
    (error: unknown) => {
      if (!isCurrent()) return
      fetchAbort = null
      clearSseWatchdog()
      if (isDisplayAuthError(error)) {
        expireDisplaySession()
      } else if (reconnecting) {
        startPolling()
      } else {
        connectEventSourceFallback()
      }
    },
  )
}

function connectStream(): void {
  disconnectStream()
  streamReconnectAttempts = 0
  if (!displayToken.value) return
  // Older browsers can still use EventSource. After fallback polling starts,
  // reconnect only with Authorization, never with a token in a query string.
  if (supportsAuthenticatedStream()) connectAuthenticatedStream(false)
  else if (typeof EventSource !== 'undefined') connectEventSourceFallback()
  else startPolling()
}

function clearRotation(): void {
  if (rotationTimer !== undefined) clearTimeout(rotationTimer)
  rotationTimer = undefined
}

function scheduleRotationAttempt(token: string, delayMs: number): void {
  clearRotation()
  rotationTimer = setTimeout(() => {
    rotationTimer = undefined
    if (token !== displayToken.value) return
    if (Date.now() >= rotationExpiresAt) {
      expireDisplaySession()
      return
    }
    void rotateToken()
  }, delayMs)
}

async function rotateToken(): Promise<void> {
  const token = displayToken.value
  const device = deviceId.value
  const lab = labId.value
  if (!token || rotationRequest !== null) return
  const request = new AbortController()
  rotationRequest = request
  const isCurrent = () =>
    rotationRequest === request &&
    token === displayToken.value &&
    device === deviceId.value &&
    lab === labId.value
  try {
    const rotated = device
      ? await rotateKioskDisplaySession(token, request.signal)
      : await rotatePublicDisplaySession(token, request.signal)
    if (!isCurrent()) return
    if (Date.now() >= rotationExpiresAt) {
      expireDisplaySession()
      return
    }
    displayToken.value = rotated.display_token
    persistDisplaySession(rotated.display_token, rotated.expires_in_seconds)
    applyPollSnapshot(rotated.snapshot)
    connectStream()
    scheduleRotation(rotated.expires_in_seconds)
  } catch (err) {
    if (!isCurrent()) return
    const remaining = rotationExpiresAt - Date.now()
    if (isDisplayAuthError(err) || remaining <= 0) {
      expireDisplaySession()
    } else {
      const delay = boundedDelay(
        ROTATION_RETRY_BASE_MS,
        ROTATION_RETRY_MAX_MS,
        rotationRetryAttempts++,
      )
      scheduleRotationAttempt(token, Math.min(delay, remaining))
    }
  } finally {
    if (rotationRequest === request) rotationRequest = null
  }
}

function scheduleRotation(expiresInSeconds: number | undefined): void {
  clearRotation()
  clearTimeout(rotationExpiryTimer)
  rotationExpiryTimer = undefined
  rotationExpiresAt = 0
  rotationRetryAttempts = 0
  if (!expiresInSeconds || !Number.isFinite(expiresInSeconds) || expiresInSeconds <= 0) return
  const token = displayToken.value
  const lifetimeMs = expiresInSeconds * 1000
  rotationExpiresAt = Date.now() + lifetimeMs
  // Expiry must not depend on waiting for a stalled rotation response.
  rotationExpiryTimer = setTimeout(() => {
    if (token === displayToken.value) expireDisplaySession()
  }, lifetimeMs)
  const delayMs =
    expiresInSeconds > ROTATE_AHEAD_SECONDS
      ? Math.max((expiresInSeconds - ROTATE_AHEAD_SECONDS) * 1000, 1000)
      : lifetimeMs / 2
  scheduleRotationAttempt(displayToken.value, delayMs)
}

function stopLive(): void {
  stopSnapshotRestore()
  disconnectStream()
  clearRotation()
  clearTimeout(rotationExpiryTimer)
  rotationExpiryTimer = undefined
  rotationRequest?.abort()
  rotationRequest = null
  rotationExpiresAt = 0
  rotationRetryAttempts = 0
  streamReconnectAttempts = 0
  stopHintPolling()
  stopLocalCamera()
  clearAgentStreamRetry()
  agentStreamAttempt.value = 0
  agentStreamState.value = 'idle'
  showBrowserCamera.value = false
  streamState.value = 'off'
}

async function startLocalCamera(): Promise<void> {
  if (
    document.hidden ||
    disposed ||
    cameraState.value === 'starting' ||
    cameraState.value === 'active'
  )
    return
  const generation = ++localCameraGeneration
  cameraState.value = 'starting'
  localCameraError.value = ''
  if (typeof window === 'undefined' || !window.isSecureContext) {
    localCameraError.value = 'Kamera memerlukan HTTPS.'
    cameraState.value = 'insecure'
    return
  }
  const media = window.navigator as Navigator & { mediaDevices?: MediaDevices }
  if (!media.mediaDevices?.getUserMedia) {
    localCameraError.value = 'Browser ini tidak mendukung kamera.'
    cameraState.value = 'unavailable'
    return
  }
  try {
    const stream = await media.mediaDevices.getUserMedia({
      video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' },
      audio: false,
    })
    if (generation !== localCameraGeneration || !showBrowserCamera.value || disposed) {
      stream.getTracks().forEach((track) => track.stop())
      return
    }
    if (document.hidden) {
      stream.getTracks().forEach((track) => track.stop())
      stopLocalCamera()
      return
    }
    localStream = stream
    for (const track of stream.getVideoTracks()) {
      track.addEventListener(
        'ended',
        () => {
          if (generation === localCameraGeneration && localStream === stream) {
            stopLocalCamera()
            localCameraError.value = 'Kamera terputus. Coba lagi.'
            cameraState.value = 'unavailable'
          }
        },
        { once: true },
      )
    }
    await attachLocalStream(stream)
  } catch (err) {
    if (generation !== localCameraGeneration) return
    stopLocalCameraTracks()
    localCameraError.value =
      err instanceof DOMException && err.name === 'NotAllowedError'
        ? 'Izinkan kamera di pengaturan browser.'
        : 'Kamera tidak dapat dibuka. Periksa perangkat atau izin browser.'
    cameraState.value = 'unavailable'
  }
}

async function attachLocalStream(stream: MediaStream): Promise<void> {
  // <video> hanya eksis setelah cameraState=active (v-if): render dulu,
  // baru pasang srcObject. Tanpa ini stream menguap dan preview hitam.
  cameraState.value = 'active'
  await nextTick()
  if (localVideo.value && localStream === stream) {
    localVideo.value.srcObject = stream
    const updateFrameSize = (): void => {
      const video = localVideo.value
      if (video && video.videoWidth > 0 && video.videoHeight > 0) {
        localFrameSize.value = { width: video.videoWidth, height: video.videoHeight }
      }
    }
    localVideo.value.onloadedmetadata = updateFrameSize
    updateFrameSize()
    const play = localVideo.value.play() as unknown as Promise<void> | undefined
    if (play && typeof play.catch === 'function') {
      if (props.browserMode) await play
      else await play.catch(() => undefined)
    }
  }
}

function stopLocalCameraTracks(): void {
  if (localStream) {
    localStream.getTracks().forEach((track) => track.stop())
    localStream = null
  }
  if (localVideo.value) localVideo.value.srcObject = null
}

function stopLocalCamera(): void {
  localCameraGeneration += 1
  stopLocalCameraTracks()
  cameraState.value = 'idle'
  localCameraError.value = ''
}

function hideLocalCamera(): void {
  if (document.hidden && localStream) stopLocalCamera()
}
function leaveLocalCamera(): void {
  if (localStream || cameraState.value === 'starting') stopLocalCamera()
}

function enableBrowserFallback(): void {
  showBrowserCamera.value = true
  void startLocalCamera()
}

async function submit(): Promise<void> {
  if (isLoadingDisplay.value || !hasVerifiedSelection.value || !pin.value || disposed) return
  const lab = labId.value
  const device = deviceId.value
  const generation = transportGeneration
  const isCurrent = () =>
    !disposed &&
    lab === labId.value &&
    device === deviceId.value &&
    generation === transportGeneration
  // Request fullscreen during the activation click. Browsers require a direct
  // user gesture and will reject an attempt made after the PIN request awaits.
  if (!props.browserMode) requestKioskFullscreen()
  isLoadingDisplay.value = true
  error.value = null
  try {
    const opened = device
      ? await openKioskDisplaySession(device, pin.value)
      : await openPublicDisplaySession(lab, pin.value, true, props.browserMode)
    if (!isCurrent()) return
    captureGrant.value = props.browserMode ? (opened.capture_token ?? '') : ''
    displayToken.value = opened.display_token
    clearPersistedDisplaySession()
    persistDisplaySession(opened.display_token, opened.expires_in_seconds)
    applyPollSnapshot(opened.snapshot)
    pin.value = ''
    connectStream()
    scheduleRotation(opened.expires_in_seconds)
    // Single-owner: browser TIDAK membuka kamera di PC lab. Video tampil
    // dari stream agent yang sama dengan inference; hint memberi overlay.
    clearAgentStreamRetry()
    agentStreamAttempt.value = 0
    agentStreamState.value = 'idle'
    showBrowserCamera.value = false
  } catch (err) {
    if (isCurrent()) error.value = formatError(err)
  } finally {
    if (!disposed) isLoadingDisplay.value = false
  }
}

function syncFullscreenState(): void {
  isFullscreen.value = Boolean(document.fullscreenElement)
  if (isFullscreen.value) fullscreenError.value = null
}

const fullscreenFailureMessage =
  'Browser menolak layar penuh. Coba tombol “Masuk layar penuh” sekali lagi. Untuk kiosk otomatis tanpa tab, jalankan Chrome dalam mode kiosk.'

function requestKioskFullscreen(): void {
  const root = displayRoot.value
  if (document.fullscreenElement) {
    syncFullscreenState()
    return
  }
  if (!root?.requestFullscreen) {
    fullscreenError.value = fullscreenFailureMessage
    return
  }
  try {
    void root
      .requestFullscreen({ navigationUI: 'hide' })
      .then(syncFullscreenState)
      .catch(() => {
        syncFullscreenState()
        fullscreenError.value = fullscreenFailureMessage
      })
  } catch {
    syncFullscreenState()
    fullscreenError.value = fullscreenFailureMessage
  }
}

async function toggleFullscreen(): Promise<void> {
  fullscreenError.value = null
  try {
    if (document.fullscreenElement) {
      await document.exitFullscreen()
    } else if (displayRoot.value?.requestFullscreen) {
      if (props.browserMode) await displayRoot.value.requestFullscreen()
      else await displayRoot.value.requestFullscreen({ navigationUI: 'hide' })
    } else {
      throw new Error('Fullscreen tidak didukung browser ini.')
    }
    syncFullscreenState()
  } catch {
    syncFullscreenState()
    fullscreenError.value = fullscreenFailureMessage
  }
}

const now = ref(new Date())
let clockTimer: ReturnType<typeof setInterval> | undefined
const clockWib = computed(() => {
  try {
    return new Intl.DateTimeFormat('id-ID', {
      hour: '2-digit',
      minute: '2-digit',
      timeZone: 'Asia/Jakarta',
    })
      .format(now.value)
      .replace(':', '.')
  } catch {
    return ''
  }
})
const dateLine = computed(() => {
  try {
    return new Intl.DateTimeFormat('id-ID', {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      timeZone: 'Asia/Jakarta',
    }).format(now.value)
  } catch {
    return ''
  }
})
const terminalId = computed(() => {
  if (deviceId.value) {
    const k = kiosks.value.find((x) => x.device_id === deviceId.value)
    const base = (k?.display_name ?? deviceId.value)
      .toUpperCase()
      .replace(/[^A-Z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '')
      .replace(/^KIOSK-/, '')
      .slice(0, 24)
    return `KIOSK-${base || 'LAB-01'}`
  }
  const lab = labs.value.find((l) => l.id === labId.value)
  const code = (lab?.code ?? 'LAB').toUpperCase().replace(/[^A-Z0-9]+/g, '-')
  return `KIOSK-${code || 'LAB'}-01`
})
const sessionStateLabel = computed(() => {
  if (!display.value) return 'Menunggu aktivasi petugas'
  if (live.value?.status === 'scheduled') return 'Jadwal menunggu dibuka'
  if (live.value?.status === 'closed') return 'Sesi sudah ditutup'
  if (live.value?.status === 'cancelled') return 'Sesi dibatalkan'
  if (!live.value?.session_id) return 'Belum ada sesi aktif'
  return live.value.status === 'manual_override'
    ? 'Sesi aktif · dibuka manual'
    : 'Sesi aktif · sudah dibuka'
})
const sessionDetailsLabel = computed(() => {
  if (!display.value) return ''
  const details = [live.value?.subject, live.value?.class_name].filter((value): value is string =>
    Boolean(value),
  )
  return details.length
    ? `${details.join(' · ')} · ${display.value.laboratory_name}`
    : display.value.laboratory_name
})
const sessionOpenedLabel = computed(() => {
  if (!display.value) return ''
  if (live.value?.status === 'scheduled') {
    return 'Belum dibuka oleh guru atau laboran.'
  }
  if (!live.value?.session_id || !live.value.opened_at) return ''
  return `Dibuka ${formatRecordedTime(live.value.opened_at)} WIB`
})
const sessionStatsLabel = computed(() => {
  if (!live.value?.session_id) return ''
  return [
    `Hadir ${live.value.present_count}`,
    `Terlambat ${live.value.late_count}`,
    `Menunggu ${live.value.waiting_count} dari ${live.value.total_roster}`,
  ].join(' · ')
})

const kioskResultTitle = computed(() => {
  if (props.browserMode) {
    if (browserSessionActive.value) return 'Sesi presensi aktif'
    if (live.value?.status === 'closed') return 'Sesi sudah ditutup'
    return 'Menunggu petugas membuka sesi'
  }
  if (ambiguousFaceSelection.value) return 'Satu siswa di depan kamera'
  if (live.value?.status === 'scheduled') {
    return 'Menunggu petugas membuka sesi'
  }
  if (!live.value?.session_id) {
    return 'Kamera siap menunggu sesi'
  }
  if (agentVideoStale.value) return 'Menunggu frame kamera'
  if (!hintFresh.value || !agentHint.value) return 'Menunggu siswa'
  if (agentHint.value?.recognition_state === 'waiting_for_calibration') {
    return 'Pengenalan belum siap'
  }
  if (agentHint.value?.recognition_reason_code === 'single_identity_gallery') {
    return 'Butuh identitas pembanding'
  }
  if (
    agentHint.value?.recognition_state === 'checking' ||
    agentHint.value?.recognition_state === 'collecting' ||
    agentHint.value?.attendance_result === 'pending'
  ) {
    return 'Memeriksa kehadiran'
  }
  return kioskFaceCount.value > 0 ? 'Wajah terdeteksi' : 'Menunggu siswa'
})

const kioskRecognitionMessage = computed(() => {
  if (props.browserMode)
    return browserSessionActive.value ? 'Petugas dapat membuka kamera presensi untuk sesi ini.' : ''
  if (ambiguousFaceSelection.value) {
    return 'Ada beberapa wajah yang sama-sama dekat. Silakan bergantian agar hanya satu siswa berada di depan kamera.'
  }
  if (hasForegroundAndBackground.value) {
    return 'Ada wajah lain di belakang. Silakan berdiri satu per satu di depan kamera.'
  }
  if (live.value?.status === 'scheduled') {
    return 'Jadwal tersedia. Guru atau laboran perlu membuka sesi sebelum presensi dimulai.'
  }
  if (!live.value?.session_id) {
    return 'Menunggu guru atau laboran membuka sesi presensi.'
  }
  if (agentDeviceMismatch.value) {
    return 'Layar ini terhubung ke kamera yang salah. Hubungi petugas laboratorium.'
  }
  if (agentPairingUnverified.value) {
    return 'Menunggu verifikasi pasangan perangkat kamera kiosk.'
  }
  if (agentCameraDown.value) {
    return 'Kamera lab sedang dijeda atau tidak tersedia. Hubungi petugas laboratorium.'
  }
  if (agentVideoStale.value) {
    return 'Menunggu frame kamera baru. Hubungi petugas jika gambar tidak kembali.'
  }
  if (!hintFresh.value || !agentHint.value) {
    return 'Menunggu status AI dari agent kamera. Nama hanya tampil setelah hasil presensi dikonfirmasi.'
  }
  if (agentHint.value?.recognition_state === 'waiting_for_calibration') {
    return 'Pengenalan wajah belum siap. Hubungi petugas untuk menyelesaikan kalibrasi.'
  }
  if (agentHint.value?.recognition_reason_code === 'single_identity_gallery') {
    return 'Acuan wajah dalam sesi ini belum cukup untuk memeriksa identitas. Minta guru atau petugas mencatat presensi secara manual.'
  }
  if (
    agentHint.value?.recognition_state === 'checking' ||
    agentHint.value?.recognition_state === 'collecting'
  ) {
    return 'Sedang memeriksa wajah. Tahan posisi dan pastikan hanya satu siswa di depan kamera.'
  }
  if (agentHint.value?.recognition_state === 'retry_frontal') {
    return 'Wajah belum cukup jelas untuk dicocokkan. Hadapkan wajah lurus ke kamera.'
  }
  if (agentHint.value?.recognition_state === 'rejected') {
    return 'Wajah belum cocok atau gambar belum cukup jelas. Coba hadap lurus ke kamera.'
  }
  if (agentHint.value?.recognition_state === 'accepted') {
    return 'Kecocokan ditemukan. Nama akan muncul setelah presensi dikonfirmasi.'
  }
  if (agentHint.value && !agentHint.value.session_active) {
    return 'Daftar siswa sesi ini belum tersedia di kamera. Minta petugas memeriksa sesi, kelas, dan lab.'
  }
  if (agentHint.value.attendance_result === 'pending') {
    return 'Nama dan status akan tampil setelah presensi dikonfirmasi.'
  }
  if (agentHint.value.face_present) {
    return 'Wajah terdeteksi. Nama baru tampil setelah presensi dikonfirmasi.'
  }
  return 'Sesi aktif. Berdiri satu orang di depan kamera; nama akan tampil setelah presensi dikonfirmasi.'
})

// Tampilkan progres hanya ketika pipeline benar-benar sedang memeriksa frame
// atau menunggu konfirmasi API. Deteksi wajah saja tidak berarti verifikasi
// sedang berlangsung (mis. saat menunggu kalibrasi).
const showVerifying = computed(() => {
  if (!live.value?.session_id || streamState.value === 'off') return false
  if (spotlight.value) return false
  if (!hintFresh.value || agentVideoStale.value) return false
  const hint = agentHint.value
  if (!hint || !hint.session_active) return false
  if (hint.recognition_state === 'waiting_for_calibration') return false
  return (
    hint.recognition_state === 'checking' ||
    hint.recognition_state === 'collecting' ||
    hint.attendance_result === 'pending'
  )
})

function formatRecordedTime(value: string | null | undefined): string {
  if (!value) return '-'
  try {
    return timeFormatterFor('Asia/Jakarta').format(new Date(value))
  } catch {
    return '-'
  }
}

function resetSession(): void {
  stopLive()
  clearRotation()
  stopLocalCamera()
  clearPersistedDisplaySession()
  displayToken.value = ''
  captureGrant.value = ''
  display.value = null
  live.value = null
}

watch(labId, () => {
  if (initializingDisplay) return
  resetSession()
  pin.value = ''
  deviceId.value = ''
  void loadKiosks()
})
watch(deviceId, () => {
  if (initializingDisplay) return
  resetSession()
  pin.value = ''
})

onMounted(() => {
  if (props.browserMode && !restoredSession) void warmWebCameraAssets().catch(() => {})
  void initializeDisplay()
  document.addEventListener('fullscreenchange', syncFullscreenState)
  document.addEventListener('visibilitychange', hideLocalCamera)
  window.addEventListener('pagehide', leaveLocalCamera)
  clockTimer = setInterval(() => {
    now.value = new Date()
  }, 1000)
})
onBeforeUnmount(() => {
  disposed = true
  kioskOptionsVersion += 1
  document.removeEventListener('fullscreenchange', syncFullscreenState)
  document.removeEventListener('visibilitychange', hideLocalCamera)
  window.removeEventListener('pagehide', leaveLocalCamera)
  clearSpotlight()
  stopLive()
  clearRotation()
  stopLocalCamera()
  if (clockTimer) clearInterval(clockTimer)
})
</script>

<template>
  <section
    ref="displayRoot"
    class="display-view kiosk"
    :class="{ 'web-board': browserMode && display && !isRestoringDisplay }"
    aria-label="Layar presensi publik"
  >
    <header class="kiosk__top">
      <div class="kiosk__brand">
        <img
          class="kiosk__logo"
          :src="schoolLogoUrl"
          alt="Logo SMA Cimahi"
          width="56"
          height="56"
        />
        <span class="kiosk__brand-text">
          <strong>Presensi Praktikum</strong>
          <small>Layar Kiosk Siswa · SMA Taruna Nusantara Kampus Cimahi</small>
        </span>
      </div>
      <div class="kiosk__top-right">
        <div
          v-show="browserMode && display && !isRestoringDisplay && !isFullscreen"
          class="kiosk__top-actions"
        >
          <div id="web-kiosk-camera-controls" class="kiosk__camera-controls"></div>
          <button
            type="button"
            class="kiosk__header-button"
            aria-label="Layar penuh"
            title="Layar penuh"
            data-testid="web-kiosk-fullscreen-open"
            @click="toggleFullscreen"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5" /></svg
            ><span>Layar penuh</span>
          </button>
          <button
            type="button"
            class="kiosk__header-button"
            aria-label="Ganti layar"
            title="Ganti layar"
            @click="resetSession"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5l14 14M5 19L19 5" /></svg
            ><span>Ganti layar</span>
          </button>
        </div>
        <div class="kiosk__clock">
          <strong>{{ clockWib }} <small>WIB</small></strong>
          <small>{{ dateLine }}</small>
        </div>
        <button
          v-if="browserMode && isFullscreen"
          type="button"
          class="kiosk__header-button kiosk__fullscreen-close"
          aria-label="Keluar layar penuh"
          title="Keluar layar penuh"
          data-testid="web-kiosk-fullscreen-close"
          @click="toggleFullscreen"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M4 9h5V4m11 5h-5V4M4 15h5v5m11-5h-5v5" />
          </svg>
        </button>
      </div>
    </header>

    <main v-if="isRestoringDisplay" class="kiosk__restore">
      <div>
        <p v-if="!restoreUnavailable" role="status">Memulihkan sesi kiosk…</p>
        <template v-else>
          <p role="alert">Koneksi layar belum pulih. Sesi tersimpan, tidak perlu memasukkan PIN.</p>
          <UiButton
            variant="secondary"
            type="button"
            data-testid="retry-display-restore"
            :aria-disabled="isLoadingRestore ? 'true' : undefined"
            @click="restoreSnapshot"
          >
            Coba sambungkan lagi
          </UiButton>
          <p role="status">
            {{ isLoadingRestore ? 'Menyambungkan ulang…' : 'Layar juga mencoba ulang otomatis.' }}
          </p>
        </template>
      </div>
    </main>

    <main v-else-if="!display" class="kiosk__activate-wrap">
      <div class="kiosk__activate-info">
        <template v-if="browserMode">
          <p class="kiosk__eyebrow">AI Web Central</p>
          <h1>Presensi Praktikum</h1>
          <p class="kiosk__desc">Gunakan kamera HP, tablet, atau laptop.</p>
          <div class="kiosk__browser-actions">
            <RouterLink
              class="kiosk__browser-secondary"
              :to="{ name: 'presensi', query: { preview: '1' } }"
              data-testid="display-open-preview"
            >
              Uji kamera
            </RouterLink>
          </div>
        </template>
        <template v-else>
          <p class="kiosk__eyebrow">Kiosk mandiri · tanpa login staf</p>
          <h1>Aktivasi Layar Presensi Kiosk</h1>
          <p class="kiosk__desc">
            Pilih alokasi ruangan laboratorium dan pasangkan kamera sebelum siswa melakukan
            presensi.
          </p>
          <ol class="kiosk__steps">
            <li>Pilih laboratorium penempatan layar ini.</li>
            <li>Pilih kamera yang diizinkan untuk lab tersebut.</li>
            <li>Masukkan PIN untuk lab atau kiosk yang dipilih, lalu mulai layar.</li>
          </ol>
          <p class="kiosk__note">
            Layar ini berjalan mandiri tanpa login staf. PIN hanya dimasukkan saat aktivasi awal
            atau pergantian perangkat. Hubungi Administrator bila PIN belum diterbitkan.
          </p>
        </template>
      </div>
      <div class="kiosk__activate-card" data-testid="display-activate-card">
        <h2>Aktivasi petugas</h2>
        <form @submit.prevent="submit">
          <fieldset class="kiosk__field" :disabled="isLoadingDisplay">
            <legend>Laboratorium Penempatan <span aria-hidden="true">*</span></legend>
            <div class="kiosk__radios" data-testid="display-lab-select">
              <label
                v-for="lab in labs"
                :key="lab.id"
                class="kiosk__radio"
                :class="{ 'kiosk__radio--active': labId === lab.id }"
              >
                <input v-model="labId" type="radio" :value="lab.id" name="kiosk-lab" required />
                <span
                  ><strong>{{ lab.code }}</strong
                  ><small>{{ lab.name }}</small></span
                >
              </label>
            </div>
            <p v-if="isLoadingLabs" class="kiosk__muted" role="status">Memuat laboratorium…</p>
            <div v-else-if="labsError">
              <p class="kiosk__error" role="alert">Daftar laboratorium belum dapat dimuat.</p>
              <UiButton
                variant="secondary"
                type="button"
                data-testid="retry-display-labs"
                @click="retryLabs"
              >
                Coba lagi muat laboratorium
              </UiButton>
            </div>
            <p v-else-if="!labs.length" class="kiosk__muted" role="status">
              Belum ada laboratorium yang tersedia. Minta admin menambahkan laboratorium sebelum
              mengaktifkan layar ini.
            </p>
          </fieldset>
          <fieldset v-if="!browserMode" class="kiosk__field" :disabled="isLoadingDisplay">
            <legend>Kamera yang Diizinkan <span aria-hidden="true">*</span></legend>
            <p v-if="isLoadingKiosks" class="kiosk__muted" role="status">Memuat layar kiosk…</p>
            <div v-else-if="kiosksError && !labsError">
              <p class="kiosk__error" role="alert">
                Daftar layar belum dapat dimuat. Jangan memakai PIN lab sebagai pengganti.
              </p>
              <UiButton
                variant="secondary"
                type="button"
                data-testid="retry-display-kiosks"
                @click="loadKiosks()"
              >
                Coba lagi muat layar
              </UiButton>
            </div>
            <div
              v-else-if="labId && loadedKioskLabId === labId && !labsError"
              class="kiosk__radios"
            >
              <label class="kiosk__radio" :class="{ 'kiosk__radio--active': deviceId === '' }">
                <input v-model="deviceId" type="radio" value="" name="kiosk-cam" />
                <span><strong>Otomatis</strong><small>Sesi lab · kamera default</small></span>
              </label>
              <label
                v-for="k in kiosks"
                :key="k.device_id"
                class="kiosk__radio"
                :class="{ 'kiosk__radio--active': deviceId === k.device_id }"
              >
                <input v-model="deviceId" type="radio" :value="k.device_id" name="kiosk-cam" />
                <span
                  ><strong>{{ k.display_name }}</strong
                  ><small>{{ k.camera_label || 'Kamera kiosk' }}</small></span
                >
              </label>
            </div>
            <p v-if="hasVerifiedSelection && deviceId" class="kiosk__muted" role="note">
              Gunakan PIN kiosk layar ini, bukan PIN lab.
            </p>
            <p v-else-if="hasVerifiedSelection && !kiosks.length" class="kiosk__muted" role="note">
              Tidak ada layar kiosk terdaftar. Otomatis memakai PIN laboratorium.
            </p>
          </fieldset>
          <label class="kiosk__field kiosk__pin">
            <span
              >{{ browserMode ? 'PIN Laboratorium' : 'PIN Petugas' }}
              <span aria-hidden="true">*</span></span
            >
            <small class="kiosk__muted">{{
              !hasVerifiedSelection
                ? 'Tunggu sampai daftar layar tersedia.'
                : deviceId
                  ? 'Gunakan PIN kiosk yang dipilih.'
                  : 'Gunakan PIN laboratorium yang dipilih.'
            }}</small>
            <UiInput
              v-model="pin"
              type="password"
              inputmode="numeric"
              pattern="[0-9]{4,32}"
              minlength="4"
              maxlength="32"
              placeholder="••••••"
              autocomplete="one-time-code"
              data-testid="display-pin-input"
              :disabled="isLoadingDisplay || !hasVerifiedSelection"
              required
            />
          </label>
          <p v-if="browserMode" class="kiosk__muted">
            Dengan memulai, petugas mengonfirmasi izin dan pengawasan presensi wajah.
          </p>
          <p v-if="error" class="kiosk__error" role="alert">{{ error }}</p>
          <p v-if="fullscreenError" class="kiosk__error" role="alert">
            {{ fullscreenError }}
          </p>
          <UiButton
            variant="primary"
            type="submit"
            :disabled="isLoadingDisplay || !hasVerifiedSelection"
            class="kiosk__cta"
          >
            {{ isLoadingDisplay ? 'Memuat...' : 'Mulai Layar Presensi' }}
          </UiButton>
          <UiButton
            variant="secondary"
            type="button"
            class="kiosk__fullscreen-setup"
            :aria-pressed="isFullscreen"
            :aria-label="isFullscreen ? 'Keluar layar penuh' : 'Masuk layar penuh'"
            data-testid="display-activation-fullscreen"
            @click="void toggleFullscreen()"
          >
            <span class="st-material-icon" aria-hidden="true">
              {{ isFullscreen ? 'fullscreen_exit' : 'fullscreen' }}
            </span>
            {{ isFullscreen ? 'Keluar layar penuh' : 'Masuk layar penuh' }}
          </UiButton>
        </form>
        <footer v-if="!browserMode" class="kiosk__terminal">
          <span
            >Terminal ID: <strong>{{ terminalId }}</strong></span
          >
          <span>{{
            isLoadingLabs || isLoadingKiosks
              ? 'Memuat daftar aktivasi…'
              : hasVerifiedSelection
                ? 'Daftar aktivasi siap'
                : 'Daftar aktivasi belum tersedia'
          }}</span>
          <span>Keamanan Kiosk: Token Tanpa Akses Roster / Read-Only Biometrik</span>
        </footer>
      </div>
    </main>

    <main
      v-else
      ref="displayBoard"
      class="kiosk__board"
      :class="{ 'kiosk__board--web': browserMode }"
      tabindex="-1"
      aria-label="Layar presensi kiosk"
      data-testid="display-board"
    >
      <p
        v-if="browserMode && fullscreenError"
        class="web-fullscreen-error"
        role="alert"
        @click="fullscreenError = null"
      >
        Layar penuh tidak tersedia. Buka langsung di Chrome dan coba lagi.
      </p>
      <BrowserKiosk
        v-if="browserMode"
        kiosk-mode
        :kiosk-session-id="browserSessionActive ? live?.session_id || '' : ''"
        :kiosk-grant="captureGrant"
        :kiosk-context="sessionDetailsLabel"
        :kiosk-stats="sessionStatsLabel"
      />
      <div v-else class="kiosk__stage">
        <div class="kiosk__camera" aria-label="Bingkai kamera">
          <p class="kiosk__camera-badge">
            <span
              class="kiosk__dot"
              :class="{
                'kiosk__dot--live': cameraState === 'active',
                'kiosk__dot--idle': cameraState !== 'active',
              }"
              aria-hidden="true"
            />
            {{
              browserMode
                ? browserCameraLabel
                : agentDeviceMismatch
                  ? 'Kamera Tidak Sesuai'
                  : agentPairingUnverified
                    ? 'Memverifikasi Kamera…'
                    : agentCameraDown
                      ? 'Kamera Lab Tidak Tersedia'
                      : agentVideoStale
                        ? 'Menghubungkan Ulang Kamera Lab…'
                        : agentStreamState === 'live'
                          ? 'Kamera Lab Aktif (Agent)'
                          : agentStreamState === 'failed'
                            ? showBrowserCamera && cameraState === 'active'
                              ? 'Kamera Perangkat (Diagnostik)'
                              : 'Stream Lab Terputus'
                            : 'Menghubungkan Kamera Lab…'
            }}
          </p>
          <CameraFrame
            :faces="browserMode ? kioskLandmarks.faces.value : kioskFaces"
            :box-only="!browserMode"
            :image-width="kioskFrameSize.width"
            :image-height="kioskFrameSize.height"
            label="Wajah terdeteksi"
          >
            <img
              v-if="agentVideoVisible"
              v-show="!agentVideoStale"
              ref="agentImage"
              :src="agentStreamSrc"
              crossorigin="anonymous"
              class="camera-frame__media"
              alt="Preview kamera lab dari agent (sumber inference yang sama)"
              data-testid="display-agent-video"
              @load="onAgentStreamLoad"
              @error="onAgentStreamError"
            />
            <svg
              v-if="kioskLandmarkDots.length"
              class="kiosk__landmark-dots"
              :viewBox="`0 0 ${agentFrameSize.width} ${agentFrameSize.height}`"
              preserveAspectRatio="xMidYMid meet"
              aria-hidden="true"
              data-testid="display-guide-dots"
            >
              <path class="kiosk__mesh-lines" :d="kioskMeshPath" />
              <circle
                v-for="(point, index) in kioskLandmarkDots"
                :key="index"
                :cx="point.x"
                :cy="point.y"
                :r="Math.max(agentFrameSize.width * 0.0015, 0.65)"
              />
            </svg>
            <span
              v-if="agentCameraDown || (agentVideoVisible && agentVideoStale)"
              class="camera-frame__placeholder"
              aria-hidden="true"
              >{{ agentCameraDown ? 'Kamera tidak tersedia' : 'Menghubungkan ulang…' }}</span
            >
            <video
              v-else-if="!agentVideoVisible && showBrowserCamera && cameraState === 'active'"
              ref="localVideo"
              class="camera-frame__media"
              playsinline
              autoplay
              muted
              aria-label="Preview kamera perangkat (diagnostik)"
              data-testid="display-local-video"
            />
            <span
              v-else-if="!agentVideoVisible"
              class="camera-frame__placeholder"
              aria-hidden="true"
              >{{
                browserMode
                  ? cameraState === 'starting'
                    ? 'Izinkan kamera jika diminta'
                    : 'Aktifkan kamera perangkat'
                  : 'Berdiri di dalam bingkai'
              }}</span
            >
          </CameraFrame>
          <template v-if="browserMode">
            <p v-if="localCameraError" class="kiosk__muted" role="alert">{{ localCameraError }}</p>
            <p v-if="browserGuide" class="kiosk__muted" data-testid="display-browser-guide">
              {{ browserGuide }}
            </p>
            <div class="kiosk__browser-actions">
              <UiButton
                v-if="cameraState !== 'active' && cameraState !== 'starting'"
                type="button"
                variant="primary"
                data-testid="display-browser-camera-start"
                @click="enableBrowserFallback"
                >{{ localCameraError ? 'Coba lagi' : 'Aktifkan kamera perangkat' }}</UiButton
              >
              <UiButton
                v-else
                type="button"
                variant="secondary"
                data-testid="display-browser-camera-stop"
                @click="stopLocalCamera"
              >
                Hentikan kamera
              </UiButton>
              <UiButton
                v-if="cameraState === 'active' && kioskLandmarks.state.value === 'unavailable'"
                type="button"
                variant="text"
                @click="kioskLandmarks.retry"
                >Muat ulang panduan</UiButton
              >
            </div>
            <p class="kiosk__muted">Preview lokal saja. Tidak mencatat presensi.</p>
          </template>
          <template v-else>
            <p v-if="agentDeviceMismatch" class="kiosk__muted" role="alert">
              Video tidak ditampilkan karena layar ini dipasangkan ke kamera lain. Hubungi petugas
              untuk memeriksa pasangan layar dan kamera.
            </p>
            <p v-else-if="agentPairingUnverified" class="kiosk__muted" role="note">
              Memverifikasi identitas kamera lab sebelum menampilkan video. Pastikan agent di PC ini
              dikonfigurasi dengan device yang sama dengan layar kios.
            </p>
            <p
              v-if="!agentCameraDown && (agentPairingUnverified || agentStreamState === 'failed')"
              class="kiosk__muted"
              role="note"
              data-testid="display-local-network-guidance"
            >
              Jika browser memblokir koneksi ke kamera lab, periksa izin Jaringan Lokal untuk situs
              ini atau hubungi petugas. Jika perlu, minta guru atau petugas mencatat presensi secara
              manual.
            </p>
            <p class="kiosk__camera-meta">
              <UiBadge
                :tone="kioskFaceCount > 1 ? 'late' : kioskFaceCount === 1 ? 'present' : 'neutral'"
              >
                {{ kioskFaceLabel }}
              </UiBadge>
              <span v-if="kioskFaceCount > 1" class="kiosk__muted"
                >Satu siswa di depan kamera.</span
              >
              <span v-else-if="agentLargestOk" class="kiosk__muted"
                >Bingkai hijau siap diverifikasi.</span
              >
            </p>
            <p class="kiosk__muted" data-testid="display-face-guide">
              Bingkai dan titik panduan bukan hasil presensi.
              <UiButton
                variant="text"
                type="button"
                :disabled="!deviceId || live?.status !== 'active'"
                :aria-pressed="kioskLandmarksRequested && !!deviceId && live?.status === 'active'"
                data-testid="display-guide-toggle"
                @click="kioskLandmarksRequested = !kioskLandmarksRequested"
              >
                Titik panduan wajah
              </UiButton>
              <span v-if="kioskLandmarkStatus" data-testid="display-guide-status">
                {{ kioskLandmarkStatus }}
              </span>
            </p>
            <p
              v-if="agentStreamState === 'failed' && !showBrowserCamera"
              class="kiosk__muted"
              role="note"
            >
              Video dari kamera lab belum tersedia. Layar mencoba menyambung ulang secara otomatis.
              Hasil presensi tetap tampil.
              <UiButton variant="text" type="button" @click="enableBrowserFallback()">
                Pakai kamera perangkat (diagnostik)
              </UiButton>
            </p>
            <p
              v-if="
                showBrowserCamera && (cameraState === 'unavailable' || cameraState === 'insecure')
              "
              class="kiosk__muted"
              role="status"
              data-testid="display-diagnostic-error"
            >
              {{
                cameraState === 'insecure'
                  ? 'Kamera perangkat memerlukan koneksi yang aman. Layar presensi tetap berjalan.'
                  : 'Kamera perangkat tidak dapat dibuka. Periksa izin kamera dan sambungannya. Layar presensi tetap berjalan.'
              }}
              <UiButton variant="text" type="button" @click="enableBrowserFallback()">
                Coba lagi
              </UiButton>
            </p>
          </template>
          <p v-if="streamState === 'polling' && !browserMode" class="kiosk__muted" role="note">
            Pembaruan langsung terputus. Hasil presensi diperbarui setiap 5 detik.
          </p>
          <div class="kiosk__board-actions">
            <UiButton
              variant="secondary"
              type="button"
              :aria-pressed="isFullscreen"
              :aria-label="isFullscreen ? 'Keluar layar penuh' : 'Masuk layar penuh'"
              data-testid="display-fullscreen-toggle"
              @click="void toggleFullscreen()"
            >
              <span class="st-material-icon" aria-hidden="true">
                {{ isFullscreen ? 'fullscreen_exit' : 'fullscreen' }}
              </span>
              {{ isFullscreen ? 'Keluar layar penuh' : 'Masuk layar penuh' }}
            </UiButton>
            <UiButton
              class="kiosk__icon-button"
              variant="text"
              type="button"
              aria-label="Ganti layar"
              title="Ganti layar"
              data-testid="display-change-screen"
              @click="resetSession"
            >
              <span class="st-material-icon" aria-hidden="true">close</span>
            </UiButton>
          </div>
          <p
            v-if="fullscreenError"
            class="kiosk__error"
            role="alert"
            data-testid="fullscreen-error"
          >
            {{ fullscreenError }}
          </p>
        </div>
        <div class="kiosk__result">
          <p
            class="visually-hidden"
            role="status"
            aria-atomic="true"
            data-testid="display-live-status"
          >
            {{
              spotlight?.already_recorded
                ? 'Terdeteksi kembali. Sudah tercatat.'
                : spotlight
                  ? `Presensi dikonfirmasi. Status: ${spotlight.status === 'late' ? 'terlambat' : 'hadir'}.`
                  : kioskResultTitle
            }}
          </p>
          <div v-if="spotlight" class="kiosk__result-card" data-testid="display-spotlight">
            <p class="kiosk__eyebrow">
              <template v-if="spotlight.already_recorded">Terdeteksi kembali</template>
              <template v-else>
                Hasil Dikonfirmasi · {{ formatRecordedTime(spotlight.recorded_at) }} WIB
              </template>
            </p>
            <p class="kiosk__session-context" data-testid="display-session-details">
              {{ sessionDetailsLabel }}
            </p>
            <p v-if="sessionOpenedLabel" class="kiosk__muted" data-testid="display-session-opened">
              {{ sessionOpenedLabel }}
            </p>
            <p class="kiosk__session-state" data-testid="display-session-state">
              {{ sessionStateLabel }}
            </p>
            <p
              v-if="sessionStatsLabel"
              class="kiosk__session-stats"
              data-testid="display-session-stats"
            >
              {{ sessionStatsLabel }}
            </p>
            <p class="kiosk__date">{{ dateLine }}</p>
            <p class="kiosk__avatar" aria-hidden="true">
              {{
                receiptName
                  .split(' ')
                  .map((w) => w[0])
                  .join('')
                  .slice(0, 2)
                  .toUpperCase()
              }}
            </p>
            <p class="kiosk__name">{{ receiptName }}</p>
            <p
              v-if="deviceId && spotlight.student_number"
              class="kiosk__muted"
              data-testid="display-receipt-number"
            >
              NIS/NISN {{ spotlight.student_number }}
            </p>
            <UiBadge :tone="spotlight.status === 'late' ? 'late' : 'present'">
              {{
                spotlight.already_recorded
                  ? 'SUDAH TERCATAT'
                  : spotlight.status === 'late'
                    ? 'TERLAMBAT'
                    : 'HADIR'
              }}
            </UiBadge>
            <dl class="kiosk__facts">
              <div>
                <dt>{{ spotlight.already_recorded ? 'Presensi pertama' : 'Waktu presensi' }}</dt>
                <dd data-testid="display-receipt-datetime">{{ receiptDateTime }}</dd>
              </div>
              <div>
                <dt>Status kehadiran</dt>
                <dd data-testid="display-receipt-status">
                  {{ spotlight.status === 'late' ? 'Terlambat' : 'Tepat waktu' }}
                </dd>
              </div>
            </dl>
            <p v-if="spotlight.already_recorded" class="kiosk__muted">
              Siswa sudah melakukan presensi pada {{ receiptDateTime }}. Catatan awal tidak diubah.
            </p>
            <p v-else-if="spotlight.status === 'late'" class="kiosk__muted">
              {{
                live?.grace_period_minutes == null
                  ? 'Presensi tercatat dengan status terlambat.'
                  : `Presensi tercatat melewati batas toleransi ${live.grace_period_minutes} menit.`
              }}
            </p>
            <p v-else-if="spotlight.source === 'manual'" class="kiosk__muted">
              Dicatat manual oleh petugas pada roster praktikum.
            </p>
            <p v-else class="kiosk__muted">Kehadiran Anda tercatat pada roster praktikum.</p>
            <p class="kiosk__countdown">Layar kembali ke daftar menunggu otomatis.</p>
          </div>
          <div v-else class="kiosk__result-card kiosk__result-card--waiting">
            <p class="kiosk__eyebrow" data-testid="display-session-state">
              {{ sessionStateLabel }}
            </p>
            <h2 data-testid="display-recognition-title">{{ kioskResultTitle }}</h2>
            <p class="kiosk__session-context" data-testid="display-session-details">
              {{ sessionDetailsLabel }}
            </p>
            <p
              v-if="sessionStatsLabel"
              class="kiosk__session-stats"
              data-testid="display-session-stats"
            >
              {{ sessionStatsLabel }}
            </p>
            <p v-if="sessionOpenedLabel" class="kiosk__muted" data-testid="display-session-opened">
              {{ sessionOpenedLabel }}
            </p>
            <p
              v-if="kioskRecognitionMessage"
              class="kiosk__muted"
              data-testid="display-recognition-status"
            >
              {{ kioskRecognitionMessage }}
            </p>
            <RouterLink
              v-if="browserMode"
              class="kiosk__browser-primary"
              :to="
                browserSessionActive && live?.session_id
                  ? { name: 'browser-capture', params: { sessionId: live.session_id } }
                  : { name: 'sessions' }
              "
              data-testid="display-staff-capture"
              >{{ browserSessionActive ? 'Buka kamera presensi' : 'Buka sesi' }}</RouterLink
            >
            <p
              v-if="live?.session_id && !browserMode"
              class="kiosk__muted"
              data-testid="display-recognition-policy"
            >
              Nama siswa hanya ditampilkan setelah presensi dikonfirmasi oleh Core API.
            </p>
            <p v-if="showVerifying" class="kiosk__verifying" data-testid="display-verifying">
              <span class="kiosk__dot kiosk__dot--live" aria-hidden="true" />
              Memverifikasi kehadiran - tahan posisi wajah…
            </p>
          </div>
          <details v-if="!browserMode" class="kiosk__guide">
            <summary>Panduan status layar</summary>
            <ul>
              <li v-for="g in STATUS_GUIDE" :key="g.key">
                <strong>{{ g.label }}</strong> - {{ g.hint }}
              </li>
            </ul>
          </details>
        </div>
      </div>
    </main>
  </section>
</template>

<style scoped>
.display-view.kiosk {
  min-height: 100vh;
  background: #0b2036;
  color: #f1f5f9;
  font-family: var(--st-font);
  padding: 0;
}
.kiosk__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px 16px;
  flex-wrap: wrap;
  min-height: 88px;
  padding: 12px 32px;
  background: var(--st-primary-container);
  border-bottom: 1px solid #1e3a52;
}
.kiosk__brand {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.kiosk__logo {
  display: block;
  width: 72px;
  height: 72px;
  border: 0;
  border-radius: 0;
  box-shadow: none;
  background: none;
  object-fit: contain;
  flex-shrink: 0;
}
.kiosk__brand-text {
  display: grid;
  line-height: 1.25;
}
.kiosk__brand-text strong {
  font-size: 1rem;
}
.kiosk__brand-text small {
  color: #a9bccd;
  font-size: 0.72rem;
}
.kiosk__dot {
  width: 10px;
  height: 10px;
  border-radius: 999px;
  background: #a9bccd;
  flex-shrink: 0;
}
.kiosk__dot--live {
  background: #22c55e;
}
.kiosk__dot--idle {
  background: #fbbf24;
}
.kiosk__top-right,
.kiosk__top-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  min-width: 0;
}
.kiosk__header-button {
  font: inherit;
  font-size: 0.85rem;
  background: #e6f7f6;
  color: #123c3c;
  border: 0;
  border-radius: 8px;
  min-height: 40px;
  padding: 0.55rem 0.8rem;
  cursor: pointer;
}
.kiosk__fullscreen-close {
  font-size: 1.6rem;
  line-height: 1;
  width: 40px;
  padding: 0;
}
.kiosk__board--web {
  min-height: 0;
  display: grid;
  grid-template-rows: minmax(0, 1fr);
}
.kiosk__clock {
  text-align: right;
  padding-left: 16px;
  border-left: 1px solid #1e3a52;
}
.kiosk__clock strong {
  display: block;
  font-family: monospace;
  font-size: 1.4rem;
}
.kiosk__clock strong small {
  font-size: 0.7rem;
  color: #a9bccd;
}
.kiosk__clock > small {
  color: #a9bccd;
  font-size: 0.75rem;
}
.kiosk__activate-wrap {
  display: grid;
  grid-template-columns: minmax(280px, 5fr) minmax(320px, 7fr);
  gap: 24px;
  align-items: start;
  max-width: 1060px;
  margin: 32px auto 0;
  padding: 0 24px;
}
.kiosk__restore {
  display: grid;
  min-height: calc(100vh - 88px);
  place-items: center;
  padding: 24px;
  color: #c6d4d3;
  font-size: 1rem;
  text-align: center;
}
.kiosk__activate-info h1 {
  margin: 8px 0;
  font-size: 1.6rem;
  letter-spacing: -0.01em;
}
.kiosk__eyebrow {
  margin: 0;
  font-size: 0.7rem;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--st-gold);
}
.kiosk__desc {
  color: #c6d4d3;
}
.kiosk__steps {
  display: grid;
  gap: 8px;
  padding-left: 20px;
  color: #c6d4d3;
}
.kiosk__note {
  color: #a9bccd;
  font-size: 0.8rem;
}
.kiosk__activate-card {
  background: var(--st-primary-container);
  border: 1px solid #1e3a52;
  border-radius: 16px;
  padding: 24px;
  box-shadow: 0 8px 24px rgb(0 0 0 / 0.35);
}
.kiosk__activate-card h2 {
  margin: 0 0 12px;
  font-size: 1.1rem;
}
.kiosk__activate-card form {
  display: grid;
  gap: 16px;
}
.kiosk__field {
  border: 0;
  padding: 0;
  margin: 0;
  display: grid;
  gap: 8px;
}
.kiosk__field legend,
.kiosk__pin > span {
  font-size: 0.82rem;
  font-weight: 700;
}
.kiosk__radios {
  display: grid;
  gap: 8px;
}
.kiosk__radio {
  display: flex;
  align-items: center;
  gap: 10px;
  border: 1px solid #1e3a52;
  border-radius: 12px;
  padding: 10px 12px;
  cursor: pointer;
  min-height: 44px;
  background: #0b2036;
}
.kiosk__radio input {
  accent-color: var(--st-gold);
  width: 18px;
  height: 18px;
}
.kiosk__radio span {
  display: grid;
}
.kiosk__radio strong {
  font-size: 0.88rem;
}
.kiosk__radio small {
  color: #a9bccd;
  font-size: 0.75rem;
}
.kiosk__radio--active {
  border-color: var(--st-gold);
}
.kiosk__pin {
  display: grid;
  gap: 6px;
}
.kiosk__muted {
  color: #a9bccd;
  font-size: 0.78rem;
  margin: 0;
}

.kiosk__verifying {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0.6rem 0 0;
  padding: 0.45rem 0.8rem;
  border: 1px solid #2dd4bf;
  border-radius: 999px;
  background: rgb(45 212 191 / 0.12);
  color: #99f6e4;
  font-size: 0.82rem;
  font-weight: 600;
  animation: kiosk-verify-pulse 1.2s ease-in-out infinite;
}

@keyframes kiosk-verify-pulse {
  0%,
  100% {
    opacity: 1;
  }
  50% {
    opacity: 0.55;
  }
}

@media (prefers-reduced-motion: reduce) {
  .kiosk__verifying {
    animation: none;
  }
}
.kiosk__error {
  margin: 0;
  border-radius: 8px;
  padding: 10px 14px;
  background: #3f1d20;
  color: #ffb4ab;
  font-size: 0.85rem;
}
.kiosk__cta {
  width: 100%;
  min-height: 48px;
  font-size: 0.95rem;
}
.kiosk__fullscreen-setup {
  width: 100%;
  min-height: 44px;
}
.kiosk__terminal {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid #1e3a52;
  color: #a9bccd;
  font-size: 0.72rem;
}
.kiosk__terminal strong {
  color: #f1f5f9;
}
.kiosk__board {
  box-sizing: border-box;
  width: 100%;
  height: calc(100vh - 88px);
  min-height: 0;
  max-width: none;
  margin: 0;
  padding: 16px clamp(16px, 2vw, 32px);
}
.kiosk__stage {
  display: grid;
  width: 100%;
  height: 100%;
  min-height: 0;
  grid-template-columns: minmax(0, 1fr) minmax(260px, 25vw);
  gap: clamp(16px, 1.5vw, 24px);
  align-items: stretch;
}
.kiosk__camera {
  box-sizing: border-box;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: #152223;
  border: 1px solid #1e3a52;
  border-radius: 16px;
  padding: clamp(12px, 1.25vw, 20px);
  display: flex;
  flex-direction: column;
  gap: 12px;
  justify-items: stretch;
}
.kiosk__camera :deep(.camera-frame) {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  min-height: 0;
  flex: 1 1 0;
  align-content: center;
  justify-items: center;
}
.kiosk__camera :deep(.camera-frame__viewport) {
  width: auto;
  height: 100%;
  flex: 0 1 auto;
  align-self: center;
  max-width: 100%;
  min-height: 0;
  border-radius: var(--radius-lg, 16px);
}
.kiosk__camera :deep(.camera-frame__media) {
  object-fit: contain;
  border-radius: inherit;
}
.kiosk__landmark-dots {
  position: absolute;
  z-index: 2;
  inset: 0;
  width: 100%;
  height: 100%;
  fill: #68f4d5;
  pointer-events: none;
}
.kiosk__mesh-lines {
  fill: none;
  stroke: #68f4d5;
  stroke-opacity: 0.42;
  stroke-width: 0.55px;
  vector-effect: non-scaling-stroke;
}
.kiosk__camera-badge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  padding: 6px 12px;
  border-radius: 8px;
  background: rgb(16 27 28 / 0.8);
  font-size: 0.75rem;
  font-weight: 700;
  color: var(--st-gold);
  align-self: start;
}
.kiosk__camera-meta {
  margin: 0;
  color: #a9bccd;
  font-size: 0.8rem;
  text-align: center;
}
.kiosk__board-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  justify-content: flex-start;
  margin-top: auto;
}
.kiosk__board-actions .kiosk__icon-button {
  width: 44px;
  min-width: 44px;
  min-height: 44px;
  padding: 0;
  border: 1px solid #35516b;
  border-radius: 10px;
  color: #c6d4d3;
}
.kiosk__board-actions .kiosk__icon-button:hover {
  border-color: #8bd4c6;
  background: rgb(139 212 198 / 10%);
}
.kiosk__board-actions .st-material-icon {
  font-size: 1.25rem;
}
.kiosk__result {
  display: grid;
  gap: 12px;
  min-width: 0;
  min-height: 0;
  height: 100%;
  align-content: start;
  overflow-y: auto;
}
.kiosk__result-card {
  background: var(--st-primary-container);
  border: 1px solid #1e3a52;
  border-radius: 16px;
  padding: 24px;
  text-align: center;
  display: grid;
  gap: 8px;
  justify-items: center;
}
.kiosk__result-card .kiosk__eyebrow {
  color: var(--st-gold);
}
.kiosk__session-context {
  margin: 0;
  color: #c6d4d3;
  font-size: 0.84rem;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.kiosk__session-state {
  margin: 0;
  color: #a9bccd;
  font-size: 0.76rem;
}
.kiosk__session-stats {
  width: 100%;
  box-sizing: border-box;
  margin: 4px 0;
  padding: 10px 12px;
  border: 1px solid #1e3a52;
  border-radius: 8px;
  background: #0b2036;
  color: #f1f5f9;
  font-size: 0.78rem;
  line-height: 1.45;
  font-weight: 600;
}
.kiosk__date {
  margin: 0;
  color: #a9bccd;
  font-size: 0.8rem;
}
.kiosk__avatar {
  width: 80px;
  height: 80px;
  border-radius: 999px;
  margin: 8px 0 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 1.5rem;
  font-weight: 800;
  background: #0f2a28;
  border: 2px solid var(--st-gold);
  color: #f1f5f9;
}
.kiosk__name {
  margin: 0;
  font-size: 1.4rem;
  font-weight: 800;
}
.kiosk__facts {
  display: grid;
  gap: 8px;
  margin: 8px 0 0;
  width: 100%;
}
.kiosk__facts > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  background: #0b2036;
  border: 1px solid #1e3a52;
  border-radius: 8px;
  padding: 8px 12px;
}
.kiosk__facts dt {
  color: #a9bccd;
  font-size: 0.72rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.06em;
}
.kiosk__facts dd {
  margin: 0;
  font-weight: 700;
}
.kiosk__countdown {
  color: #fbbf24;
  font-size: 0.8rem;
  margin: 4px 0 0;
}
.kiosk__result-card--waiting h2 {
  margin: 4px 0;
}
.kiosk__guide {
  background: var(--st-primary-container);
  border: 1px solid #1e3a52;
  border-radius: 12px;
  padding: 12px 16px;
  color: #c6d4d3;
}
.kiosk__guide summary {
  cursor: pointer;
  font-weight: 700;
  font-size: 0.85rem;
}
.kiosk__guide ul {
  margin: 8px 0 0;
  padding-left: 18px;
  display: grid;
  gap: 4px;
  font-size: 0.8rem;
}
.kiosk :deep(.st-empty__title) {
  color: #f1f5f9;
}
.kiosk :deep(.st-empty__desc) {
  color: #c6d4d3;
}
.kiosk :deep(.st-empty__icon) {
  color: var(--st-gold);
}
.kiosk .st-btn--text {
  color: #8bd4c6;
}
.kiosk .st-btn--secondary {
  background: #e6f7f6;
  border-color: #e6f7f6;
  color: #0f2a28;
}
.display-view.kiosk:fullscreen,
.display-view.kiosk:-webkit-full-screen {
  position: fixed;
  z-index: 2147483000;
  inset: 0;
  box-sizing: border-box;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  width: 100vw;
  height: 100vh;
  height: 100dvh;
  min-width: 100vw;
  min-height: 100dvh;
  max-width: none;
  margin: 0;
  overflow: hidden;
  padding: 0;
}
.display-view.kiosk:fullscreen .kiosk__top,
.display-view.kiosk:-webkit-full-screen .kiosk__top {
  box-sizing: border-box;
  width: 100%;
  min-height: 72px;
  padding: 8px clamp(16px, 2vw, 32px);
  flex-wrap: nowrap;
}
.display-view.kiosk:fullscreen .kiosk__board,
.display-view.kiosk:-webkit-full-screen .kiosk__board {
  height: 100%;
  margin: 0;
  padding: 12px clamp(16px, 2vw, 32px);
}
.display-view.kiosk:fullscreen .kiosk__stage,
.display-view.kiosk:-webkit-full-screen .kiosk__stage {
  height: 100%;
  min-height: 0;
}
.display-view.kiosk:fullscreen .kiosk__result,
.display-view.kiosk:-webkit-full-screen .kiosk__result {
  align-content: center;
}
@media (max-width: 850px) {
  .kiosk__activate-wrap,
  .kiosk__stage {
    grid-template-columns: minmax(0, 1fr);
  }
  .kiosk__board {
    height: auto;
    min-height: calc(100vh - 160px);
    padding: 16px;
  }
  .kiosk__stage {
    height: auto;
  }
  .kiosk__camera {
    height: auto;
    min-height: 0;
  }
  .kiosk__camera :deep(.camera-frame) {
    flex: 0 0 auto;
    height: auto;
  }
  .kiosk__camera :deep(.camera-frame__viewport) {
    width: 100%;
    height: auto;
  }
  .kiosk__result {
    height: auto;
    overflow: visible;
  }
  .display-view.kiosk:fullscreen,
  .display-view.kiosk:-webkit-full-screen {
    height: 100dvh;
    overflow: auto;
  }
  .display-view.kiosk:fullscreen .kiosk__top,
  .display-view.kiosk:-webkit-full-screen .kiosk__top {
    flex-wrap: wrap;
  }
  .display-view.kiosk:fullscreen .kiosk__board,
  .display-view.kiosk:-webkit-full-screen .kiosk__board {
    height: auto;
    min-height: calc(100dvh - 160px);
  }
  .kiosk__top {
    padding: 12px 16px;
  }
  .kiosk__clock {
    border-left: 0;
    padding-left: 0;
    text-align: left;
  }
  .kiosk__board,
  .kiosk__activate-wrap {
    padding: 0 16px;
  }
}
.kiosk__browser-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.kiosk__browser-primary,
.kiosk__browser-secondary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 44px;
  padding: 10px 16px;
  border-radius: 10px;
  font-weight: 600;
  text-decoration: none;
  border: 1px solid #9ec9be;
}
.kiosk__browser-primary {
  background: #d9f2eb;
  color: #123c3c;
}
.kiosk__browser-secondary {
  color: #e8f7f4;
  background: transparent;
}
.kiosk__browser-primary:focus-visible,
.kiosk__browser-secondary:focus-visible {
  outline: 3px solid #f4cf79;
  outline-offset: 3px;
}
@media (max-width: 500px) {
  .kiosk__browser-actions > * {
    flex: 1 1 auto;
  }
}

.kiosk__header-button svg {
  width: 22px;
  height: 22px;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  fill: none;
  vertical-align: middle;
}
.kiosk__header-button span {
  margin-left: 6px;
}
.web-fullscreen-error {
  position: absolute;
  top: 60px;
  z-index: 9;
  inset-inline: 12px;
  background: #793019;
  color: white;
  padding: 8px;
  border-radius: 8px;
}
.display-view.kiosk.web-board {
  height: 100dvh;
  min-height: 0;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
}
.display-view.kiosk.web-board .kiosk__board--web {
  height: 100%;
  min-height: 0;
}
@media (max-width: 760px), (max-height: 520px) {
  .display-view.kiosk.web-board .kiosk__top {
    min-height: 0;
    padding: 5px 9px;
    flex-wrap: nowrap;
    gap: 6px;
  }
  .web-board .kiosk__top-right,
  .web-board .kiosk__top-actions {
    flex-wrap: nowrap;
    gap: 6px;
  }
  .web-board .kiosk__header-button {
    flex: none;
    display: grid;
    place-items: center;
    padding: 0;
    width: 40px;
    border-radius: 12px;
  }
  .web-board .kiosk__camera-controls {
    min-width: 0;
  }
  .web-board .kiosk__camera-controls :deep(label) {
    font-size: 0;
    gap: 0;
  }
  .web-board .kiosk__camera-controls :deep(select) {
    font-size: 13px;
    max-width: 32vw;
    min-width: 0;
    height: 40px;
  }
  .web-board .kiosk__clock,
  .web-board .kiosk__brand-text small,
  .web-board .kiosk__header-button span {
    display: none;
  }
  .web-board .kiosk__brand {
    gap: 6px;
    min-width: 0;
  }
  .web-board .kiosk__brand-text strong {
    font-size: 12px;
  }
  .web-board .kiosk__logo {
    width: 34px;
    height: 34px;
  }
  .display-view.kiosk.web-board .kiosk__board--web {
    padding: 6px 8px max(6px, env(safe-area-inset-bottom));
  }
}
@media (max-width: 370px) {
  .web-board .kiosk__brand-text {
    display: none;
  }
}
:global(body:has(.web-board)),
:global(#app:has(.web-board)) {
  min-height: 100dvh;
}
</style>
